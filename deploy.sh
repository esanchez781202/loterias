#!/usr/bin/env bash
# Despliegue incremental a VPS via rsync (solo sube ficheros nuevos/modificados)
#
# Uso:
#   ./deploy.sh              -> despliegue real
#   ./deploy.sh --dry-run    -> simula sin subir nada (recomendado la primera vez)

set -euo pipefail

# ---- Configuración del servidor ----
SSH_USER="deploy"                     # cambia por tu usuario SSH en el VPS
SSH_HOST="152.53.157.98"
SSH_PORT="22"
REMOTE_PATH="/opt/loterias/"
LOCAL_PATH="./"                       # raíz del proyecto local

# ---- Modo dry-run opcional ----
DRY_RUN=""
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN="--dry-run"
  echo ">> Modo simulación (dry-run): no se subirá nada"
fi

# ---- Exclusiones: dependencias, entornos, secretos y control de versiones ----
rsync -avz $DRY_RUN --delete \
  -e "ssh -p ${SSH_PORT} -i ~/.ssh/deploy_loterias" \
  --exclude ".git/" \
  --exclude ".github/" \
  --exclude "node_modules/" \
  --exclude "__pycache__/" \
  --exclude "*.pyc" \
  --exclude ".venv/" \
  --exclude "venv/" \
  --exclude ".env" \
  --exclude ".env.*" \
  --exclude "*.log" \
  --exclude ".DS_Store" \
  "${LOCAL_PATH}" "${SSH_USER}@${SSH_HOST}:${REMOTE_PATH}"

echo ">> Sincronización completada con ${SSH_HOST}:${REMOTE_PATH}"

# ---- (Opcional) reconstruir y reiniciar los contenedores tras el despliegue ----
# Descomenta si quieres que el modo manual también reconstruya los contenedores
# (el workflow de GitHub Actions ya lo hace automáticamente en cada push):
#
# ssh -p "${SSH_PORT}" -i ~/.ssh/deploy_loterias "${SSH_USER}@${SSH_HOST}" \
#   "cd ${REMOTE_PATH} && docker compose up -d --build && docker compose ps"
