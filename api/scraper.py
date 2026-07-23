"""
Scraper de resultados de la SELAE usando cloudscraper (bypass Cloudflare).
Endpoint validado: buscadorSorteos por rango de fechas, año por año.
"""
import asyncio
import json
import logging
import psycopg2
import psycopg2.extras
import re
from datetime import date, datetime, timedelta
from typing import Optional

import cloudscraper
from scraper_azarysuerte import fetch_azarysuerte

logger = logging.getLogger(__name__)

BASE = "https://www.loteriasyapuestas.es/servicios"

# game_id primario y alternativas por si el primario da 404
GAME_IDS = {
    "primitiva":  ["LAPR"],
    "euromillon": ["EMIL"],
    "gordo":      ["ELGORDP", "ELGR", "GORDA"],
    "bonoloto":   ["BONO"],
    "quiniela":   ["LAQU"],
}


def _make_scraper():
    return cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True},
        delay=2,
    )


# ── Fetch sincrónico ───────────────────────────────────────────────────────────

def _fetch_year_sync(game_id: str, year: int) -> list:
    """Descarga todos los sorteos de un año. Lanza excepción si falla."""
    cs = _make_scraper()
    # Sesión para las cookies
    try:
        cs.get("https://www.loteriasyapuestas.es/", timeout=15)
    except Exception:
        pass

    params = {
        "game_id":          game_id,
        "celebrados_desde": f"{year}0101",
        "celebrados_hasta": f"{year}1231",
        "num_pages":        "200",
    }
    r = cs.get(f"{BASE}/buscadorSorteos", params=params, timeout=30)
    r.raise_for_status()

    data = r.json()
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("sorteos", "results", "data", "items", "draws"):
            if k in data and isinstance(data[k], list):
                return data[k]
    # Respuesta inesperada — loguear para diagnóstico
    logger.warning(f"  Formato inesperado de la SELAE ({game_id} {year}): "
                   f"{json.dumps(data, default=str)[:400]}")
    return []


def _connectivity_sync() -> dict:
    """Prueba todos los endpoints de la SELAE con cloudscraper."""
    cs = _make_scraper()
    results = {}

    tests = [
        ("google",          "https://www.google.com/"),
        ("selae_home",      "https://www.loteriasyapuestas.es/"),
        ("buscador_lapr",   f"{BASE}/buscadorSorteos?game_id=LAPR"
                            f"&celebrados_desde=20260101&celebrados_hasta=20260228"
                            f"&num_pages=5"),
        ("buscador_elgordp",f"{BASE}/buscadorSorteos?game_id=ELGORDP"
                            f"&celebrados_desde=20260101&celebrados_hasta=20260228"
                            f"&num_pages=5"),
        ("buscador_elgr",   f"{BASE}/buscadorSorteos?game_id=ELGR"
                            f"&celebrados_desde=20260101&celebrados_hasta=20260228"
                            f"&num_pages=5"),
    ]
    for name, url in tests:
        try:
            r = cs.get(url, timeout=15)
            body = r.text[:500]
            results[name] = {
                "ok":      r.status_code < 400,
                "status":  r.status_code,
                "preview": body,
            }
        except Exception as e:
            results[name] = {"ok": False, "error": str(e)}
    return results


# ── Parsing ────────────────────────────────────────────────────────────────────

def _parse_date(raw: dict) -> Optional[date]:
    for field in ("fecha_sorteo", "fecha", "date", "draw_date", "fechaSorteo"):
        val = str(raw.get(field, "")).strip()
        if not val:
            continue
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%Y%m%d", "%d-%m-%Y"):
            try:
                return datetime.strptime(val, fmt).date()
            except ValueError:
                pass
    return None


