"""
API REST — Analizador de Loterías Españolas
FastAPI + PostgreSQL + scraping SELAE automático
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Optional

import psycopg2
import psycopg2.extras
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from fastapi.middleware.cors import CORSMiddleware

from analysis import (
    analyze, analyze_bet, recommend_bets, compute_strategy_weights,
    quiniela_stats, quiniela_recommend, quiniela_analyze_bet,
    quiniela_hits, normalize_quiniela_numbers,
)
from auth          import require_auth
from scraper       import SELAEScraper
from quiniela_agent  import QuinielaAgent
from lottery_agent   import LotteryPatternAgent
from quiniela_json_importer import (
    load_json_file,
    save_quiniela_results_payload,
    sync_quiniela_draws_from_matches,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(name)s — %(message)s",
)
logger = logging.getLogger("loterias")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://loterias:loterias123@db:5432/loterias")
SYNC_ON_STARTUP = os.getenv("SYNC_ON_STARTUP", "true").lower() == "true"
LOTTERIES = ["primitiva", "euromillon", "gordo", "bonoloto", "quiniela"]

scraper = SELAEScraper(DATABASE_URL)
scheduler = AsyncIOScheduler()


# ── Helpers de BD ─────────────────────────────────────────────────────────────

def get_conn():
    return psycopg2.connect(DATABASE_URL)


def dict_rows(cur) -> list:
    cols = [c.name for c in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


# ── Tarea de sincronización ───────────────────────────────────────────────────

async def sync_all():
    logger.info("Iniciando sincronización de todas las loterías con la SELAE…")
    for code in LOTTERIES:
        try:
            result = await scraper.sync(code)
            logger.info(f"  {code}: {result}")
        except Exception as e:
            logger.error(f"  {code}: ERROR — {e}")


# ── Ciclo de vida ─────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Migración: crear tabla de predicciones si no existe (BD ya inicializada)
    try:
        conn = get_conn()
        cur  = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS prediction_results (
                id                  SERIAL       PRIMARY KEY,
                lottery_code        VARCHAR(20)  NOT NULL,
                target_date         DATE         NOT NULL,
                strategy_id         SMALLINT     NOT NULL DEFAULT -1,
                strategy_name       TEXT,
                predicted_numbers   INTEGER[]    NOT NULL,
                predicted_extras    INTEGER[],
                actual_numbers      INTEGER[],
                actual_extras       INTEGER[],
                main_hits           SMALLINT,
                extra_hits          SMALLINT,
                recorded_at         TIMESTAMPTZ  DEFAULT NOW(),
                UNIQUE (lottery_code, target_date, strategy_id)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_pred_lottery_date ON prediction_results(lottery_code, target_date DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_pred_strategy ON prediction_results(lottery_code, strategy_id)")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS quiniela_matches (
                id             SERIAL       PRIMARY KEY,
                lottery_code   VARCHAR(20)  NOT NULL DEFAULT 'quiniela',
                draw_date      DATE         NOT NULL,
                position       SMALLINT     NOT NULL CHECK (position BETWEEN 1 AND 15),
                home_team      TEXT         NOT NULL,
                away_team      TEXT         NOT NULL,
                home_goals     SMALLINT     DEFAULT NULL CHECK (home_goals IS NULL OR home_goals >= 0),
                away_goals     SMALLINT     DEFAULT NULL CHECK (away_goals IS NULL OR away_goals >= 0),
                created_at     TIMESTAMPTZ  DEFAULT NOW(),
                updated_at     TIMESTAMPTZ  DEFAULT NOW(),
                UNIQUE (lottery_code, draw_date, position)
            )
        """)
        cur.execute("ALTER TABLE quiniela_matches ADD COLUMN IF NOT EXISTS home_goals SMALLINT DEFAULT NULL")
        cur.execute("ALTER TABLE quiniela_matches ADD COLUMN IF NOT EXISTS away_goals SMALLINT DEFAULT NULL")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_quiniela_matches_date ON quiniela_matches(draw_date DESC)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_quiniela_matches_home ON quiniela_matches(LOWER(home_team))")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_quiniela_matches_away ON quiniela_matches(LOWER(away_team))")
        conn.commit()
        cur.close(); conn.close()
    except Exception as e:
        logger.warning(f"Migración prediction_results: {e}")

    # Sincronización diaria a las 22:30
    scheduler.add_job(sync_all, CronTrigger(hour=22, minute=30), id="daily_sync", replace_existing=True)
    scheduler.start()

    if SYNC_ON_STARTUP:
        asyncio.create_task(sync_all())

    yield

    scheduler.shutdown()


# ── Aplicación ────────────────────────────────────────────────────────────────

app = FastAPI(title="Analizador de Loterías", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Endpoints de estado ───────────────────────────────────────────────────────

@app.get("/api/status")
def get_status():
    """Estadísticas generales de cada lotería en BD."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT code, name, total_draws, first_draw, last_draw FROM lottery_stats")
        rows = dict_rows(cur)
        return {r["code"]: r for r in rows}
    finally:
        cur.close(); conn.close()


@app.get("/api/lotteries")
def get_lotteries():
    """Configuración de todas las loterías."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM lotteries ORDER BY code")
        return dict_rows(cur)
    finally:
        cur.close(); conn.close()


# ── Sorteos ───────────────────────────────────────────────────────────────────

