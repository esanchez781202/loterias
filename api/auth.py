"""
auth.py — Validación de JWT emitidos por Keycloak.

Flujo:
  1. El cliente envía Authorization: Bearer <token>
  2. Se obtiene el JWKS de Keycloak (cacheado en memoria)
  3. Se decodifica y verifica el JWT con la clave pública RS256
  4. Se devuelve el payload si es válido, o HTTP 401 si no lo es
"""
import os
import logging
from typing import Optional

import httpx
from jose import jwt, JWTError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

logger = logging.getLogger("loterias.auth")

KEYCLOAK_URL    = os.getenv("KEYCLOAK_URL",    "http://keycloak:8080")
KEYCLOAK_REALM  = os.getenv("KEYCLOAK_REALM",  "loterias")
JWKS_URL        = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/certs"

_bearer      = HTTPBearer(auto_error=False)
_jwks_cache: Optional[dict] = None


async def _get_jwks() -> dict:
    """Obtiene (y cachea) las claves públicas de Keycloak."""
    global _jwks_cache
    if _jwks_cache:
        return _jwks_cache
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(JWKS_URL)
            r.raise_for_status()
            _jwks_cache = r.json()
            logger.info("JWKS cargado desde Keycloak")
            return _jwks_cache
    except Exception as e:
        logger.error(f"No se pudo obtener JWKS: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Servicio de autenticación no disponible",
        )


def invalidate_jwks_cache():
    """Descarta el caché (útil si rotan las claves)."""
    global _jwks_cache
    _jwks_cache = None


async def require_auth(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> dict:
    """
    Dependencia FastAPI: valida el JWT y devuelve su payload.
    Uso: endpoint(..., user: dict = Depends(require_auth))
    """
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticación requerida",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials
    try:
        jwks = await _get_jwks()
        payload = jwt.decode(
            token,
            jwks,
            algorithms=["RS256"],
            options={"verify_aud": False},   # El audience puede variar según el cliente KC
        )
        return payload
    except JWTError as e:
        invalidate_jwks_cache()              # Por si han rotado las claves
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token inválido: {e}",
            headers={"WWW-Authenticate": "Bearer"},
        )
