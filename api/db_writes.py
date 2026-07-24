"""
db_writes.py — Lectura/escritura compartida sobre la tabla `draws`.

Extraído de scraper.py (SELAE, eliminado — ver git history si hace falta
recuperarlo) para que loteriasapi_client.py y backfill_loteriasapi.py no
dependan de ningún código de scraping de terceros.
"""
from datetime import date
from typing import Optional

import psycopg2
import psycopg2.extras


def _ensure_usage_table(cur) -> None:
    cur.execute("""
        CREATE TABLE IF NOT EXISTS loteriasapi_requests (
            id        SERIAL      PRIMARY KEY,
            called_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)


def count_requests_this_month(db_url: str) -> int:
    """Peticiones ya hechas a loteriasapi.com en el mes natural en curso —
    para no pasarnos de la cuota del plan (Free = 50/mes)."""
    conn = psycopg2.connect(db_url)
    cur = conn.cursor()
    _ensure_usage_table(cur)
    cur.execute("""
        SELECT COUNT(*) FROM loteriasapi_requests
        WHERE called_at >= date_trunc('month', NOW())
    """)
    n = cur.fetchone()[0]
    conn.commit()
    cur.close(); conn.close()
    return n


def record_request(db_url: str) -> None:
    conn = psycopg2.connect(db_url)
    cur = conn.cursor()
    _ensure_usage_table(cur)
    cur.execute("INSERT INTO loteriasapi_requests DEFAULT VALUES")
    conn.commit()
    cur.close(); conn.close()


def last_draw_date(db_url: str, lottery_code: str) -> Optional[date]:
    conn = psycopg2.connect(db_url)
    cur = conn.cursor()
    cur.execute("SELECT MAX(draw_date) FROM draws WHERE lottery_code=%s", (lottery_code,))
    r = cur.fetchone()[0]
    cur.close(); conn.close()
    return r


def save_draws(db_url: str, lottery_code: str, draws: list, source: str = "manual") -> int:
    conn = psycopg2.connect(db_url)
    cur = conn.cursor()
    added = 0
    try:
        for d in draws:
            cur.execute(
                """
                INSERT INTO draws
                    (lottery_code, draw_date, numbers, extra_numbers,
                     complementario, reintegro, clave, source, raw_data)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (lottery_code, draw_date) DO NOTHING
                RETURNING id
                """,
                (lottery_code, d["draw_date"], d["numbers"],
                 d["extra_numbers"], d["complementario"],
                 d["reintegro"], d["clave"], source,
                 psycopg2.extras.Json(d["raw"])),
            )
            if cur.fetchone():
                added += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close(); conn.close()
    return added
