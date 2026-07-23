import argparse
import json
import os
import re
from datetime import datetime
from typing import Any, Optional


SIGN_TO_NUMBER = {"1": 1, "X": 2, "2": 3}
SOURCE = "quiniela_json"
MATCHES_SOURCE = "quiniela_matches"


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").strip().split())


def _parse_date(value: Any) -> Optional[str]:
    text = _clean_text(value)
    if not text:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _goal_value(value: str) -> Optional[int]:
    text = _clean_text(value).upper()
    if text in ("M", "3+", "+3"):
        return 3
    if re.fullmatch(r"\d+", text):
        return int(text)
    return None


def _goal_bucket(value: Optional[int]) -> Optional[int]:
    if value is None:
        return None
    return 3 if value >= 3 else value


def _parse_score(value: Any) -> tuple[Optional[int], Optional[int]]:
    text = _clean_text(value)
    if not text or text.lower() in ("null-null", "-"):
        return None, None
    match = re.fullmatch(r"([0-9]+|M)\s*[-:]\s*([0-9]+|M)", text, re.IGNORECASE)
    if not match:
        return None, None
    return _goal_value(match.group(1)), _goal_value(match.group(2))


def _sign_from_score(home_goals: Optional[int], away_goals: Optional[int]) -> Optional[int]:
    if home_goals is None or away_goals is None:
        return None
    if home_goals > away_goals:
        return 1
    if home_goals == away_goals:
        return 2
    return 3


def _sign_to_number(value: Any, home_goals: Optional[int], away_goals: Optional[int]) -> Optional[int]:
    text = _clean_text(value).upper()
    if text in SIGN_TO_NUMBER:
        return SIGN_TO_NUMBER[text]
    return _sign_from_score(home_goals, away_goals)


def parse_quiniela_results_payload(payload: dict) -> dict:
    """Normaliza JSON de resultados de API a filas de partidos y sorteos completos."""
    jornadas = payload.get("jornadas") or []
    parsed_matches: list[dict] = []
    parsed_draws: list[dict] = []
    incomplete_draws: list[dict] = []
    rejected: list[dict] = []

    for jornada in jornadas:
        draw_date = _parse_date(jornada.get("fecha"))
        jornada_num = jornada.get("jornada")
        if not draw_date:
            rejected.append({"jornada": jornada_num, "reason": "fecha invalida"})
            continue

        partidos = sorted(jornada.get("partidos") or [], key=lambda p: int(p.get("orden") or 0))
        signs_by_pos: dict[int, int] = {}
        p15_score: Optional[list[int]] = None
        raw_matches: list[dict] = []

        for partido in partidos:
            try:
                position = int(partido.get("orden") or partido.get("num") or 0)
            except (TypeError, ValueError):
                position = 0
            if position < 1 or position > 15:
                rejected.append({"jornada": jornada_num, "position": position, "reason": "posicion fuera de rango"})
                continue

            home_goals, away_goals = _parse_score(partido.get("resultado"))
            sign = _sign_to_number(partido.get("signo"), home_goals, away_goals)
            home_team = _clean_text(partido.get("local"))
            away_team = _clean_text(partido.get("visitante"))
            if not home_team or not away_team:
                rejected.append({"jornada": jornada_num, "position": position, "reason": "equipos incompletos"})
                continue

            row = {
                "draw_date": draw_date,
                "jornada": jornada_num,
                "season": payload.get("temporada") or jornada.get("temporada"),
                "competition": payload.get("liga"),
                "position": position,
                "home_team": home_team,
                "away_team": away_team,
                "home_goals": home_goals,
                "away_goals": away_goals,
                "sign": sign,
                "raw": partido,
            }
            parsed_matches.append(row)
            raw_matches.append(row)

            if position <= 14 and sign in (1, 2, 3):
                signs_by_pos[position] = sign
            if position == 15:
                home_bucket = _goal_bucket(home_goals)
                away_bucket = _goal_bucket(away_goals)
                if home_bucket is not None and away_bucket is not None:
                    p15_score = [home_bucket, away_bucket]

        if all(pos in signs_by_pos for pos in range(1, 15)) and p15_score:
            numbers = [signs_by_pos[pos] for pos in range(1, 15)] + p15_score
            parsed_draws.append({
                "draw_date": draw_date,
                "numbers": numbers,
                "raw": {
                    "jornada": jornada_num,
                    "fecha": jornada.get("fecha"),
                    "temporada": payload.get("temporada"),
                    "liga": payload.get("liga"),
                    "partidos": [m["raw"] for m in raw_matches],
                },
            })
        else:
            positions = sorted({int(m["position"]) for m in raw_matches})
            incomplete_draws.append({
                "jornada": jornada_num,
                "date": draw_date,
                "positions": positions,
                "matches": len(positions),
                "reason": "draws requiere P1-P14 y P15 con marcador; el JSON no trae boleto completo",
            })

    return {
        "season": payload.get("temporada"),
        "competition": payload.get("liga"),
        "jornadas": len(jornadas),
        "matches": parsed_matches,
        "draws": parsed_draws,
        "incomplete_draws": incomplete_draws,
        "rejected": rejected,
    }