@app.get("/api/draws/{lottery}")
def get_draws(
    lottery: str,
    limit: int = 500,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
):
    """Devuelve los sorteos almacenados, ordenados del más reciente al más antiguo."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        where = ["lottery_code=%s"]
        params: list = [lottery]
        if from_date:
            where.append("draw_date >= %s"); params.append(from_date)
        if to_date:
            where.append("draw_date <= %s"); params.append(to_date)

        sql = (
            f"SELECT draw_date, numbers, extra_numbers, complementario, reintegro, clave "
            f"FROM draws WHERE {' AND '.join(where)} "
            f"ORDER BY draw_date DESC LIMIT %s"
        )
        params.append(limit)
        cur.execute(sql, params)
        rows = dict_rows(cur)
        for r in rows:
            r["date"] = str(r.pop("draw_date"))
        return rows
    finally:
        cur.close(); conn.close()


@app.post("/api/draws/{lottery}")
def add_draw(lottery: str, body: dict):
    """Añade un sorteo manualmente."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO draws
                (lottery_code, draw_date, numbers, extra_numbers,
                 complementario, reintegro, clave, source)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'manual')
            ON CONFLICT (lottery_code, draw_date) DO NOTHING
            RETURNING id
            """,
            (
                lottery,
                body["date"],
                body["numbers"],
                body.get("extra_numbers"),
                body.get("complementario"),
                body.get("reintegro"),
                body.get("clave"),
            ),
        )
        inserted = cur.fetchone() is not None
        conn.commit()
        return {"inserted": inserted}
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


# ── Partidos y analisis por equipos de La Quiniela ────────────────────────────

class QuinielaMatchItem(BaseModel):
    position: int
    home_team: str
    away_team: str
    home_goals: Optional[int] = None
    away_goals: Optional[int] = None


class QuinielaMatchesBody(BaseModel):
    matches: List[QuinielaMatchItem]


def _quiniela_result_sign(numbers: list, position: int) -> Optional[int]:
    nums = normalize_quiniela_numbers(numbers or [])
    if not nums or position < 1 or position > 15:
        return None
    if position <= 14:
        return nums[position - 1]
    home_goals, away_goals = nums[14], nums[15]
    if home_goals > away_goals:
        return 1
    if home_goals == away_goals:
        return 2
    return 3


def _score_sign(home_goals: Optional[int], away_goals: Optional[int]) -> Optional[int]:
    if home_goals is None or away_goals is None:
        return None
    if home_goals > away_goals:
        return 1
    if home_goals == away_goals:
        return 2
    return 3


def _row_result_sign(row: dict) -> Optional[int]:
    score_sign = _score_sign(row.get("home_goals"), row.get("away_goals"))
    if score_sign:
        return score_sign
    return _quiniela_result_sign(row.get("numbers") or [], int(row.get("position") or 0))


def _campaign_for_date(value) -> str:
    s = str(value)
    year = int(s[:4])
    month = int(s[5:7])
    start = year if month >= 8 else year - 1
    return f"{start}/{str(start + 1)[-2:]}"


def _team_key(name: str) -> str:
    return " ".join((name or "").strip().lower().split())


def _load_quiniela_team_balance(cur, target_matches: list) -> dict:
    pairs = set()
    teams = set()
    for m in target_matches:
        home = _team_key(m.get("home_team") or "")
        away = _team_key(m.get("away_team") or "")
        if home and away and home != away:
            pairs.add((home, away))
            teams.add(home)
            teams.add(away)
    if not teams:
        return {}

    try:
        cur.execute(
            """
            SELECT team_1, team_2, "1", x, "2", goals_1, goals_2
            FROM team_balance
            WHERE LOWER(team_1) = ANY(%s) AND LOWER(team_2) = ANY(%s)
            """,
            (list(teams), list(teams)),
        )
    except Exception:
        return {}

    balance = {}
    for team_1, team_2, wins1, draws, wins2, goals1, goals2 in cur.fetchall():
        k1 = _team_key(team_1)
        k2 = _team_key(team_2)
        if not k1 or not k2 or k1 == k2:
            continue
        direct = {
            "home_wins": int(wins1 or 0),
            "draws": int(draws or 0),
            "away_wins": int(wins2 or 0),
            "goals_home": int(goals1 or 0),
            "goals_away": int(goals2 or 0),
        }
        balance[(k1, k2)] = direct
        if (k2, k1) not in balance:
            balance[(k2, k1)] = {
                "home_wins": int(wins2 or 0),
                "draws": int(draws or 0),
                "away_wins": int(wins1 or 0),
                "goals_home": int(goals2 or 0),
                "goals_away": int(goals1 or 0),
            }
    return balance


def _empty_team_stats(name: str) -> dict:
    return {
        "team": name,
        "matches": 0,
        "as_home": 0,
        "as_away": 0,
        "wins": 0,
        "draws": 0,
        "losses": 0,
        "home_wins": 0,
        "home_draws": 0,
        "home_losses": 0,
        "away_wins": 0,
        "away_draws": 0,
        "away_losses": 0,
        "points": 0,
        "goals_for": 0,
        "goals_against": 0,
        "goal_diff": 0,
        "scored_matches": 0,
    }


def _add_team_result(
    stats: dict,
    team: str,
    side: str,
    result: str,
    goals_for: Optional[int] = None,
    goals_against: Optional[int] = None,
) -> None:
    key = _team_key(team)
    if not key:
        return
    row = stats.setdefault(key, _empty_team_stats(team.strip()))
    row["matches"] += 1
    if side == "home":
        row["as_home"] += 1
        if result == "win":
            row["home_wins"] += 1
        elif result == "draw":
            row["home_draws"] += 1
        else:
            row["home_losses"] += 1
    else:
        row["as_away"] += 1
        if result == "win":
            row["away_wins"] += 1
        elif result == "draw":
            row["away_draws"] += 1
        else:
            row["away_losses"] += 1

    if result == "win":
        row["wins"] += 1
        row["points"] += 3
    elif result == "draw":
        row["draws"] += 1
        row["points"] += 1
    else:
        row["losses"] += 1
    if goals_for is not None and goals_against is not None:
        row["goals_for"] += goals_for
        row["goals_against"] += goals_against
        row["goal_diff"] += goals_for - goals_against
        row["scored_matches"] += 1


def _finalize_team_stats(row: dict) -> dict:
    matches = row["matches"] or 1
    as_home = row["as_home"] or 1
    as_away = row["as_away"] or 1
    out = dict(row)
    out.update({
        "win_pct": round(row["wins"] / matches * 100, 1),
        "draw_pct": round(row["draws"] / matches * 100, 1),
        "loss_pct": round(row["losses"] / matches * 100, 1),
        "home_win_pct": round(row["home_wins"] / as_home * 100, 1) if row["as_home"] else 0,
        "away_win_pct": round(row["away_wins"] / as_away * 100, 1) if row["as_away"] else 0,
        "points_per_match": round(row["points"] / matches, 2),
        "avg_goals_for": round(row["goals_for"] / row["scored_matches"], 2) if row["scored_matches"] else 0,
        "avg_goals_against": round(row["goals_against"] / row["scored_matches"], 2) if row["scored_matches"] else 0,
        "goal_diff_per_match": round(row["goal_diff"] / row["scored_matches"], 2) if row["scored_matches"] else 0,
    })
    return out


@app.get("/api/quiniela/matches/{draw_date}")
def get_quiniela_matches(draw_date: str):
    """Devuelve los equipos de P1-P15 para una jornada de Quiniela."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT position, home_team, away_team, home_goals, away_goals
            FROM quiniela_matches
            WHERE lottery_code='quiniela' AND draw_date=%s
            ORDER BY position
            """,
            (draw_date,),
        )
        return {
            "date": draw_date,
            "matches": dict_rows(cur),
        }
    finally:
        cur.close(); conn.close()


@app.post("/api/quiniela/matches/{draw_date}")
def save_quiniela_matches(
    draw_date: str,
    body: QuinielaMatchesBody,
    _user: dict = Depends(require_auth),
):
    """Guarda o actualiza los 15 partidos de una jornada de Quiniela."""
    cleaned = []
    seen = set()
    for item in body.matches:
        pos = int(item.position)
        home = " ".join(item.home_team.strip().split())
        away = " ".join(item.away_team.strip().split())
        home_goals = item.home_goals
        away_goals = item.away_goals
        if pos < 1 or pos > 15:
            raise HTTPException(400, "Las posiciones deben estar entre P1 y P15")
        if pos in seen:
            raise HTTPException(400, f"Posicion duplicada: P{pos}")
        if not home or not away:
            raise HTTPException(400, f"Faltan equipos en P{pos}")
        if (home_goals is None) != (away_goals is None):
            raise HTTPException(400, f"Si informas marcador en P{pos}, indica goles de ambos equipos")
        if home_goals is not None and (home_goals < 0 or away_goals < 0):
            raise HTTPException(400, f"Los goles de P{pos} no pueden ser negativos")
        cleaned.append((pos, home, away, home_goals, away_goals))
        seen.add(pos)
    if len(seen) != 15:
        raise HTTPException(400, "Debes informar los 15 partidos de la Quiniela")

    conn = get_conn()
    cur = conn.cursor()
    try:
        for pos, home, away, home_goals, away_goals in cleaned:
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
                """,
                (draw_date, pos, home, away, home_goals, away_goals),
            )
        conn.commit()
        return {"date": draw_date, "saved": len(cleaned)}
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


@app.post("/api/quiniela/import-results")
def import_quiniela_results(body: dict):
    """Importa resultados JSON a quiniela_matches y, si hay 15 partidos, a draws."""
    overwrite_matches = bool(body.get("overwrite_matches", False))
    overwrite_draws = bool(body.get("overwrite_draws", True))
    if isinstance(body.get("data"), dict):
        payload = body["data"]
    elif body.get("file_path"):
        payload = load_json_file(str(body["file_path"]))
    else:
        payload = {
            key: value
            for key, value in body.items()
            if key not in ("overwrite_matches", "overwrite_draws")
        }
    if not isinstance(payload, dict) or not payload.get("jornadas"):
        raise HTTPException(400, "Debes enviar un JSON con la clave jornadas")
    try:
        return save_quiniela_results_payload(
            DATABASE_URL,
            payload,
            overwrite_matches=overwrite_matches,
            overwrite_draws=overwrite_draws,
        )
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/quiniela/sync-draws-from-matches")
def sync_quiniela_draws_from_matches_endpoint(body: dict | None = None):
    """Reconstruye draws de Quiniela desde quiniela_matches cuando hay P1-P15 completos."""
    body = body or {}
    try:
        return sync_quiniela_draws_from_matches(
            DATABASE_URL,
            overwrite_draws=bool(body.get("overwrite_draws", True)),
            from_date=body.get("from_date"),
            to_date=body.get("to_date"),
        )
    except Exception as e:
        raise HTTPException(400, str(e))


