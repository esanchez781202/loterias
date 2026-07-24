"""
backfill_loteriasapi.py — Backfill histórico desde loteriasapi.com.

Uso (dentro del contenedor api):
    docker exec -it loterias_api python backfill_loteriasapi.py               # todas
    docker exec -it loterias_api python backfill_loteriasapi.py primitiva     # una sola

Requiere LOTERIASAPI_API_KEY en el entorno del contenedor (añádela al .env
y reinicia con `docker compose up -d api`). Necesitas un plan de pago con
histórico suficiente — ver el aviso de planes en loteriasapi_client.py.

Se ejecuta a mano y no desde el scheduler automático (main.py / sync_all):
es una fuente de pago con límite mensual de peticiones, así que conviene
lanzarla de forma deliberada y revisar el resultado, no dejarla correr sola.
"""
import logging
import os
import sys

from loteriasapi_client import SLUG_MAP, LoteriasApiError, fetch_all_historical
from db_writes import save_draws

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(message)s",
)
logger = logging.getLogger("backfill_loteriasapi")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://loterias:loterias123@db:5432/loterias")


def backfill(lottery_code: str) -> dict:
    logger.info(f"Backfill histórico de '{lottery_code}' desde loteriasapi.com…")
    draws = fetch_all_historical(lottery_code)
    added = save_draws(DATABASE_URL, lottery_code, draws, source="loteriasapi")
    result = {"lottery": lottery_code, "fetched": len(draws), "new_draws": added}
    logger.info(f"  {result}")
    return result


if __name__ == "__main__":
    codes = sys.argv[1:] or list(SLUG_MAP.keys())
    unknown = [c for c in codes if c not in SLUG_MAP]
    if unknown:
        logger.error(f"Lotería(s) desconocida(s): {unknown}. Válidas: {list(SLUG_MAP.keys())}")
        sys.exit(1)

    summary = []
    for code in codes:
        try:
            summary.append(backfill(code))
        except LoteriasApiError as e:
            logger.error(f"  {code}: ERROR — {e}")
            summary.append({"lottery": code, "status": "error", "detail": str(e)})
        except Exception as e:
            logger.exception(f"  {code}: ERROR inesperado")
            summary.append({"lottery": code, "status": "error", "detail": str(e)})

    print("\nResumen:")
    for s in summary:
        print(f"  {s}")