def save_quiniela_results_payload(
    db_url: str,
    payload: dict,
    overwrite_matches: bool = False,
    overwrite_draws: bool = True,
) -> dict:
    import psycopg2
    import psycopg2.extras

    parsed = parse_quiniela_results_payload(payload)
    conn = psycopg2.connect(db_url)
    cur = conn.cursor()
    matches_inserted = 0
    matches_updated = 0
    matches_skipped_conflict = 0
    draws_inserted = 0
    draws_updated = 0

    try:
        for row in parsed["matches"]:
            params = (
                row["draw_date"],
                row["position"],
                row["home_team"],
                row["away_team"],
                row["home_goals"],
                row["away_goals"],
            )
            if overwrite_matches:
                cur.execute(
                    """
                    INSERT INTO quiniela_matches
                        (lottery_code, draw_date, position, home_team, away_team, home_goals, away_goals)
                    VALUES ('quiniela', %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (lottery_code, draw_date, position)
                    DO UPDATE SET
                        home_team = EXCLUDED.home_team,
                        away_team = EXCLUDED.away_team,
                        home_goals = EXCLUDED.home_goals,
                        away_goals = EXCLUDED.away_goals,
                        updated_at = NOW()
                    RETURNING (xmax = 0) AS inserted
                    """,
                    params,
                )
                inserted = bool(cur.fetchone()[0])
                matches_inserted += 1 if inserted else 0
                matches_updated += 0 if inserted else 1
            else:
                cur.execute(
                    """
                    INSERT INTO quiniela_matches
                        (lottery_code, draw_date, position, home_team, away_team, home_goals, away_goals)
                    VALUES ('quiniela', %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (lottery_code, draw_date, position) DO NOTHING
                    RETURNING id
                    """,
                    params,
                )
                if cur.fetchone():
                    matches_inserted += 1
                else:
                    matches_skipped_conflict += 1

        for draw in parsed["draws"]:
            if overwrite_draws:
                cur.execute(
                    """
                    INSERT INTO draws
                        (lottery_code, draw_date, numbers, source, raw_data)
                    VALUES ('quiniela', %s, %s, %s, %s)
                    ON CONFLICT (lottery_code, draw_date)
                    DO UPDATE SET
                        numbers = EXCLUDED.numbers,
                        source = EXCLUDED.source,
                        raw_data = EXCLUDED.raw_data
                    RETURNING (xmax = 0) AS inserted
                    """,
                    (
                        draw["draw_date"],
                        draw["numbers"],
                        SOURCE,
                        psycopg2.extras.Json(draw["raw"]),
                    ),
                )
                inserted = bool(cur.fetchone()[0])
                draws_inserted += 1 if inserted else 0
                draws_updated += 0 if inserted else 1
            else:
                cur.execute(
                    """
                    INSERT INTO draws
                        (lottery_code, draw_date, numbers, source, raw_data)
                    VALUES ('quiniela', %s, %s, %s, %s)
                    ON CONFLICT (lottery_code, draw_date) DO NOTHING
                    RETURNING id
                    """,
                    (
                        draw["draw_date"],
                        draw["numbers"],
                        SOURCE,
                        psycopg2.extras.Json(draw["raw"]),
                    ),
                )
                if cur.fetchone():
                    draws_inserted += 1

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    return {
        "season": parsed["season"],
        "competition": parsed["competition"],
        "jornadas_seen": parsed["jornadas"],
        "matches_seen": len(parsed["matches"]),
        "matches_inserted": matches_inserted,
        "matches_updated": matches_updated,
        "matches_skipped_conflict": matches_skipped_conflict,
        "draws_seen_complete": len(parsed["draws"]),
        "draws_skipped_incomplete": len(parsed["incomplete_draws"]),
        "draws_skip_reason": "draws solo se carga con 14 signos + marcador P15; los historiales parciales quedan en quiniela_matches",
        "draws_inserted": draws_inserted,
        "draws_updated": draws_updated,
        "incomplete_draws_sample": parsed["incomplete_draws"][:5],
        "rejected": parsed["rejected"][:20],
        "rejected_count": len(parsed["rejected"]),
    }