@app.get("/api/quiniela/team-analysis")
def get_quiniela_team_analysis(team: Optional[str] = None, limit: int = 500):
    """Analiza resultados historicos de Quiniela por equipo local/visitante."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT qm.draw_date, qm.position, qm.home_team, qm.away_team,
                   qm.home_goals, qm.away_goals, d.numbers
            FROM quiniela_matches qm
            LEFT JOIN draws d
              ON d.lottery_code='quiniela'
             AND d.draw_date = qm.draw_date
            WHERE qm.lottery_code='quiniela'
            ORDER BY qm.draw_date DESC, qm.position
            LIMIT %s
            """,
            (limit,),
        )
        rows = dict_rows(cur)
        stats = {}
        recent = []
        selected_key = _team_key(team or "")

        for r in rows:
            sign = _row_result_sign(r)
            if sign not in (1, 2, 3):
                continue
            home = r["home_team"]
            away = r["away_team"]
            hg = r.get("home_goals")
            ag = r.get("away_goals")
            if sign == 1:
                home_result, away_result, label = "win", "loss", "1"
            elif sign == 2:
                home_result, away_result, label = "draw", "draw", "X"
            else:
                home_result, away_result, label = "loss", "win", "2"

            _add_team_result(stats, home, "home", home_result, hg, ag)
            _add_team_result(stats, away, "away", away_result, ag, hg)

            if selected_key and selected_key in (_team_key(home), _team_key(away)):
                is_home = selected_key == _team_key(home)
                recent.append({
                    "date": str(r["draw_date"]),
                    "position": r["position"],
                    "home_team": home,
                    "away_team": away,
                    "sign": label,
                    "side": "home" if is_home else "away",
                    "result": home_result if is_home else away_result,
                    "score": f"{hg}-{ag}" if hg is not None and ag is not None else None,
                    "campaign": _campaign_for_date(r["draw_date"]),
                })

        teams = [_finalize_team_stats(v) for v in stats.values()]
        teams.sort(key=lambda x: (-x["matches"], x["team"].lower()))
        selected = None
        if selected_key and selected_key in stats:
            selected = _finalize_team_stats(stats[selected_key])

        return {
            "total_rows": len(rows),
            "teams": teams,
            "selected_team": selected,
            "recent_matches": recent[:30],
        }
    finally:
        cur.close(); conn.close()


def _next_quiniela_date_iso() -> str:
    today = date.today()
    for offset in range(8):
        candidate = today + timedelta(days=offset)
        if candidate.weekday() == 6:
            return candidate.isoformat()
    return today.isoformat()


def _safe_profile(stats: dict, team: str) -> dict:
    key = _team_key(team)
    return _finalize_team_stats(stats[key]) if key in stats else _finalize_team_stats(_empty_team_stats(team))


def _points_for_result(result: str) -> int:
    return 3 if result == "win" else 1 if result == "draw" else 0


def _add_context_result(
    stats: dict,
    team: str,
    side: str,
    result: str,
    goals_for: Optional[int],
    goals_against: Optional[int],
) -> None:
    _add_team_result(stats, team, side, result, goals_for, goals_against)


def _goal_bucket(value: float) -> int:
    if value >= 2.55:
        return 3
    if value >= 1.55:
        return 2
    if value >= 0.55:
        return 1
    return 0


def _mean_known(values: list, fallback: float) -> float:
    known = [v for v in values if v and v > 0]
    return sum(known) / len(known) if known else fallback


def _result_label(result: str) -> str:
    return {"win": "V", "draw": "E", "loss": "D"}.get(result, "?")


def _recent_form(rows: list, team: str, limit: int = 5) -> dict:
    team_rows = sorted(rows, key=lambda r: str(r["date"]), reverse=True)[:limit]
    wins = sum(1 for r in team_rows if r["result"] == "win")
    draws = sum(1 for r in team_rows if r["result"] == "draw")
    losses = sum(1 for r in team_rows if r["result"] == "loss")
    points = wins * 3 + draws
    weights = [1.0, 0.82, 0.66, 0.52, 0.4]
    weighted_points = 0.0
    weighted_max = 0.0
    for idx, r in enumerate(team_rows):
        weight = weights[idx] if idx < len(weights) else weights[-1]
        weighted_points += _points_for_result(r["result"]) * weight
        weighted_max += 3 * weight
    form = "".join(_result_label(r["result"]) for r in team_rows)

    streak_type = None
    streak_count = 0
    if team_rows:
        streak_type = team_rows[0]["result"]
        for r in team_rows:
            if r["result"] == streak_type:
                streak_count += 1
            else:
                break
    streak_score = streak_count if streak_type == "win" else -streak_count if streak_type == "loss" else 0
    label_map = {"win": "victorias", "draw": "empates", "loss": "derrotas"}
    return {
        "team": team,
        "matches": len(team_rows),
        "form": form or "-",
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "points": points,
        "points_per_match": round(points / len(team_rows), 2) if team_rows else 0,
        "weighted_points_pct": round(weighted_points / weighted_max * 100, 1) if weighted_max else 0,
        "streak_type": streak_type,
        "streak_count": streak_count,
        "streak_score": streak_score,
        "streak_label": f"{streak_count} {label_map.get(streak_type, 'partidos')}" if streak_type else "sin datos",
        "matches_detail": team_rows,
    }


def _score_streak(scores: dict, home_recent: dict, away_recent: dict, home: str, away: str, reasons: list) -> None:
    recent_diff = home_recent["points_per_match"] - away_recent["points_per_match"]
    weighted_diff = (home_recent["weighted_points_pct"] - away_recent["weighted_points_pct"]) / 100
    if recent_diff > 0:
        scores[1] += recent_diff * 0.85 + max(weighted_diff, 0) * 0.55
    elif recent_diff < 0:
        scores[3] += abs(recent_diff) * 0.85 + max(abs(weighted_diff), 0) * 0.55
    if abs(recent_diff) < 0.25 and home_recent["matches"] and away_recent["matches"]:
        scores[2] += (0.25 - abs(recent_diff)) * 0.65

    home_streak = home_recent["streak_score"]
    away_streak = away_recent["streak_score"]
    if home_streak > 0:
        scores[1] += min(home_streak, 4) * 0.22
        reasons.append(f"Racha local: {home} suma {home_recent['streak_label']}")
    elif home_streak < 0:
        scores[3] += min(abs(home_streak), 4) * 0.18
        reasons.append(f"Racha local negativa: {home} suma {home_recent['streak_label']}")
    elif home_recent["streak_type"] == "draw":
        scores[2] += min(home_recent["streak_count"], 3) * 0.13

    if away_streak > 0:
        scores[3] += min(away_streak, 4) * 0.22
        reasons.append(f"Racha visitante: {away} suma {away_recent['streak_label']}")
    elif away_streak < 0:
        scores[1] += min(abs(away_streak), 4) * 0.18
        reasons.append(f"Racha visitante negativa: {away} suma {away_recent['streak_label']}")
    elif away_recent["streak_type"] == "draw":
        scores[2] += min(away_recent["streak_count"], 3) * 0.13