def _parse_quiniela_numbers(raw: dict) -> Optional[list]:
    def from_token(token) -> Optional[int]:
        if isinstance(token, int) and token in (1, 2, 3):
            return token
        s = str(token).strip().upper()
        if s == "1":
            return 1
        if s == "X":
            return 2
        if s == "2":
            return 3
        if s == "3":
            return 3
        return None

    def from_goal(token) -> Optional[int]:
        if isinstance(token, int) and token in (0, 1, 2, 3):
            return token
        s = str(token).strip().upper()
        if s in ("0", "1", "2"):
            return int(s)
        if s in ("M", "3", "3+", "+3", "MAS", "MÁS"):
            return 3
        return None

    def parse_value(val) -> Optional[list]:
        if isinstance(val, str):
            score_match = re.search(r"([012Mm])\s*[-:]\s*([012Mm])\s*$", val.strip())
            score = None
            sign_part = val
            if score_match:
                score = [from_goal(score_match.group(1)), from_goal(score_match.group(2))]
                sign_part = val[:score_match.start()]
            parts = [p for p in re.split(r"[\s,;|/]+", sign_part.strip()) if p]
            if len(parts) >= 16:
                signs = [from_token(t) for t in parts[:14]]
                score = [from_goal(parts[14]), from_goal(parts[15])]
            else:
                tokens = parts if len(parts) >= 14 else re.findall(r"[12Xx]", sign_part)
                signs = [from_token(t) for t in tokens]
                if score_match and len([n for n in signs if n in (1, 2, 3)]) < 14:
                    score = None
                    parts = [p for p in re.split(r"[\s,;|/-]+", val.strip()) if p]
                    tokens = parts if len(parts) >= 14 else re.findall(r"[12Xx]", val)
                    signs = [from_token(t) for t in tokens]
            signs = [n for n in signs if n in (1, 2, 3)]
            if len(signs) >= 14 and score and all(g in (0, 1, 2, 3) for g in score):
                return signs[:14] + score
            if len(signs) >= 15:
                return signs[:15]
            return None
        if isinstance(val, (list, tuple)):
            if len(val) >= 16:
                signs = [from_token(x) for x in val[:14]]
                score = [from_goal(val[14]), from_goal(val[15])]
                if all(n in (1, 2, 3) for n in signs) and all(g in (0, 1, 2, 3) for g in score):
                    return signs + score
            if len(val) >= 15:
                nums = [from_token(x) for x in val]
                nums = [n for n in nums if n in (1, 2, 3)]
                if len(nums) >= 15:
                    return nums[:15]
        return None

    def parse_p15_fields() -> Optional[list]:
        home_fields = ("p15_local", "pleno15_local", "pleno_al_15_local", "goles_local", "local_p15")
        away_fields = ("p15_visitante", "pleno15_visitante", "pleno_al_15_visitante", "goles_visitante", "visitante_p15")
        home = next((from_goal(raw.get(f)) for f in home_fields if raw.get(f) is not None), None)
        away = next((from_goal(raw.get(f)) for f in away_fields if raw.get(f) is not None), None)
        if home in (0, 1, 2, 3) and away in (0, 1, 2, 3):
            return [home, away]
        for field in ("p15", "pleno15", "pleno_al_15", "resultado_pleno"):
            val = raw.get(field)
            if val is None:
                continue
            if isinstance(val, (list, tuple)) and len(val) >= 2:
                score = [from_goal(val[0]), from_goal(val[1])]
            else:
                m = re.search(r"([012Mm])\s*[-:]\s*([012Mm])", str(val))
                score = [from_goal(m.group(1)), from_goal(m.group(2))] if m else None
            if score and all(g in (0, 1, 2, 3) for g in score):
                return score
        return None

    for field in ("combinacion", "resultados", "signos", "pronostico",
                  "numeros", "numbers", "combination", "Combinacion"):
        val = raw.get(field)
        if val is None:
            continue
        nums = parse_value(val)
        if nums and len(nums) == 15:
            p15 = parse_p15_fields()
            if p15 and len(nums) >= 14:
                return nums[:14] + p15
        if nums:
            return nums
    return None


def _parse_numbers(raw: dict, lottery_code: str = "") -> Optional[list]:
    if lottery_code == "quiniela":
        return _parse_quiniela_numbers(raw)
    for field in ("combinacion", "numeros", "numbers", "combination",
                  "bolas", "Combinacion"):
        val = raw.get(field)
        if val is None:
            continue
        if isinstance(val, str):
            nums = [int(x) for x in val.replace(",", " ").split() if x.isdigit()]
        elif isinstance(val, (list, tuple)):
            nums = [int(x) for x in val if str(x).strip().isdigit()]
        else:
            continue
        if nums:
            return sorted(nums)
    return None


def _parse_extras(raw: dict) -> Optional[list]:
    for field in ("estrellas", "stars", "numeros_estrellas",
                  "numeroEstrellas", "adicionales"):
        val = raw.get(field)
        if val is None:
            continue
        if isinstance(val, str):
            nums = [int(x) for x in val.split() if x.isdigit()]
        elif isinstance(val, (list, tuple)):
            nums = [int(x) for x in val]
        else:
            continue
        if nums:
            return sorted(nums)
    return None


def _parse_int(raw: dict, *fields) -> Optional[int]:
    for f in fields:
        v = raw.get(f)
        if v is not None:
            s = str(v).strip()
            if s.isdigit():
                return int(s)
    return None


def parse_draw(raw: dict, lottery_code: str = "") -> Optional[dict]:
    draw_date = _parse_date(raw)
    numbers   = _parse_numbers(raw, lottery_code)
    if not draw_date or not numbers:
        return None
    return {
        "draw_date":      draw_date,
        "numbers":        numbers,
        "extra_numbers":  _parse_extras(raw),
        "complementario": _parse_int(raw, "complementario", "comp",
                                     "numero_complementario"),
        "reintegro":      _parse_int(raw, "reintegro", "numero_reintegro"),
        "clave":          _parse_int(raw, "numero_clave", "clave"),
        "raw":            raw,
    }


# ── Persistencia ──────────────────────────────────────────────────────────────