def sync_quiniela_draws_from_matches(
    db_url: str,
    overwrite_draws: bool = True,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> dict:
    import psycopg2
    import psycopg2.extras

    where = ["lottery_code='quiniela'"]
    params: list[Any] = []
    if from_date:
        where.append("draw_date >= %s")
        params.append(from_date)
    if to_date:
        where.append("draw_date <= %s")
        params.append(to_date)

    conn = psycopg2.connect(db_url)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    inserted = 0
    updated = 0
    skipped_existing = 0
    skipped_incomplete: list[dict] = []

    try:
        cur.execute(
            f"""
            SELECT draw_date, position, home_team, away_team, home_goals, away_goals
            FROM quiniela_matches
            WHERE {' AND '.join(where)}
            ORDER BY draw_date, position
            """,
            tuple(params),
        )
        grouped: dict[str, list[dict]] = {}
        for row in cur.fetchall():
            key = row["draw_date"].isoformat()
            grouped.setdefault(key, []).append(dict(row))

        for draw_date, rows in grouped.items():
            by_pos = {int(row["position"]): row for row in rows}
            missing_positions = [pos for pos in range(1, 16) if pos not in by_pos]
            missing_scores = [
                pos for pos, row in by_pos.items()
                if row.get("home_goals") is None or row.get("away_goals") is None
            ]
            if missing_positions or missing_scores:
                skipped_incomplete.append({
                    "date": draw_date,
                    "positions": sorted(by_pos),
                    "matches": len(by_pos),
                    "missing_positions": missing_positions,
                    "missing_scores": sorted(missing_scores),
                    "reason": "draws requiere P1-P14 con marcador y P15 con marcador",
                })
                continue

            signs: list[int] = []
            invalid_positions: list[int] = []
            for pos in range(1, 15):
                row = by_pos[pos]
                sign = _sign_from_score(row["home_goals"], row["away_goals"])
                if sign not in (1, 2, 3):
                    invalid_positions.append(pos)
                    continue
                signs.append(sign)

            p15 = by_pos[15]
            p15_home = _goal_bucket(p15["home_goals"])
            p15_away = _goal_bucket(p15["away_goals"])
            if invalid_positions or p15_home is None or p15_away is None:
                skipped_incomplete.append({
                    "date": draw_date,
                    "positions": sorted(by_pos),
                    "matches": len(by_pos),
                    "invalid_positions": invalid_positions,
                    "reason": "no se pudo evaluar algun resultado",
                })
                continue

            numbers = signs + [p15_home, p15_away]
            raw_matches = [
                {
                    "position": int(row["position"]),
                    "home_team": row["home_team"],
                    "away_team": row["away_team"],
                    "home_goals": row["home_goals"],
                    "away_goals": row["away_goals"],
                }
                for row in rows
            ]
            raw_data = {
                "source": MATCHES_SOURCE,
                "draw_date": draw_date,
                "matches": raw_matches,
            }

            if overwrite_draws:
                cur.execute(
                    """
                    INSERT INTO draws
                        (lottery_code, draw_date, numbers, source, raw_data)
                    VALUES ('quiniela', %s, %s, %s, %s)
                    ON CONFLICT (lottery_code, draw_date)
                    DO UPDATE SET
                        numbers = EXCLUDED.numbers,
                        source = EXCLUDED.source,
                        raw_data = EXCLUDED.raw_data
                    RETURNING (xmax = 0) AS inserted
                    """,
                    (draw_date, numbers, MATCHES_SOURCE, psycopg2.extras.Json(raw_data)),
                )
                was_inserted = bool(cur.fetchone()["inserted"])
                inserted += 1 if was_inserted else 0
                updated += 0 if was_inserted else 1
            else:
                cur.execute(
                    """
                    INSERT INTO draws
                        (lottery_code, draw_date, numbers, source, raw_data)
                    VALUES ('quiniela', %s, %s, %s, %s)
                    ON CONFLICT (lottery_code, draw_date) DO NOTHING
                    RETURNING id
                    """,
                    (draw_date, numbers, MATCHES_SOURCE, psycopg2.extras.Json(raw_data)),
                )
                if cur.fetchone():
                    inserted += 1
                else:
                    skipped_existing += 1

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    return {
        "dates_seen": len(grouped),
        "draws_inserted": inserted,
        "draws_updated": updated,
        "draws_skipped_existing": skipped_existing,
        "draws_skipped_incomplete": len(skipped_incomplete),
        "skipped_incomplete_sample": skipped_incomplete[:10],
        "source": MATCHES_SOURCE,
    }


def load_json_file(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def main() -> None:
    parser = argparse.ArgumentParser(description="Importa resultados de Quiniela/Liga desde JSON.")
    parser.add_argument("json_file")
    parser.add_argument("--db-url", default=os.getenv("DATABASE_URL", "postgresql://loterias:loterias123@localhost:5433/loterias"))
    parser.add_argument("--overwrite-matches", action="store_true")
    parser.add_argument("--no-overwrite-draws", action="store_true")
    args = parser.parse_args()

    payload = load_json_file(args.json_file)
    result = save_quiniela_results_payload(
        args.db_url,
        payload,
        overwrite_matches=args.overwrite_matches,
        overwrite_draws=not args.no_overwrite_draws,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