def build_quiniela_team_context(
    target_matches: list,
    history_rows: list,
    target_date: str,
    team_balance: dict | None = None,
) -> dict:
    """Construye una prediccion basada en historico de equipos, H2H reciente y rachas."""
    if not target_matches:
        return {"available": False, "target_date": target_date, "fixtures": []}

    target_campaign = _campaign_for_date(target_date)
    total_stats = {}
    campaign_stats = {}
    home_side_stats = {}
    away_side_stats = {}
    h2h_rows = []
    recent_by_team = {}

    for r in history_rows:
        sign = _row_result_sign(r)
        if sign not in (1, 2, 3):
            continue
        home = r["home_team"]
        away = r["away_team"]
        hg = r.get("home_goals")
        ag = r.get("away_goals")
        if sign == 1:
            home_result, away_result = "win", "loss"
        elif sign == 2:
            home_result, away_result = "draw", "draw"
        else:
            home_result, away_result = "loss", "win"

        _add_context_result(total_stats, home, "home", home_result, hg, ag)
        _add_context_result(total_stats, away, "away", away_result, ag, hg)
        _add_context_result(home_side_stats, home, "home", home_result, hg, ag)
        _add_context_result(away_side_stats, away, "away", away_result, ag, hg)
        if _campaign_for_date(r["draw_date"]) == target_campaign:
            _add_context_result(campaign_stats, home, "home", home_result, hg, ag)
            _add_context_result(campaign_stats, away, "away", away_result, ag, hg)
        h2h_rows.append((r, sign, hg, ag))
        recent_by_team.setdefault(_team_key(home), []).append({
            "date": str(r["draw_date"]),
            "team": home,
            "opponent": away,
            "side": "home",
            "result": home_result,
            "goals_for": hg,
            "goals_against": ag,
            "score": f"{hg}-{ag}" if hg is not None and ag is not None else None,
        })
        recent_by_team.setdefault(_team_key(away), []).append({
            "date": str(r["draw_date"]),
            "team": away,
            "opponent": home,
            "side": "away",
            "result": away_result,
            "goals_for": ag,
            "goals_against": hg,
            "score": f"{ag}-{hg}" if hg is not None and ag is not None else None,
        })

    h2h_rows.sort(key=lambda item: str(item[0]["draw_date"]), reverse=True)

    fixtures = []
    signs = []
    confidence_values = []

    for m in sorted(target_matches, key=lambda x: int(x["position"])):
        pos = int(m["position"])
        home = m["home_team"]
        away = m["away_team"]
        home_total = _safe_profile(total_stats, home)
        away_total = _safe_profile(total_stats, away)
        home_campaign = _safe_profile(campaign_stats, home)
        away_campaign = _safe_profile(campaign_stats, away)
        home_home = _safe_profile(home_side_stats, home)
        away_away = _safe_profile(away_side_stats, away)
        home_recent = _recent_form(recent_by_team.get(_team_key(home), []), home)
        away_recent = _recent_form(recent_by_team.get(_team_key(away), []), away)

        scores = {1: 1.12, 2: 0.82, 3: 1.0}
        reasons = []

        h2h_balance = (team_balance or {}).get((_team_key(home), _team_key(away)))
        if h2h_balance:
            total_h2h = h2h_balance["home_wins"] + h2h_balance["draws"] + h2h_balance["away_wins"]
            if total_h2h:
                scores[1] += (h2h_balance["home_wins"] - h2h_balance["away_wins"]) * 0.12
                scores[3] += (h2h_balance["away_wins"] - h2h_balance["home_wins"]) * 0.12
                scores[2] += (h2h_balance["draws"] / total_h2h) * 0.55
                reasons.append(
                    f"H2H directo: {h2h_balance['home_wins']}-{h2h_balance['draws']}-{h2h_balance['away_wins']} "
                    f"(goles {h2h_balance['goals_home']}-{h2h_balance['goals_away']})"
                )

        total_diff = home_total["points_per_match"] - away_total["points_per_match"]
        side_diff = home_home["points_per_match"] - away_away["points_per_match"]
        campaign_diff = home_campaign["points_per_match"] - away_campaign["points_per_match"]
        goal_diff = (
            (home_total["goal_diff_per_match"] + home_home["goal_diff_per_match"]) / 2
            - (away_total["goal_diff_per_match"] + away_away["goal_diff_per_match"]) / 2
        )

        for diff, weight, label in (
            (total_diff, 0.42, "historico global"),
            (side_diff, 0.58, "local/visitante"),
            (campaign_diff, 0.72, "campaña actual"),
            (goal_diff, 0.45, "goal average"),
        ):
            if diff > 0:
                scores[1] += diff * weight
            elif diff < 0:
                scores[3] += abs(diff) * weight
            if abs(diff) < 0.22:
                scores[2] += (0.22 - abs(diff)) * weight
            if abs(diff) >= 0.35:
                leader = home if diff > 0 else away
                reasons.append(f"Ventaja {label}: {leader}")

        h2h_counts = {1: 0, 2: 0, 3: 0}
        recent_h2h_counts = {1: 0, 2: 0, 3: 0}
        recent_h2h = []
        for row, sign, _, _ in h2h_rows:
            row_home = _team_key(row["home_team"])
            row_away = _team_key(row["away_team"])
            home_key = _team_key(home)
            away_key = _team_key(away)
            oriented_sign = None
            if row_home == home_key and row_away == away_key:
                oriented_sign = sign
            elif row_home == away_key and row_away == home_key:
                oriented_sign = 2 if sign == 2 else 3 if sign == 1 else 1
            if oriented_sign:
                h2h_counts[oriented_sign] += 1
                if len(recent_h2h) < 5:
                    recent_h2h_counts[oriented_sign] += 1
                    recent_h2h.append({
                        "date": str(row["draw_date"]),
                        "home_team": row["home_team"],
                        "away_team": row["away_team"],
                        "score": f"{row.get('home_goals')}-{row.get('away_goals')}" if row.get("home_goals") is not None and row.get("away_goals") is not None else None,
                        "sign": oriented_sign,
                        "label": _QL_LABEL_FOR_SIGN(oriented_sign),
                    })
        h2h_total = sum(h2h_counts.values())
        if h2h_total:
            for sign, count in h2h_counts.items():
                scores[sign] += count / h2h_total * 0.45
            best_h2h = max((1, 2, 3), key=lambda s: h2h_counts[s])
            reasons.append(f"H2H historico favorece {_QL_LABEL_FOR_SIGN(best_h2h)} ({h2h_counts[best_h2h]}/{h2h_total})")
        recent_h2h_total = sum(recent_h2h_counts.values())
        if recent_h2h_total:
            for sign, count in recent_h2h_counts.items():
                scores[sign] += count / recent_h2h_total * 1.05
            best_recent_h2h = max((1, 2, 3), key=lambda s: recent_h2h_counts[s])
            reasons.append(f"H2H reciente favorece {_QL_LABEL_FOR_SIGN(best_recent_h2h)} ({recent_h2h_counts[best_recent_h2h]}/{recent_h2h_total})")

        _score_streak(scores, home_recent, away_recent, home, away, reasons)

        pick = max((1, 2, 3), key=lambda s: scores[s])
        total_score = sum(max(v, 0) for v in scores.values()) or 1
        confidence = round(scores[pick] / total_score * 100, 1)
        if pos <= 14:
            signs.append(pick)
            confidence_values.append(confidence)

        fixtures.append({
            "position": pos,
            "home_team": home,
            "away_team": away,
            "pick": pick,
            "label": _QL_LABEL_FOR_SIGN(pick),
            "confidence": confidence,
            "scores": {str(k): round(v, 3) for k, v in scores.items()},
            "reasons": reasons[:3],
            "home": home_total,
            "away": away_total,
            "home_campaign": home_campaign,
            "away_campaign": away_campaign,
            "home_home": home_home,
            "away_away": away_away,
            "h2h": h2h_counts,
            "recent_h2h": recent_h2h,
            "recent_h2h_counts": recent_h2h_counts,
            "home_recent": home_recent,
            "away_recent": away_recent,
            "h2h_balance": h2h_balance,
            "goal_average_edge": round(goal_diff, 2),
        })

    p15_match = next((m for m in target_matches if int(m["position"]) == 15), None)
    if p15_match:
        home = p15_match["home_team"]
        away = p15_match["away_team"]
        home_total = _safe_profile(total_stats, home)
        away_total = _safe_profile(total_stats, away)
        home_home = _safe_profile(home_side_stats, home)
        away_away = _safe_profile(away_side_stats, away)
        expected_home = _mean_known(
            [home_home["avg_goals_for"], home_total["avg_goals_for"], away_away["avg_goals_against"], away_total["avg_goals_against"]],
            1.2,
        )
        expected_away = _mean_known(
            [away_away["avg_goals_for"], away_total["avg_goals_for"], home_home["avg_goals_against"], home_total["avg_goals_against"]],
            1.0,
        )
    else:
        expected_home, expected_away = 1.0, 1.0

    p15 = [_goal_bucket(expected_home), _goal_bucket(expected_away)]
    numbers = (signs + [1] * 14)[:14] + p15
    return {
        "available": bool(signs),
        "target_date": target_date,
        "campaign": target_campaign,
        "numbers": numbers,
        "confidence": round(sum(confidence_values) / len(confidence_values), 1) if confidence_values else 0,
        "fixtures": fixtures,
        "p15_expected": {
            "home_goals": round(expected_home, 2),
            "away_goals": round(expected_away, 2),
            "bucket": p15,
        },
    }