def _save_draws(db_url: str, lottery_code: str, draws: list) -> int:
    conn = psycopg2.connect(db_url)
    cur  = conn.cursor()
    added = 0
    try:
        for d in draws:
            cur.execute(
                """
                INSERT INTO draws
                    (lottery_code, draw_date, numbers, extra_numbers,
                     complementario, reintegro, clave, source, raw_data)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'selae',%s)
                ON CONFLICT (lottery_code, draw_date) DO NOTHING
                RETURNING id
                """,
                (lottery_code, d["draw_date"], d["numbers"],
                 d["extra_numbers"], d["complementario"],
                 d["reintegro"], d["clave"],
                 psycopg2.extras.Json(d["raw"])),
            )
            if cur.fetchone():
                added += 1
        conn.commit()
    except Exception as e:
        conn.rollback()
        raise
    finally:
        cur.close(); conn.close()
    return added


# ── Clase pública ─────────────────────────────────────────────────────────────

class SELAEScraper:
    def __init__(self, db_url: str):
        self.db_url = db_url

    def _last_date(self, code: str) -> Optional[date]:
        conn = psycopg2.connect(self.db_url)
        cur  = conn.cursor()
        cur.execute("SELECT MAX(draw_date) FROM draws WHERE lottery_code=%s",
                    (code,))
        r = cur.fetchone()[0]
        cur.close(); conn.close()
        return r

    async def raw_fetch(self, game_id: str) -> dict:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _connectivity_sync)

    async def sync(self, lottery_code: str) -> dict:
        # Config de BD
        conn = psycopg2.connect(self.db_url)
        cur  = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        cur.execute("SELECT * FROM lotteries WHERE code=%s", (lottery_code,))
        lot = cur.fetchone()
        cur.close(); conn.close()
        if not lot:
            raise ValueError(f"Lotería desconocida: {lottery_code}")

        game_ids_to_try = GAME_IDS.get(lottery_code, [lot["game_id"]])
        last            = self._last_date(lottery_code)
        first_year      = last.year if last else 2022
        today           = date.today()
        loop            = asyncio.get_event_loop()

        all_raw: list = []
        working_game_id = None

        # Probar game_ids hasta que uno funcione
        for gid in game_ids_to_try:
            logger.info(f"Probando game_id={gid} para {lottery_code}…")
            year_rows = []
            for year in range(first_year, today.year + 1):
                try:
                    rows = await loop.run_in_executor(
                        None, _fetch_year_sync, gid, year)
                    if rows:
                        logger.info(f"  {gid} {year}: {len(rows)} sorteos OK")
                        year_rows.extend(rows)
                    else:
                        logger.info(f"  {gid} {year}: 0 sorteos (sin datos)")
                except Exception as e:
                    logger.warning(f"  {gid} {year} error: {e}")
                    break   # Si falla 404/error, probar otro game_id
            else:
                # Todos los años completados sin error grave
                if year_rows:
                    all_raw.extend(year_rows)
                    working_game_id = gid
                    break   # game_id encontrado

        logger.info(f"Total filas recibidas: {len(all_raw)} "
                    f"(game_id={working_game_id})")

        if not all_raw:
            # ── Fuente alternativa: azarysuerte.es ────────────────────────────
            logger.info(f"SELAE no disponible para {lottery_code}. "
                        f"Intentando azarysuerte.es…")
            az_draws = fetch_azarysuerte(lottery_code)
            if az_draws:
                added = _save_draws(self.db_url, lottery_code, az_draws)
                logger.info(f"azarysuerte OK: {added} nuevos sorteos guardados")
                return {"lottery": lottery_code, "new_draws": added,
                        "parsed": len(az_draws), "status": "ok",
                        "source": "azarysuerte"}

            # ── Último recurso: datos sintéticos ──────────────────────────────
            conn2 = psycopg2.connect(self.db_url)
            cur2  = conn2.cursor()
            cur2.execute("SELECT COUNT(*) FROM draws WHERE lottery_code=%s",
                         (lottery_code,))
            empty = cur2.fetchone()[0] == 0
            cur2.close(); conn2.close()
            if empty:
                from seed_data import seed
                seed()
                return {"lottery": lottery_code, "new_draws": 0,
                        "status": "seeded_synthetic",
                        "note": "SELAE y azarysuerte no disponibles, "
                                "datos sintéticos cargados"}
            return {"lottery": lottery_code, "new_draws": 0,
                    "status": "no_data"}

        # Parsear respuesta SELAE
        parsed = [p for r in all_raw if (p := parse_draw(r, lottery_code))]
        logger.info(f"Parseados: {len(parsed)}")

        if not parsed:
            sample = all_raw[0] if all_raw else {}
            logger.warning("FALLO PARSING. Muestra: "
                           + json.dumps(sample, default=str,
                                        ensure_ascii=False)[:500])
            return {"lottery": lottery_code, "new_draws": 0,
                    "status": "parse_error", "sample_keys": list(sample.keys())}

        added = _save_draws(self.db_url, lottery_code, parsed)
        logger.info(f"Nuevos sorteos guardados: {added}")
        return {"lottery": lottery_code, "new_draws": added,
                "parsed": len(parsed), "status": "ok",
                "game_id_used": working_game_id}
