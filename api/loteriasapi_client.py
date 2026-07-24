"""
loteriasapi_client.py — Cliente para loteriasapi.com (https://loteriasapi.com/docs).

Fuente ÚNICA de resultados de sorteos del proyecto. Se eliminó por completo
el scraping directo a la SELAE (loteriasyapuestas.es) y a azarysuerte.es —
no autorizado para un particular — así que este módulo cubre tanto el
backfill histórico (ver backfill_loteriasapi.py) como la sincronización
incremental diaria (ver sync(), usada desde main.py).

Requiere un plan de pago con suficiente "historial de resultados"
(ver https://loteriasapi.com/planes):
Free=7 días, Basic=30 días, Pro=1 año, Business=50 años, Historian=100 años.
Como ninguna lotería española tiene más de ~45 años, el plan Business ya
cubre el histórico completo sin pagar de más por Historian.

Mientras se evalúa en el plan Free (50 peticiones/mes, 10/min, máx. 5
resultados/petición, solo 7 días de histórico) los valores por defecto de
este módulo (MAX_RESULTS_PER_PAGE, REQUEST_DELAY_S) están ajustados a esos
límites, y hay un guardián de cuota (ver count_requests_this_month en
db_writes.py) que corta las peticiones antes de superar LOTERIASAPI_MONTHLY_LIMIT
en vez de dejar que la API devuelva 429. Al subir de plan, sube también
LOTERIASAPI_PAGE_SIZE, LOTERIASAPI_DELAY_S y LOTERIASAPI_MONTHLY_LIMIT en el .env.

IMPORTANTE — verificar antes del primer uso real:
Se confirmó contra la documentación pública: URL base, header de auth
(X-API-Key), slugs de juego, formato de /results/{slug}/latest, y el patrón
de paginación (page/limit/meta.hasNext) usado en /draws/upcoming. La página
de documentación del listado histórico (docs/results) no pudo verificarse
(se renderiza con JS y no había navegador disponible al escribir esto), así
que RESULTS_PATH y los nombres de campo dentro de "resultData" para juegos
que no sean euromillones son la mejor suposición razonable, no un hecho
confirmado. Si al ejecutar el backfill ves errores 404 en RESULTS_PATH o
"No se pudo parsear item" en los logs, entra a tu dashboard de
loteriasapi.com (una vez tengas API key) para ver el ejemplo real de
respuesta y ajusta este fichero — está aislado justamente para que ese
ajuste sea rápido y no toque el resto del proyecto.
"""
import logging
import os
import time
from datetime import date, datetime
from typing import Optional

import requests

from db_writes import count_requests_this_month, last_draw_date, record_request, save_draws

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://loterias:loterias123@db:5432/loterias")
BASE_URL     = os.getenv("LOTERIASAPI_BASE_URL", "https://api.loteriasapi.com/api/v1")
API_KEY      = os.getenv("LOTERIASAPI_API_KEY", "")

# Cuota mensual del plan. Free = 50; súbela en .env si cambias de plan.
MONTHLY_LIMIT = int(os.getenv("LOTERIASAPI_MONTHLY_LIMIT", "50"))

# Nuestro código interno (ver LOTTERIES en main.py) -> slug de loteriasapi.com
SLUG_MAP = {
    "primitiva":  "primitiva",
    "euromillon": "euromillones",
    "gordo":      "gordo",
    "bonoloto":   "bonoloto",
    "quiniela":   "quiniela",
}

# Juegos con soporte "genérico" confirmado (combinación de números simples).
# La Quiniela usa signos 1/X/2 + Pleno al 15 — formato no confirmado en esta
# API, así que de momento NO se procesa aquí (ver docstring del módulo).
GENERIC_NUMERIC_GAMES = {"primitiva", "euromillon", "gordo", "bonoloto"}

# No confirmado en la doc pública (ver docstring). Mejor suposición a partir
# del patrón /draws/upcoming(/:gameType) que sí está documentado.
RESULTS_LIST_PATH = "/results/{slug}"