def _QL_LABEL_FOR_SIGN(sign: int) -> str:
    return {1: "1", 2: "X", 3: "2"}.get(sign, "?")


@app.post("/api/draws/{lottery}/bulk")
def bulk_import(lottery: str, body: dict):
    """Importa una lista de sorteos de una vez (desde CSV).
    Valida que los números estén dentro del rango de la lotería
    y que la cantidad de números principales sea la correcta.
    """
    draws = body.get("draws", [])
    conn = get_conn()
    cur = conn.cursor()
    added = 0
    rejected = 0
    try:
        # Obtener config de la lotería para validar rangos
        cur.execute("SELECT max_main, main_count, max_extra FROM lotteries WHERE code=%s", (lottery,))
        lot_row = cur.fetchone()
        if not lot_row:
            raise HTTPException(404, f"Lotería no encontrada: {lottery}")
        max_main, main_count, max_extra = lot_row

        for d in draws:
            nums   = d.get("numbers", [])
            extras = d.get("extra_numbers") or []

            if lottery == "quiniela":
                nums = normalize_quiniela_numbers(nums)
                if not nums:
                    rejected += 1
                    continue
            else:
                # Validar cantidad de números principales
                if len(nums) != main_count:
                    rejected += 1
                    continue
                # Validar rango de números principales
                if not all(1 <= n <= max_main for n in nums):
                    rejected += 1
                    continue
            # Validar estrellas si aplica
            if max_extra and extras and not all(1 <= e <= max_extra for e in extras):
                rejected += 1
                continue

            cur.execute(
                """
                INSERT INTO draws
                    (lottery_code, draw_date, numbers, extra_numbers,
                     complementario, reintegro, clave, source)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'csv')
                ON CONFLICT (lottery_code, draw_date) DO NOTHING
                RETURNING id
                """,
                (
                    lottery,
                    d["date"],
                    nums,
                    extras or None,
                    d.get("complementario"),
                    d.get("reintegro"),
                    d.get("clave"),
                ),
            )
            if cur.fetchone():
                added += 1

        conn.commit()
        return {"added": added, "total": len(draws), "rejected": rejected}
    except HTTPException:
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


# ── Análisis ──────────────────────────────────────────────────────────────────

@app.get("/api/analysis/{lottery}")
def get_analysis(lottery: str, type: str = "all", limit: int = 500):
    """
    Ejecuta análisis estadístico.
    type: all | frequency | pairs | trios | stats | gaps
    """
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM lotteries WHERE code=%s", (lottery,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, f"Lotería no encontrada: {lottery}")
        lot = dict(zip([c.name for c in cur.description], row))

        cur.execute(
            """
            SELECT draw_date, numbers, extra_numbers, complementario, reintegro, clave
            FROM draws WHERE lottery_code=%s
            ORDER BY draw_date DESC LIMIT %s
            """,
            (lottery, limit),
        )
        draws = dict_rows(cur)
        for d in draws:
            d["draw_date"] = str(d["draw_date"])

        # La Quiniela usa análisis propio por posiciones
        if lottery == "quiniela":
            return {"quiniela": quiniela_stats(draws), "is_quiniela": True}
        return analyze(draws, lot, type)
    finally:
        cur.close(); conn.close()


# ── Recomendaciones ───────────────────────────────────────────────────────────

@app.get("/api/recommendations/{lottery}")
async def get_recommendations(
    lottery: str,
    limit: int = 500,
    as_of: Optional[str] = None,
    target_date: Optional[str] = None,
    _user: dict = Depends(require_auth),
):
    """
    Devuelve 5 apuestas recomendadas para el próximo sorteo.
    - as_of (YYYY-MM-DD): usa sólo sorteos anteriores a esa fecha (backtest).
    Las estrategias se ponderan automáticamente según su rendimiento histórico.
    """
    conn = get_conn()
    cur  = conn.cursor()
    try:
        cur.execute("SELECT * FROM lotteries WHERE code=%s", (lottery,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, f"Lotería no encontrada: {lottery}")
        lot = dict(zip([c.name for c in cur.description], row))

        # ── Sorteos (filtrados por fecha si as_of está presente) ────
        if as_of:
            cur.execute(
                """
                SELECT draw_date, numbers, extra_numbers, complementario, reintegro, clave
                FROM draws WHERE lottery_code=%s AND draw_date < %s
                ORDER BY draw_date DESC LIMIT %s
                """,
                (lottery, as_of, limit),
            )
        else:
            cur.execute(
                """
                SELECT draw_date, numbers, extra_numbers, complementario, reintegro, clave
                FROM draws WHERE lottery_code=%s
                ORDER BY draw_date DESC LIMIT %s
                """,
                (lottery, limit),
            )
        draws = dict_rows(cur)
        for d in draws:
            d["draw_date"] = str(d["draw_date"])

        # ── Pesos dinámicos basados en rendimiento histórico ─────────
        cur.execute(
            """
            SELECT strategy_id,
                   AVG(main_hits)::float AS avg_hits,
                   COUNT(*)              AS n
            FROM prediction_results
            WHERE lottery_code = %s AND main_hits IS NOT NULL AND strategy_id >= 1
            GROUP BY strategy_id
            """,
            (lottery,),
        )
        perf_rows = [(r[0], r[1], r[2]) for r in cur.fetchall()]
        weights = compute_strategy_weights(perf_rows)

        # La Quiniela usa lógica de recomendación propia
        if lottery == "quiniela":
            q_target_date = target_date or as_of or _next_quiniela_date_iso()
            cur.execute(
                """
                SELECT position, home_team, away_team, home_goals, away_goals
                FROM quiniela_matches
                WHERE lottery_code='quiniela' AND draw_date=%s
                ORDER BY position
                """,
                (q_target_date,),
            )
            target_matches = dict_rows(cur)

            history_params = [limit * 15]
            history_where = "qm.lottery_code='quiniela'"
            if q_target_date:
                history_where += " AND qm.draw_date < %s"
                history_params.insert(0, q_target_date)
            cur.execute(
                f"""
                SELECT qm.draw_date, qm.position, qm.home_team, qm.away_team,
                       qm.home_goals, qm.away_goals, d.numbers
                FROM quiniela_matches qm
                LEFT JOIN draws d
                  ON d.lottery_code='quiniela'
                 AND d.draw_date = qm.draw_date
                WHERE {history_where}
                  AND (
                      qm.home_goals IS NOT NULL
                      OR qm.away_goals IS NOT NULL
                      OR d.numbers IS NOT NULL
                  )
                ORDER BY qm.draw_date DESC, qm.position
                LIMIT %s
                """,
                tuple(history_params),
            )
            history_rows = dict_rows(cur)
            team_balance = _load_quiniela_team_balance(cur, target_matches)
            team_context = build_quiniela_team_context(
                target_matches,
                history_rows,
                q_target_date,
                team_balance=team_balance,
            )
            bets = quiniela_recommend(draws, team_context=team_context)
            return {
                "lottery":      lottery,
                "bets":         bets,
                "total_draws":  len(draws),
                "as_of":        as_of,
                "target_date":  q_target_date,
                "team_context": team_context,
                "weights_used": False,
                "is_quiniela":  True,
            }

        bets = recommend_bets(draws, lot, strategy_weights=weights or None)
        return {
            "lottery":      lottery,
            "bets":         bets,
            "total_draws":  len(draws),
            "as_of":        as_of,
            "weights_used": bool(weights),
        }
    finally:
        cur.close(); conn.close()


# ── Backtest: guardar predicciones ───────────────────────────────────────────

class SavePredictionBody(BaseModel):
    date: str                          # YYYY-MM-DD para la que se predice
    bets: List[dict]                   # lista de estrategias (id, numbers, extra_numbers, strategy)
    consensus: Optional[dict] = None   # apuesta consenso (numbers, extra_numbers)


@app.post("/api/predictions/{lottery}/save")
def save_prediction(lottery: str, body: SavePredictionBody):
    """
    Guarda las predicciones de cada estrategia (y el consenso) para una fecha concreta.
    Usa ON CONFLICT DO NOTHING para no sobrescribir si ya existen.
    """
    conn = get_conn()
    cur  = conn.cursor()
    saved = 0
    try:
        rows_to_insert = []
        for bet in body.bets:
            rows_to_insert.append((
                lottery, body.date,
                bet.get("id", 0),
                bet.get("strategy", ""),
                bet.get("numbers", []),
                bet.get("extra_numbers") or None,
            ))
        if body.consensus:
            rows_to_insert.append((
                lottery, body.date, -1, "Consenso",
                body.consensus.get("numbers", []),
                body.consensus.get("extra_numbers") or None,
            ))

        for row in rows_to_insert:
            cur.execute(
                """
                INSERT INTO prediction_results
                    (lottery_code, target_date, strategy_id, strategy_name,
                     predicted_numbers, predicted_extras)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT (lottery_code, target_date, strategy_id) DO NOTHING
                """,
                row,
            )
            if cur.rowcount:
                saved += 1

        conn.commit()
        return {"saved": saved, "total": len(rows_to_insert)}
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


# ── Diagnóstico de datos ─────────────────────────────────────────────────────

@app.get("/api/debug/data-integrity")
def check_data_integrity():
    """
    Comprueba si cada lotería tiene sorteos fuera de su rango configurado.
    Útil para detectar importaciones cruzadas (ej: datos de Primitiva en El Gordo).
    """
    conn = get_conn()
    cur  = conn.cursor()
    try:
        cur.execute("SELECT code, max_main, main_count, max_extra FROM lotteries")
        lotteries = cur.fetchall()
        report = {}
        for code, max_main, main_count, max_extra in lotteries:
            if code == "quiniela":
                cur.execute(
                    """
                    SELECT COUNT(*) FROM draws
                    WHERE lottery_code=%s
                      AND COALESCE(array_length(numbers,1),0) NOT IN (15,16)
                    """,
                    (code,),
                )
                wrong_count = cur.fetchone()[0]

                cur.execute(
                    """
                    SELECT COUNT(*) FROM draws
                    WHERE lottery_code=%s
                      AND (
                        COALESCE(array_length(numbers,1),0) NOT IN (15,16)
                        OR EXISTS (
                          SELECT 1 FROM generate_subscripts(numbers,1) i
                          WHERE
                            (i <= 14 AND (numbers[i] < 1 OR numbers[i] > 3))
                            OR (array_length(numbers,1) = 15 AND i = 15 AND (numbers[i] < 1 OR numbers[i] > 3))
                            OR (array_length(numbers,1) = 16 AND i IN (15,16) AND (numbers[i] < 0 OR numbers[i] > 3))
                        )
                      )
                    """,
                    (code,),
                )
                out_of_range = cur.fetchone()[0]
            else:
                # Sorteos con número incorrecto de bolas principales
                cur.execute(
                    """
                    SELECT COUNT(*) FROM draws
                    WHERE lottery_code=%s
                      AND array_length(numbers,1) != %s
                    """,
                    (code, main_count),
                )
                wrong_count = cur.fetchone()[0]

                # Sorteos con números fuera de rango
                cur.execute(
                    """
                    SELECT COUNT(*) FROM draws
                    WHERE lottery_code=%s
                      AND EXISTS (
                          SELECT 1 FROM unnest(numbers) n
                          WHERE n < 1 OR n > %s
                      )
                    """,
                    (code, max_main),
                )
                out_of_range = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM draws WHERE lottery_code=%s", (code,))
            total = cur.fetchone()[0]

            report[code] = {
                "total_draws":    total,
                "wrong_count":    wrong_count,
                "out_of_range":   out_of_range,
                "has_issues":     wrong_count > 0 or out_of_range > 0,
                "max_main":       max_main,
                "main_count":     main_count,
            }
        return report
    finally:
        cur.close(); conn.close()


@app.delete("/api/draws/{lottery}/invalid")
def delete_invalid_draws(lottery: str):
    """
    Elimina sorteos de una lotería que no cumplen las reglas de formato
    (número incorrecto de bolas o números fuera de rango).
    Devuelve cuántos se eliminaron.
    """
    conn = get_conn()
    cur  = conn.cursor()
    try:
        cur.execute("SELECT max_main, main_count FROM lotteries WHERE code=%s", (lottery,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, f"Lotería no encontrada: {lottery}")
        max_main, main_count = row

        if lottery == "quiniela":
            cur.execute(
                """
                DELETE FROM draws
                WHERE lottery_code = %s
                  AND (
                    COALESCE(array_length(numbers,1),0) NOT IN (15,16)
                    OR EXISTS (
                      SELECT 1 FROM generate_subscripts(numbers,1) i
                      WHERE
                        (i <= 14 AND (numbers[i] < 1 OR numbers[i] > 3))
                        OR (array_length(numbers,1) = 15 AND i = 15 AND (numbers[i] < 1 OR numbers[i] > 3))
                        OR (array_length(numbers,1) = 16 AND i IN (15,16) AND (numbers[i] < 0 OR numbers[i] > 3))
                    )
                  )
                """,
                (lottery,),
            )
        else:
            cur.execute(
                """
                DELETE FROM draws
                WHERE lottery_code = %s
                  AND (
                      array_length(numbers,1) != %s
                      OR EXISTS (
                          SELECT 1 FROM unnest(numbers) n
                          WHERE n < 1 OR n > %s
                      )
                  )
                """,
                (lottery, main_count, max_main),
            )
        deleted = cur.rowcount
        conn.commit()
        return {"lottery": lottery, "deleted": deleted}
    except HTTPException:
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


# ── Backtest: registrar resultado real ────────────────────────────────────────

class ActualResultBody(BaseModel):
    date: str
    numbers: List[int]
    extra_numbers: Optional[List[int]] = None
    complementario: Optional[int] = None
    reintegro:      Optional[int] = None
    clave:          Optional[int] = None


@app.post("/api/predictions/{lottery}/actual")
def save_actual_result(lottery: str, body: ActualResultBody):
    """
    Registra el resultado real de un sorteo y calcula los aciertos
    de cada predicción guardada para esa fecha.
    También inserta el sorteo en la tabla draws si no existe.
    """
    conn = get_conn()
    cur  = conn.cursor()
    try:
        actual_numbers = body.numbers
        if lottery == "quiniela":
            actual_numbers = normalize_quiniela_numbers(body.numbers)
            if not actual_numbers:
                raise HTTPException(400, "Formato de Quiniela inválido: usa 14 signos 1/X/2 y P15 como goles local/visitante 0,1,2,M")

        # 1. Insertar sorteo en draws (si no existe)
        cur.execute(
            """
            INSERT INTO draws
                (lottery_code, draw_date, numbers, extra_numbers,
                 complementario, reintegro, clave, source)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'manual')
            ON CONFLICT (lottery_code, draw_date) DO NOTHING
            RETURNING id
            """,
            (
                lottery, body.date,
                actual_numbers,
                body.extra_numbers or None,
                body.complementario,
                body.reintegro,
                body.clave,
            ),
        )
        draw_inserted = cur.fetchone() is not None

        # 2. Calcular aciertos para cada predicción guardada de esta fecha
        cur.execute(
            """
            SELECT id, predicted_numbers, predicted_extras
            FROM prediction_results
            WHERE lottery_code = %s AND target_date = %s
            """,
            (lottery, body.date),
        )
        pred_rows = cur.fetchall()

        updated = 0

        for pred_id, pred_nums, pred_extras in pred_rows:
            if lottery == "quiniela":
                main_hits = quiniela_hits(pred_nums or [], actual_numbers or [])
                extra_hits = None
            else:
                actual_set  = set(actual_numbers)
                extra_set   = set(body.extra_numbers or [])
                main_hits  = len(actual_set & set(pred_nums or []))
                extra_hits = len(extra_set  & set(pred_extras or [])) if pred_extras else None
            cur.execute(
                """
                UPDATE prediction_results
                SET actual_numbers = %s,
                    actual_extras  = %s,
                    main_hits      = %s,
                    extra_hits     = %s
                WHERE id = %s
                """,
                (
                    actual_numbers,
                    body.extra_numbers or None,
                    main_hits,
                    extra_hits,
                    pred_id,
                ),
            )
            updated += 1

        conn.commit()
        return {
            "draw_inserted": draw_inserted,
            "predictions_updated": updated,
            "date": body.date,
        }
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


# ── Backtest: rendimiento histórico por estrategia ────────────────────────────

@app.get("/api/predictions/{lottery}/performance")
def get_strategy_performance(lottery: str):
    """
    Retorna el rendimiento acumulado de cada estrategia basado en
    los resultados reales registrados en prediction_results.
    """
    conn = get_conn()
    cur  = conn.cursor()
    try:
        hit_threshold = 10 if lottery == "quiniela" else 3
        low_hit_threshold = 8 if lottery == "quiniela" else 2
        cur.execute(
            """
            SELECT
                strategy_id,
                strategy_name,
                COUNT(*)                                          AS total,
                ROUND(AVG(main_hits)::numeric, 3)                AS avg_main_hits,
                ROUND(AVG(extra_hits)::numeric, 3)               AS avg_extra_hits,
                SUM(CASE WHEN main_hits >= %s THEN 1 ELSE 0 END) AS hits_3plus,
                SUM(CASE WHEN main_hits >= %s THEN 1 ELSE 0 END) AS hits_2plus,
                MAX(main_hits)                                    AS best_hit,
                MIN(target_date)                                  AS first_date,
                MAX(target_date)                                  AS last_date
            FROM prediction_results
            WHERE lottery_code = %s AND main_hits IS NOT NULL
            GROUP BY strategy_id, strategy_name
            ORDER BY avg_main_hits DESC
            """,
            (hit_threshold, low_hit_threshold, lottery),
        )
        rows = dict_rows(cur)
        for r in rows:
            r["first_date"] = str(r["first_date"]) if r["first_date"] else None
            r["last_date"]  = str(r["last_date"])  if r["last_date"]  else None
            r["avg_main_hits"]  = float(r["avg_main_hits"])  if r["avg_main_hits"]  else 0
            r["avg_extra_hits"] = float(r["avg_extra_hits"]) if r["avg_extra_hits"] else 0

        # Pesos calculados para información
        perf_for_weights = [(r["strategy_id"], r["avg_main_hits"], r["total"]) for r in rows]
        weights = compute_strategy_weights(perf_for_weights)

        return {
            "lottery":  lottery,
            "rows":     rows,
            "weights":  weights,
            "has_data": len(rows) > 0,
            "hit_threshold": hit_threshold,
            "low_hit_threshold": low_hit_threshold,
        }
    finally:
        cur.close(); conn.close()


# ── Backtest: historial de predicciones ───────────────────────────────────────

@app.get("/api/predictions/{lottery}/history")
def get_prediction_history(lottery: str, limit: int = 30):
    """Lista de predicciones pasadas con sus resultados (si ya se registraron)."""
    conn = get_conn()
    cur  = conn.cursor()
    try:
        cur.execute(
            """
            SELECT
                target_date,
                strategy_id,
                strategy_name,
                predicted_numbers,
                predicted_extras,
                actual_numbers,
                main_hits,
                extra_hits,
                recorded_at
            FROM prediction_results
            WHERE lottery_code = %s
            ORDER BY target_date DESC, strategy_id
            LIMIT %s
            """,
            (lottery, limit * 6),   # 6 estrategias máx por fecha
        )
        rows = dict_rows(cur)
        for r in rows:
            r["target_date"]  = str(r["target_date"])
            r["recorded_at"]  = str(r["recorded_at"])
        return {"lottery": lottery, "history": rows}
    finally:
        cur.close(); conn.close()


# ── Análisis de apuesta ───────────────────────────────────────────────────────

class BetRequest(BaseModel):
    numbers: List[int]
    extra_numbers: Optional[List[int]] = None


@app.post("/api/analysis/{lottery}/bet")
def analyze_bet_endpoint(lottery: str, body: BetRequest, limit: int = 500):
    """
    Analiza una apuesta del usuario contra el historial de sorteos.
    Devuelve coincidencias históricas, calidad de cada número, apuesta mejorada, etc.
    """
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT * FROM lotteries WHERE code=%s", (lottery,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, f"Lotería no encontrada: {lottery}")
        lot = dict(zip([c.name for c in cur.description], row))

        cur.execute(
            """
            SELECT draw_date, numbers, extra_numbers, complementario, reintegro, clave
            FROM draws WHERE lottery_code=%s
            ORDER BY draw_date DESC LIMIT %s
            """,
            (lottery, limit),
        )
        draws = dict_rows(cur)
        for d in draws:
            d["draw_date"] = str(d["draw_date"])

        if lottery == "quiniela":
            return quiniela_analyze_bet(draws, body.numbers)
        return analyze_bet(draws, lot, body.numbers, body.extra_numbers)
    finally:
        cur.close(); conn.close()


# ── Sincronización manual ──────────────────────────────────────────────────────

@app.post("/api/sync/{lottery}")
async def sync_lottery(lottery: str):
    """Fuerza sincronización de una lotería con la SELAE ahora mismo."""
    if lottery not in LOTTERIES:
        raise HTTPException(404, f"Lotería no encontrada: {lottery}")
    result = await scraper.sync(lottery)
    return result


@app.post("/api/sync")
async def sync_all_endpoint():
    """Fuerza sincronización de todas las loterías."""
    results = []
    for code in LOTTERIES:
        try:
            r = await scraper.sync(code)
            results.append(r)
        except Exception as e:
            results.append({"lottery": code, "status": "error", "detail": str(e)})
    return results


# ── Datos de prueba ───────────────────────────────────────────────────────────

@app.post("/api/seed")
def seed_database(force: bool = False):
    """
    Llena la BD con sorteos históricos sintéticos (2020→hoy) si está vacía.
    Usa force=true para borrar los sintéticos y regenerarlos.
    Accede: POST http://localhost:8000/api/seed
    """
    from seed_data import seed
    try:
        result = seed(force=force)
        return {"status": "ok", "result": result}
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Diagnóstico SELAE ─────────────────────────────────────────────────────────

@app.get("/api/debug/connectivity")
async def debug_connectivity():
    """Comprueba si el contenedor puede llegar a la SELAE."""
    import httpx
    tests = {}
    urls = [
        ("selae_home",      "https://www.loteriasyapuestas.es/"),
        ("selae_servicios", "https://www.loteriasyapuestas.es/servicios/sorteos?game_id=LAPR&num_sorteos=1"),
        ("google",          "https://www.google.com/"),
    ]
    async with httpx.AsyncClient(timeout=10) as client:
        for name, url in urls:
            try:
                r = await client.get(url)
                tests[name] = {"status": r.status_code,
                               "content_type": r.headers.get("content-type",""),
                               "ok": r.status_code < 400,
                               "body_preview": r.text[:300]}
            except Exception as e:
                tests[name] = {"ok": False, "error": str(e)}
    return tests


@app.get("/api/debug/selae/{lottery}")
async def debug_selae(lottery: str):
    """
    Llama a todos los endpoints de la SELAE para esa lotería y devuelve
    la respuesta cruda. Útil para diagnosticar problemas de sincronización.
    Accede desde el navegador: http://localhost:8000/api/debug/selae/primitiva
    """
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT game_id FROM lotteries WHERE code=%s", (lottery,))
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row:
        raise HTTPException(404, f"Lotería no encontrada: {lottery}")
    game_id = row[0]
    return await scraper.raw_fetch(game_id)


@app.get("/api/debug/logs/{lottery}")
async def debug_sync_logs(lottery: str):
    """Lanza un sync y devuelve el resultado detallado (espera hasta completar)."""
    if lottery not in LOTTERIES:
        raise HTTPException(404, f"Lotería no encontrada: {lottery}")
    result = await scraper.sync(lottery)
    return result


# ── azarysuerte.es diagnóstico ────────────────────────────────────────────────

@app.get("/api/debug/azarysuerte/{lottery}")
async def debug_azarysuerte(lottery: str):
    """
    Prueba la conexión a azarysuerte.es y muestra los primeros sorteos obtenidos.
    Accede: http://localhost:8000/api/debug/azarysuerte/euromillon
    """
    if lottery not in LOTTERIES:
        raise HTTPException(404, f"Lotería no encontrada: {lottery}")
    import asyncio
    from scraper_azarysuerte import fetch_azarysuerte, CSV_CANDIDATES, HTML_PAGES
    loop = asyncio.get_event_loop()
    draws = await loop.run_in_executor(None, fetch_azarysuerte, lottery)
    return {
        "lottery":       lottery,
        "draws_found":   len(draws),
        "sample":        draws[:3] if draws else [],
        "csv_urls":      CSV_CANDIDATES.get(lottery, []),
        "html_url":      HTML_PAGES.get(lottery),
        "bs4_available": __import__("scraper_azarysuerte")._BS4,
    }


# ── Agente IA — análisis enriquecido de La Quiniela ──────────────────────────

@app.get("/api/quiniela/agent/{draw_date}")
def quiniela_agent_analyze(draw_date: str):
    """
    Agente de análisis para La Quiniela.
    Combina team_balance (H2H), historial quiniela_matches y datos web actuales.
    """
    conn = get_conn()
    agent = QuinielaAgent(conn, api_key=os.getenv("FOOTBALL_DATA_API_KEY", ""))
    try:
        result = agent.analyze(draw_date)
        return result
    except Exception as e:
        logger.error(f"QuinielaAgent error ({draw_date}): {e}", exc_info=True)
        raise HTTPException(500, f"Error en agente de análisis: {e}")
    finally:
        agent.close()
        conn.close()


@app.get("/api/quiniela/agent/{draw_date}/match/{position}")
def quiniela_agent_match_detail(draw_date: str, position: int):
    """Detalle del agente para un partido concreto (posición 1-15)."""
    conn = get_conn()
    agent = QuinielaAgent(conn, api_key=os.getenv("FOOTBALL_DATA_API_KEY", ""))
    try:
        result = agent.analyze(draw_date)
        if not result.get("available"):
            raise HTTPException(404, result.get("error", "Jornada no disponible"))
        fixture = next(
            (f for f in result["fixtures"] if f["position"] == position), None
        )
        if not fixture:
            raise HTTPException(404, f"No se encontró el partido en posición {position}")
        return fixture
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))
    finally:
        agent.close()
        conn.close()