# Por defecto ajustados al plan Free (máx. 5 resultados/petición, 10/min).
# Súbelos en .env si cambias de plan: Basic=10/petición, Pro=50, Business=75...
MAX_RESULTS_PER_PAGE = int(os.getenv("LOTERIASAPI_PAGE_SIZE", "5"))
REQUEST_DELAY_S      = float(os.getenv("LOTERIASAPI_DELAY_S", "6.5"))  # margen bajo 10 req/min


class LoteriasApiError(Exception):
    pass


class LoteriasApiBudgetExceeded(LoteriasApiError):
    """Se alcanzó LOTERIASAPI_MONTHLY_LIMIT — no se hace la petición."""
    pass


def _headers() -> dict:
    if not API_KEY:
        raise LoteriasApiError("Falta LOTERIASAPI_API_KEY en el entorno (.env).")
    return {"X-API-Key": API_KEY, "Content-Type": "application/json"}


def _get(path: str, params: Optional[dict] = None) -> dict:
    used = count_requests_this_month(DATABASE_URL)
    if used >= MONTHLY_LIMIT:
        raise LoteriasApiBudgetExceeded(
            f"Límite mensual de loteriasapi.com alcanzado ({used}/{MONTHLY_LIMIT} "
            f"peticiones este mes). Sube LOTERIASAPI_MONTHLY_LIMIT en .env si has "
            f"cambiado de plan, o espera al mes que viene."
        )

    url = f"{BASE_URL}{path}"
    r = requests.get(url, headers=_headers(), params=params or {}, timeout=20)
    record_request(DATABASE_URL)
    if r.status_code == 429:
        retry_after = float(r.headers.get("Retry-After", "5"))
        logger.warning(f"Rate limit de loteriasapi.com alcanzado, esperando {retry_after}s…")
        time.sleep(retry_after)
        r = requests.get(url, headers=_headers(), params=params or {}, timeout=20)
        record_request(DATABASE_URL)
    if not r.ok:
        raise LoteriasApiError(f"HTTP {r.status_code} en {url}: {r.text[:300]}")
    body = r.json()
    if isinstance(body, dict) and body.get("success") is False:
        raise LoteriasApiError(f"Error de la API en {url}: {body}")
    return body


def fetch_latest(lottery_code: str) -> dict:
    """GET /results/{slug}/latest — confirmado en la documentación pública."""
    slug = SLUG_MAP[lottery_code]
    return _get(f"/results/{slug}/latest")["data"]


def fetch_historical_page(lottery_code: str, page: int,
                           limit: int = MAX_RESULTS_PER_PAGE,
                           order: str = "asc") -> dict:
    """Devuelve el body crudo ({'data': [...], 'meta': {...}}) de una página
    del histórico. Ver aviso de RESULTS_LIST_PATH en el docstring del módulo."""
    slug = SLUG_MAP[lottery_code]
    path = RESULTS_LIST_PATH.format(slug=slug)
    return _get(path, params={"page": page, "limit": limit,
                               "sort": "drawDate", "order": order})