# ── Gestión de team_balance ───────────────────────────────────────────────────

class TeamBalanceEntry(BaseModel):
    team_1:   str
    team_2:   str
    wins_1:   int = 0
    draws:    int = 0
    wins_2:   int = 0
    goals_1:  int = 0
    goals_2:  int = 0


@app.post("/api/quiniela/team-balance")
def upsert_team_balance(body: TeamBalanceEntry):
    """Inserta o actualiza el balance H2H entre dos equipos."""
    conn = get_conn()
    cur  = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO team_balance (team_1, team_2, "1", x, "2", goals_1, goals_2)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (team_1, team_2) DO UPDATE SET
                "1"=EXCLUDED."1", x=EXCLUDED.x, "2"=EXCLUDED."2",
                goals_1=EXCLUDED.goals_1, goals_2=EXCLUDED.goals_2,
                updated_at=NOW()
            """,
            (body.team_1.strip().lower(), body.team_2.strip().lower(),
             body.wins_1, body.draws, body.wins_2, body.goals_1, body.goals_2),
        )
        conn.commit()
        return {"ok": True, "team_1": body.team_1, "team_2": body.team_2}
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


@app.get("/api/quiniela/team-balance")
def get_team_balance(team: str = ""):
    """Lista el balance H2H. ?team=nombre filtra los cruces del equipo."""
    conn = get_conn()
    cur  = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    try:
        if team:
            t = team.strip().lower()
            cur.execute(
                """SELECT team_1, team_2, "1" AS wins_1, x AS draws, "2" AS wins_2,
                          goals_1, goals_2, updated_at
                   FROM team_balance
                   WHERE LOWER(team_1) LIKE %s OR LOWER(team_2) LIKE %s
                   ORDER BY team_1, team_2""",
                (f"%{t}%", f"%{t}%"),
            )
        else:
            cur.execute(
                """SELECT team_1, team_2, "1" AS wins_1, x AS draws, "2" AS wins_2,
                          goals_1, goals_2, updated_at
                   FROM team_balance ORDER BY team_1, team_2 LIMIT 500"""
            )
        rows = dict_rows(cur)
        for r in rows:
            r["updated_at"] = str(r["updated_at"]) if r["updated_at"] else None
        return {"team_balance": rows, "total": len(rows)}
    finally:
        cur.close(); conn.close()


@app.delete("/api/quiniela/web-form-cache")
def clear_web_form_cache():
    """Borra la caché de forma web para forzar recarga en la próxima consulta."""
    conn = get_conn()
    cur  = conn.cursor()
    try:
        cur.execute("DELETE FROM team_web_form")
        deleted = cur.rowcount
        conn.commit()
        return {"ok": True, "deleted": deleted}
    except Exception as e:
        conn.rollback()
        raise HTTPException(400, str(e))
    finally:
        cur.close(); conn.close()


# ── Agente IA — Loterias numéricas ────────────────────────────────────────────

NUMERIC_LOTTERIES = {"primitiva", "euromillon", "gordo", "bonoloto"}

@app.get("/api/lottery/{lottery_code}/agent")
def lottery_agent(lottery_code: str, limit: int = 300):
    """
    Analiza patrones matemáticos históricos de una lotería numérica y
    devuelve una predicción razonada.

    - lottery_code: primitiva | euromillon | gordo | bonoloto
    - limit: número de sorteos a analizar (default 300, max 1000)
    """
    code = lottery_code.lower()
    if code not in NUMERIC_LOTTERIES:
        raise HTTPException(400, f"'{lottery_code}' no es una lotería numérica válida. "
                                 f"Opciones: {', '.join(sorted(NUMERIC_LOTTERIES))}")
    limit = max(20, min(limit, 1000))
    conn = get_conn()
    try:
        agent = LotteryPatternAgent(code, conn)
        result = agent.analyze(limit=limit)
        if "error" in result:
            raise HTTPException(404, result["error"])
        return result
    except HTTPException:
        raise
    except Exception as e:
        log.exception("lottery_agent error for %s", code)
        raise HTTPException(500, f"Error en el agente: {e}")
    finally:
        conn.close()


# ── Health check ──────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    try:
        conn = get_conn()
        conn.close()
        return {"status": "ok", "db": "connected"}
    except Exception as e:
        raise HTTPException(503, f"DB no disponible: {e}")