def _parse_result_item(item: dict) -> Optional[dict]:
    """Convierte un item de /results al mismo formato que scraper.parse_draw(),
    para poder guardarlo con la misma _save_draws()."""
    draw_date_raw = item.get("drawDate")
    if not draw_date_raw:
        return None
    try:
        draw_date = datetime.strptime(str(draw_date_raw)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None

    combination = item.get("combination")
    if not combination:
        return None
    try:
        numbers = sorted(int(n) for n in combination)
    except (TypeError, ValueError):
        return None

    result_data = item.get("resultData") or {}

    def _int(*fields) -> Optional[int]:
        for f in fields:
            v = result_data.get(f, item.get(f))
            if v is not None and str(v).strip().lstrip("-").isdigit():
                return int(v)
        return None

    extra = result_data.get("estrellas")
    extra_numbers = sorted(int(n) for n in extra) if extra else None

    return {
        "draw_date":      draw_date,
        "numbers":        numbers,
        "extra_numbers":  extra_numbers,
        "complementario": _int("complementario"),
        "reintegro":      _int("reintegro"),
        "clave":          _int("clave", "numero_clave"),
        "raw":            item,
    }


def fetch_recent(lottery_code: str, since_date: Optional[date] = None,
                  max_pages: int = 5) -> list:
    """Trae los resultados más recientes (orden descendente) hasta encontrar
    uno <= since_date, o hasta max_pages si since_date es None (primer
    arranque sin datos todavía — deliberadamente acotado; para histórico
    profundo usar fetch_all_historical()/backfill_loteriasapi.py)."""
    if lottery_code not in GENERIC_NUMERIC_GAMES:
        raise LoteriasApiError(
            f"'{lottery_code}' no está soportado todavía por este cliente."
        )

    results = []
    page = 1
    while page <= max_pages:
        body  = fetch_historical_page(lottery_code, page, order="desc")
        items = body.get("data") or []
        meta  = body.get("meta") or {}
        if not items:
            break

        stop = False
        for raw in items:
            parsed = _parse_result_item(raw)
            if not parsed:
                logger.warning(f"  No se pudo parsear item: {str(raw)[:200]}")
                continue
            if since_date and parsed["draw_date"] <= since_date:
                stop = True
                continue
            results.append(parsed)

        if stop or not meta.get("hasNext"):
            break
        page += 1
        time.sleep(REQUEST_DELAY_S)

    return results


def sync(lottery_code: str, db_url: str) -> dict:
    """Sincronización incremental — reemplaza a SELAEScraper.sync(). Pensada
    para llamarse a diario (o al arrancar el contenedor): trae solo los
    resultados nuevos desde el último guardado en `draws`."""
    if lottery_code not in SLUG_MAP:
        return {"lottery": lottery_code, "status": "error",
                "detail": f"Lotería desconocida para loteriasapi.com: {lottery_code}"}

    if lottery_code not in GENERIC_NUMERIC_GAMES:
        return {"lottery": lottery_code, "status": "unsupported",
                "note": "loteriasapi.com no soporta (de momento) el formato de "
                        "esta lotería en este cliente."}

    last = last_draw_date(db_url, lottery_code)
    try:
        draws = fetch_recent(lottery_code, since_date=last)
    except LoteriasApiBudgetExceeded as e:
        logger.warning(f"  {lottery_code}: {e}")
        return {"lottery": lottery_code, "status": "budget_exceeded", "detail": str(e)}

    added = save_draws(db_url, lottery_code, draws, source="loteriasapi")
    return {"lottery": lottery_code, "new_draws": added,
            "parsed": len(draws), "status": "ok"}


def fetch_all_historical(lottery_code: str, max_pages: int = 2000) -> list:
    """Pagina todo el histórico disponible para una lotería (según tu plan).
    Puede tardar varios minutos y consumir bastantes peticiones del plan."""
    if lottery_code not in GENERIC_NUMERIC_GAMES:
        raise LoteriasApiError(
            f"'{lottery_code}' no está soportado todavía por este cliente "
            f"(formato de resultado no confirmado, p.ej. La Quiniela)."
        )

    results = []
    page = 1
    while page <= max_pages:
        body  = fetch_historical_page(lottery_code, page)
        items = body.get("data") or []
        meta  = body.get("meta") or {}
        logger.info(f"  {lottery_code}: página {page}/{meta.get('totalPages', '?')} "
                    f"— {len(items)} resultados")

        if not items:
            break

        for raw in items:
            parsed = _parse_result_item(raw)
            if parsed:
                results.append(parsed)
            else:
                logger.warning(f"  No se pudo parsear item: {str(raw)[:200]}")

        if not meta.get("hasNext"):
            break
        page += 1
        time.sleep(REQUEST_DELAY_S)

    return results
