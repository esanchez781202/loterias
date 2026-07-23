"""
Agente de análisis para La Quiniela.

Combina tres fuentes de señales para cada partido:
  1. team_balance (BD)  — balance histórico total H2H
  2. quiniela_matches   — encuentros previos en la Quiniela con resultado
  3. Web (sofascore / football-data.org / scraping AS.com)
       — clasificación actual, últimos 5 partidos, forma reciente

El agente devuelve una lista de fixtures con:
  • pick (1/X/2), label, confidence (0-100)
  • score_breakdown — puntuaciones parciales por señal
  • reasons — explicaciones textuales (máx. 5)
  • web_home / web_away — datos de forma actuales (si se pudieron obtener)
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
import psycopg2
import psycopg2.extras

logger = logging.getLogger(__name__)

# ── Constantes ────────────────────────────────────────────────────────────────

FOOTBALL_DATA_URL = "https://api.football-data.org/v4"
SOFASCORE_URL     = "https://api.sofascore.com/api/v1"
AS_LIGA_URL       = "https://resultados.as.com/resultados/futbol/primera/clasificacion/"

# Variables de entorno opcionales
FOOTBALL_DATA_KEY = os.getenv("FOOTBALL_DATA_API_KEY", "")

# Etiquetas internas
_LABEL = {1: "1", 2: "X", 3: "2"}

# Umbrales de confianza
CONFIDENCE_HIGH   = 65
CONFIDENCE_MEDIUM = 50


# ── Normalización ─────────────────────────────────────────────────────────────

def _normalize(name: str) -> str:
    """Normaliza un nombre de equipo: minúsculas, sin tildes, sin puntuación extra."""
    s = unicodedata.normalize("NFD", (name or "").strip())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).lower().strip()
    return s


def _similarity(a: str, b: str) -> float:
    """Jaccard a nivel de bigramas."""
    def bigrams(s):
        return {s[i:i+2] for i in range(len(s) - 1)} if len(s) >= 2 else {s}

    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # substring rápido
    if na in nb or nb in na:
        return 0.85
    bg_a, bg_b = bigrams(na), bigrams(nb)
    inter = bg_a & bg_b
    union = bg_a | bg_b
    return len(inter) / len(union) if union else 0.0


def _best_match(target: str, candidates: list[dict], key: str = "name",
                min_score: float = 0.40) -> Optional[dict]:
    """Devuelve el candidato con mayor similitud por encima de min_score."""
    best, best_score = None, 0.0
    for c in candidates:
        s = _similarity(target, c.get(key, ""))
        if s > best_score:
            best_score = s
            best = c
    return best if best_score >= min_score else None


# ── Clientes web ──────────────────────────────────────────────────────────────

def _http_client() -> httpx.Client:
    return httpx.Client(
        timeout=10,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
            ),
            "Accept": "application/json, text/html",
        },
        follow_redirects=True,
    )


# ─── Sofascore (API no oficial) ───────────────────────────────────────────────

_SOFASCORE_COMPS = {
    "primera": 8,      # La Liga
    "segunda": 54,     # LaLiga2
    "primera_rfef": 804,
    "segunda_rfef": 805,
    "copa_rey": 329,
}


def _sofascore_standings(tournament_id: int, client: httpx.Client) -> list[dict]:
    """Devuelve la clasificación de un torneo desde Sofascore."""
    url = f"{SOFASCORE_URL}/unique-tournament/{tournament_id}/season/standings/total"
    try:
        r = client.get(url, headers={"Referer": "https://www.sofascore.com/"})
        if r.status_code != 200:
            return []
        data = r.json()
        rows = data.get("standings", [{}])[0].get("rows", [])
        out = []
        for row in rows:
            team = row.get("team", {})
            out.append({
                "name":           team.get("name", ""),
                "short_name":     team.get("shortName", ""),
                "id":             team.get("id"),
                "position":       row.get("position"),
                "played":         row.get("matches"),
                "won":            row.get("wins"),
                "drawn":          row.get("draws"),
                "lost":           row.get("losses"),
                "goals_for":      row.get("scoresFor"),
                "goals_against":  row.get("scoresAgainst"),
                "points":         row.get("points"),
            })
        return out
    except Exception as e:
        logger.debug(f"Sofascore standings error (tid={tournament_id}): {e}")
        return []


def _sofascore_team_form(team_id: int, client: httpx.Client) -> str:
    """Devuelve string de forma de los últimos 5 partidos: p.ej. 'WWDLW'."""
    url = f"{SOFASCORE_URL}/team/{team_id}/events/last/0"
    try:
        r = client.get(url, headers={"Referer": "https://www.sofascore.com/"})
        if r.status_code != 200:
            return ""
        events = r.json().get("events", [])
        # Los más recientes al final
        form_chars = []
        for evt in reversed(events[-5:]):
            ht = evt.get("homeTeam", {}).get("id")
            at = evt.get("awayTeam", {}).get("id")
            hs = evt.get("homeScore", {}).get("current")
            as_ = evt.get("awayScore", {}).get("current")
            if hs is None or as_ is None:
                continue
            if ht == team_id:
                form_chars.append("W" if hs > as_ else ("D" if hs == as_ else "L"))
            else:
                form_chars.append("W" if as_ > hs else ("D" if hs == as_ else "L"))
        return "".join(form_chars[-5:])
    except Exception as e:
        logger.debug(f"Sofascore form error (tid={team_id}): {e}")
        return ""


# ─── Football-data.org (API oficial con clave gratuita) ──────────────────────

def _football_data_standings(competition: str, client: httpx.Client,
                              api_key: str) -> list[dict]:
    """Clasif. desde football-data.org. competition = 'PD' | 'SD' etc."""
    if not api_key:
        return []
    try:
        r = client.get(
            f"{FOOTBALL_DATA_URL}/competitions/{competition}/standings",
            headers={"X-Auth-Token": api_key},
        )
        if r.status_code != 200:
            return []
        data = r.json()
        table = data.get("standings", [{}])[0].get("table", [])
        return [
            {
                "name":          row["team"]["name"],
                "short_name":    row["team"].get("shortName", ""),
                "tla":           row["team"].get("tla", ""),
                "position":      row["position"],
                "played":        row["playedGames"],
                "won":           row["won"],
                "drawn":         row["draw"],
                "lost":          row["lost"],
                "goals_for":     row["goalsFor"],
                "goals_against": row["goalsAgainst"],
                "points":        row["points"],
            }
            for row in table
        ]
    except Exception as e:
        logger.debug(f"football-data.org error ({competition}): {e}")
        return []


# ── Carga de forma: orquestador ───────────────────────────────────────────────

class WebFormFetcher:
    """
    Obtiene la forma actual de un equipo probando distintas fuentes en cascada.
    Los resultados se guardan en la tabla team_web_form para cache de ~6 h.
    """

    CACHE_HOURS = 6

    def __init__(self, db_conn, api_key: str = ""):
        self.conn    = db_conn
        self.api_key = api_key or FOOTBALL_DATA_KEY
        self._client: Optional[httpx.Client] = None
        # Clasificaciones cargadas en memoria durante esta sesión
        self._ss_cache: dict[int, list[dict]] = {}
        self._fd_cache: dict[str, list[dict]] = {}
        self._all_teams: list[dict] = []  # unión de todas las clasifs

    # -- Gestión del cliente HTTP

    def _get_client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = _http_client()
        return self._client

    def close(self):
        if self._client and not self._client.is_closed:
            self._client.close()

    # -- Caché DB

    def _cache_get(self, team_name: str) -> Optional[dict]:
        cur = self.conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.execute(
                "SELECT * FROM team_web_form WHERE LOWER(team_name)=LOWER(%s)",
                (team_name,),
            )
            row = cur.fetchone()
            if not row:
                return None
            fetched = row["fetched_at"]
            if fetched and (datetime.now(timezone.utc) - fetched) < timedelta(hours=self.CACHE_HOURS):
                return dict(row)
        except Exception:
            pass
        finally:
            cur.close()
        return None

    def _cache_put(self, data: dict):
        cur = self.conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO team_web_form
                    (team_name, competition, position, played, won, drawn, lost,
                     goals_for, goals_against, points, last_5, fetched_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())
                ON CONFLICT (team_name) DO UPDATE SET
                    competition=EXCLUDED.competition,
                    position=EXCLUDED.position,
                    played=EXCLUDED.played,
                    won=EXCLUDED.won,
                    drawn=EXCLUDED.drawn,
                    lost=EXCLUDED.lost,
                    goals_for=EXCLUDED.goals_for,
                    goals_against=EXCLUDED.goals_against,
                    points=EXCLUDED.points,
                    last_5=EXCLUDED.last_5,
                    fetched_at=NOW()
                """,
                (
                    data.get("team_name"), data.get("competition"),
                    data.get("position"), data.get("played"),
                    data.get("won"), data.get("drawn"), data.get("lost"),
                    data.get("goals_for"), data.get("goals_against"),
                    data.get("points"), data.get("last_5"),
                ),
            )
            self.conn.commit()
        except Exception as e:
            self.conn.rollback()
            logger.debug(f"Cache put error: {e}")
        finally:
            cur.close()

    # -- Carga de clasificaciones completas

    def _ensure_standings(self):
        """Carga (una vez por sesión) todas las clasificaciones disponibles."""
        if self._all_teams:
            return
        client = self._get_client()

        # Sofascore: Primera + Segunda
        for comp_name, tid in _SOFASCORE_COMPS.items():
            rows = _sofascore_standings(tid, client)
            if rows:
                for r in rows:
                    r["_source"]      = "sofascore"
                    r["_competition"] = comp_name
                    r["_ss_id"]       = r.get("id")
                self._ss_cache[tid] = rows
                self._all_teams.extend(rows)

        # football-data.org fallback si hay clave y sofascore falló para PD
        if not self._ss_cache.get(_SOFASCORE_COMPS["primera"]) and self.api_key:
            for comp_code in ("PD", "SD"):
                rows = _football_data_standings(comp_code, client, self.api_key)
                if rows:
                    for r in rows:
                        r["_source"]      = "football-data"
                        r["_competition"] = comp_code
                    self._fd_cache[comp_code] = rows
                    self._all_teams.extend(rows)

        logger.info(f"Clasificaciones cargadas: {len(self._all_teams)} equipos total")

    # -- API pública

    def get_form(self, team_name: str) -> Optional[dict]:
        """Devuelve dict con forma actual o None si no se encontró."""
        # 1. Caché DB
        cached = self._cache_get(team_name)
        if cached:
            return cached

        # 2. Cargar clasificaciones si hace falta
        self._ensure_standings()

        # 3. Buscar equipo por similitud
        match = _best_match(team_name, self._all_teams, key="name")
        if not match:
            match = _best_match(team_name, self._all_teams, key="short_name")

        if not match:
            return None

        # 4. Intentar obtener forma reciente (últimos 5) desde Sofascore
        last_5 = ""
        if match.get("_source") == "sofascore" and match.get("_ss_id"):
            try:
                last_5 = _sofascore_team_form(match["_ss_id"], self._get_client())
            except Exception:
                pass

        data = {
            "team_name":    match["name"],
            "competition":  match.get("_competition", ""),
            "position":     match.get("position"),
            "played":       match.get("played"),
            "won":          match.get("won"),
            "drawn":        match.get("drawn"),
            "lost":         match.get("lost"),
            "goals_for":    match.get("goals_for"),
            "goals_against":match.get("goals_against"),
            "points":       match.get("points"),
            "last_5":       last_5,
        }
        self._cache_put(data)
        return data


# ── Motor de puntuación ───────────────────────────────────────────────────────

def _form_score(form_str: str) -> float:
    """Convierte 'WWDLW' en puntuación normalizada [-1, 1]."""
    if not form_str:
        return 0.0
    weights = [1.0, 0.9, 0.8, 0.6, 0.5]  # más reciente = mayor peso
    total, gained = 0.0, 0.0
    for i, c in enumerate(reversed(form_str[:5])):
        w = weights[i]
        total += w
        if c == "W":
            gained += w
        elif c == "D":
            gained += w * 0.33
    return (gained / total - 0.5) * 2 if total else 0.0  # normalizado -1..1


def _ppm(row: Optional[dict]) -> float:
    """Points per match de un perfil DB."""
    if not row:
        return 0.0
    played = row.get("played") or 0
    if not played:
        return 0.0
    return (row.get("points") or 0) / played


def _web_signal(home_form: Optional[dict], away_form: Optional[dict]) -> tuple[dict, list[str]]:
    """
    Calcula puntuaciones incrementales {1: Δ, 2: Δ, 3: Δ} basadas en
    clasificación actual y forma reciente de los dos equipos.
    Devuelve (delta_scores, reasons).
    """
    delta = {1: 0.0, 2: 0.0, 3: 0.0}
    reasons = []

    if home_form and home_form.get("position") and away_form and away_form.get("position"):
        pos_diff = away_form["position"] - home_form["position"]
        # Cuanto más positivo pos_diff → local está más arriba → favorece 1
        if abs(pos_diff) >= 3:
            impact = min(abs(pos_diff) * 0.04, 0.6)
            if pos_diff > 0:
                delta[1] += impact
                reasons.append(
                    f"Clasif. web: {home_form['team_name']} "
                    f"(#{home_form['position']}) vs {away_form['team_name']} "
                    f"(#{away_form['position']}) — ventaja local"
                )
            else:
                delta[3] += impact
                reasons.append(
                    f"Clasif. web: {away_form['team_name']} "
                    f"(#{away_form['position']}) vs {home_form['team_name']} "
                    f"(#{home_form['position']}) — ventaja visitante"
                )
        elif abs(pos_diff) <= 2:
            delta[2] += 0.40
            reasons.append("Clasif. web: equipos muy igualados en tabla → empate probable")

    # Puntos por partido (web)
    h_ppm = _ppm(home_form)
    a_ppm = _ppm(away_form)
    ppm_diff = h_ppm - a_ppm
    if abs(ppm_diff) > 0.3:
        impact = min(abs(ppm_diff) * 0.5, 0.5)
        if ppm_diff > 0:
            delta[1] += impact
        else:
            delta[3] += impact

    # Forma reciente (last_5)
    h_fs = _form_score((home_form or {}).get("last_5", ""))
    a_fs = _form_score((away_form or {}).get("last_5", ""))
    fs_diff = h_fs - a_fs
    if abs(fs_diff) > 0.25:
        impact = min(abs(fs_diff) * 0.4, 0.4)
        if fs_diff > 0:
            delta[1] += impact
            if home_form:
                reasons.append(
                    f"Forma reciente {home_form['team_name']}: "
                    f"{home_form.get('last_5','')} (mejor)"
                )
        else:
            delta[3] += impact
            if away_form:
                reasons.append(
                    f"Forma reciente {away_form['team_name']}: "
                    f"{away_form.get('last_5','')} (mejor)"
                )
    elif abs(fs_diff) < 0.15 and (home_form or away_form):
        # Forma reciente muy pareja → empate más probable
        delta[2] += 0.25

    return delta, reasons


# ── Agente principal ──────────────────────────────────────────────────────────

class QuinielaAgent:
    """
    Analiza una jornada de La Quiniela combinando todas las fuentes disponibles.
    """

    def __init__(self, db_conn, api_key: str = ""):
        self.conn    = db_conn
        self.fetcher = WebFormFetcher(db_conn, api_key)

    def close(self):
        self.fetcher.close()

    # ── Carga de datos DB ─────────────────────────────────────────────────────

    def _load_target_matches(self, draw_date: str) -> list[dict]:
        cur = self.conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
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
            return [dict(r) for r in cur.fetchall()]
        finally:
            cur.close()

    def _load_team_balance(self, teams: set[str]) -> dict:
        """Carga balance H2H directo desde team_balance."""
        if not teams:
            return {}
        team_list = list(teams)
        cur = self.conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.execute(
                """
                SELECT team_1, team_2, "1", x, "2", goals_1, goals_2
                FROM team_balance
                WHERE LOWER(team_1) = ANY(%s) AND LOWER(team_2) = ANY(%s)
                """,
                (team_list, team_list),
            )
            balance = {}
            for row in cur.fetchall():
                k1 = _normalize(row["team_1"])
                k2 = _normalize(row["team_2"])
                balance[(k1, k2)] = {
                    "home_wins":  int(row["1"]  or 0),
                    "draws":      int(row["x"]  or 0),
                    "away_wins":  int(row["2"]  or 0),
                    "goals_home": int(row["goals_1"] or 0),
                    "goals_away": int(row["goals_2"] or 0),
                }
                if (k2, k1) not in balance:
                    balance[(k2, k1)] = {
                        "home_wins":  int(row["2"]  or 0),
                        "draws":      int(row["x"]  or 0),
                        "away_wins":  int(row["1"]  or 0),
                        "goals_home": int(row["goals_2"] or 0),
                        "goals_away": int(row["goals_1"] or 0),
                    }
            return balance
        finally:
            cur.close()

    def _load_quiniela_history(self, draw_date: str, limit_jornadas: int = 200) -> list[dict]:
        """Carga historial de quiniela_matches con resultado conocido."""
        cur = self.conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.execute(
                """
                SELECT qm.draw_date, qm.position, qm.home_team, qm.away_team,
                       qm.home_goals, qm.away_goals, d.numbers
                FROM quiniela_matches qm
                LEFT JOIN draws d
                  ON d.lottery_code='quiniela' AND d.draw_date=qm.draw_date
                WHERE qm.lottery_code='quiniela'
                  AND qm.draw_date < %s
                  AND (
                      qm.home_goals IS NOT NULL
                      OR d.numbers IS NOT NULL
                  )
                ORDER BY qm.draw_date DESC, qm.position
                LIMIT %s
                """,
                (draw_date, limit_jornadas * 15),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            cur.close()

    # ── Perfil estadístico por equipo a partir del historial ─────────────────

    def _build_team_profiles(self, history: list[dict]) -> dict:
        """
        Devuelve {team_key: {wins, draws, losses, home_wins, away_wins,
                              goals_for, goals_against, played}}.
        """
        profiles: dict[str, dict] = {}

        def _sign(hg, ag):
            if hg is None or ag is None:
                return None
            return 1 if hg > ag else (2 if hg == ag else 3)

        for row in history:
            hg, ag = row.get("home_goals"), row.get("away_goals")
            sign = _sign(hg, ag)
            # Intentar derivar resultado desde numbers[] si no hay goles
            if sign is None and row.get("numbers"):
                nums = row["numbers"]
                pos = row.get("position")
                if pos and 1 <= pos <= 15:
                    sign = nums[pos - 1]

            if sign not in (1, 2, 3):
                continue

            home = _normalize(row["home_team"])
            away = _normalize(row["away_team"])

            for key, side, win_sign in ((home, "home", 1), (away, "away", 3)):
                p = profiles.setdefault(key, {
                    "name": row["home_team"] if key == home else row["away_team"],
                    "played": 0, "wins": 0, "draws": 0, "losses": 0,
                    "home_played": 0, "home_wins": 0, "home_draws": 0, "home_losses": 0,
                    "away_played": 0, "away_wins": 0, "away_draws": 0, "away_losses": 0,
                    "goals_for": 0, "goals_against": 0, "points": 0,
                })
                p["played"] += 1
                if sign == 2:
                    p["draws"] += 1
                    p["points"] += 1
                elif sign == win_sign:
                    p["wins"] += 1
                    p["points"] += 3
                else:
                    p["losses"] += 1

                gf = (hg if side == "home" else ag) or 0
                ga = (ag if side == "home" else hg) or 0
                if gf or ga:
                    p["goals_for"]     += gf
                    p["goals_against"] += ga

                if side == "home":
                    p["home_played"] += 1
                    if sign == 2:       p["home_draws"] += 1
                    elif sign == 1:     p["home_wins"]  += 1
                    else:               p["home_losses"] += 1
                else:
                    p["away_played"] += 1
                    if sign == 2:       p["away_draws"] += 1
                    elif sign == 3:     p["away_wins"]  += 1
                    else:               p["away_losses"] += 1

        # Calcular ratios
        for p in profiles.values():
            n = p["played"] or 1
            p["ppm"]          = round(p["points"] / n, 3)
            p["win_pct"]      = round(p["wins"] / n * 100, 1)
            p["draw_pct"]     = round(p["draws"] / n * 100, 1)
            p["loss_pct"]     = round(p["losses"] / n * 100, 1)
            nh = p["home_played"] or 1
            na = p["away_played"] or 1
            p["home_win_pct"] = round(p["home_wins"] / nh * 100, 1)
            p["away_win_pct"] = round(p["away_wins"] / na * 100, 1)
            gn = p["played"] if (p["goals_for"] or p["goals_against"]) else 1
            p["avg_gf"]       = round(p["goals_for"]     / gn, 2)
            p["avg_ga"]       = round(p["goals_against"] / gn, 2)
            p["goal_diff"]    = p["goals_for"] - p["goals_against"]

        return profiles

    # ── Análisis específico P15: predicción de goles ─────────────────────────

    def _analyze_p15(
        self,
        home: str,
        away: str,
        profiles: dict,
        balance: dict,
        history: list[dict],
        home_form: Optional[dict],
        away_form: Optional[dict],
    ) -> dict:
        """
        Para el Pleno al 15 predice cuántos goles marcará cada equipo.
        Los goles se codifican como 0, 1, 2, 3 (donde 3 = 3 o más).
        Señales usadas:
          - Media de goles del local jugando en casa (perfil histórico)
          - Media de goles del visitante jugando fuera
          - Goles en enfrentamientos directos (team_balance y quiniela_matches)
          - Clasificación web (si disponible): goles a favor/en contra por partido
        """
        hk = _normalize(home)
        ak = _normalize(away)
        reasons: list[str] = []

        # ── 1. Media de goles del perfil histórico ────────────────────────────
        hp = profiles.get(hk)
        ap = profiles.get(ak)

        # Goles del local jugando en casa
        home_goals_home = 0.0
        away_goals_away = 0.0
        home_ga_home    = 0.0  # goles encajados como local
        away_ga_away    = 0.0  # goles encajados como visitante
        n_home_matches  = 0
        n_away_matches  = 0

        for row in history:
            rh = _normalize(row["home_team"])
            ra = _normalize(row["away_team"])
            hg = row.get("home_goals")
            ag = row.get("away_goals")
            if hg is None or ag is None:
                continue
            if rh == hk:
                home_goals_home += hg
                home_ga_home    += ag
                n_home_matches  += 1
            if ra == ak:
                away_goals_away += ag
                away_ga_away    += hg
                n_away_matches  += 1

        avg_home_scored   = home_goals_home / n_home_matches if n_home_matches else None
        avg_home_conceded = home_ga_home    / n_home_matches if n_home_matches else None
        avg_away_scored   = away_goals_away / n_away_matches if n_away_matches else None
        avg_away_conceded = away_ga_away    / n_away_matches if n_away_matches else None

        if avg_home_scored is not None:
            reasons.append(
                f"{home} como local: {avg_home_scored:.2f} goles/partido "
                f"({n_home_matches} encuentros en historial)"
            )
        if avg_away_scored is not None:
            reasons.append(
                f"{away} como visitante: {avg_away_scored:.2f} goles/partido "
                f"({n_away_matches} encuentros en historial)"
            )

        # ── 2. Goles en enfrentamientos directos (team_balance) ───────────────
        h2h = balance.get((hk, ak))
        h2h_home_avg = None
        h2h_away_avg = None
        if h2h:
            total_h2h = h2h["home_wins"] + h2h["draws"] + h2h["away_wins"]
            if total_h2h:
                h2h_home_avg = h2h["goals_home"] / total_h2h
                h2h_away_avg = h2h["goals_away"] / total_h2h
                reasons.append(
                    f"H2H directo: media {h2h_home_avg:.2f}-{h2h_away_avg:.2f} goles "
                    f"({total_h2h} partidos)"
                )

        # ── 3. Señal web: goles a favor/en contra por partido ─────────────────
        web_home_gf_pm = None
        web_away_gf_pm = None
        if home_form and home_form.get("played") and home_form.get("goals_for") is not None:
            web_home_gf_pm = home_form["goals_for"] / home_form["played"]
        if away_form and away_form.get("played") and away_form.get("goals_for") is not None:
            web_away_gf_pm = away_form["goals_for"] / away_form["played"]

        if web_home_gf_pm is not None:
            reasons.append(
                f"{home} (web): {web_home_gf_pm:.2f} goles/partido en temporada actual "
                f"(#{home_form.get('position','?')} en {home_form.get('competition','')})"
            )
        if web_away_gf_pm is not None:
            reasons.append(
                f"{away} (web): {web_away_gf_pm:.2f} goles/partido en temporada actual "
                f"(#{away_form.get('position','?')} en {away_form.get('competition','')})"
            )

        # ── 4. Estimación final ponderada ─────────────────────────────────────
        # Combinar señales disponibles con pesos
        #   historial propio (como local/visitante) → peso alto
        #   H2H directo                             → peso medio-alto
        #   web (temporada actual)                  → peso medio
        #   defensa rival como contrapeso           → peso bajo

        def _weighted_avg(*pairs) -> Optional[float]:
            """pairs = [(value, weight), ...] — ignora None"""
            vals = [(v, w) for v, w in pairs if v is not None]
            if not vals:
                return None
            total_w = sum(w for _, w in vals)
            return sum(v * w for v, w in vals) / total_w

        # Goles esperados del local
        # contraponemos: goles que el visitante encaja fuera como señal defensiva
        pred_home = _weighted_avg(
            (avg_home_scored,   0.45),
            (h2h_home_avg,      0.30),
            (web_home_gf_pm,    0.20),
            (avg_away_conceded, 0.15),  # defensa visitante
        )

        # Goles esperados del visitante
        pred_away = _weighted_avg(
            (avg_away_scored,   0.45),
            (h2h_away_avg,      0.30),
            (web_away_gf_pm,    0.20),
            (avg_home_conceded, 0.15),  # defensa local
        )

        # Si no hay ninguna señal, usar media española histórica
        if pred_home is None:
            pred_home = 1.5
            reasons.append("Sin historial del local — usando media española (1.5 goles)")
        if pred_away is None:
            pred_away = 1.0
            reasons.append("Sin historial del visitante — usando media española (1.0 goles)")

        # ── 5. Convertir a categoría 0/1/2/3 ─────────────────────────────────
        def _to_bucket(avg: float) -> int:
            """Convierte media de goles al bucket 0/1/2/3+ por umbral probabilístico."""
            if avg < 0.60:   return 0
            elif avg < 1.35: return 1
            elif avg < 2.20: return 2
            else:            return 3

        bucket_home = _to_bucket(pred_home)
        bucket_away = _to_bucket(pred_away)

        # Distribución de probabilidad de cada bucket (para visualización)
        import math

        def _goal_probs(mu: float) -> dict:
            """Distribución Poisson truncada en 3+ para la media mu."""
            probs = {}
            for k in range(3):
                probs[k] = math.exp(-mu) * (mu ** k) / math.factorial(k)
            probs[3] = max(0.0, 1.0 - sum(probs.values()))
            return {k: round(v * 100, 1) for k, v in probs.items()}

        probs_home = _goal_probs(pred_home)
        probs_away = _goal_probs(pred_away)

        # Confianza = probabilidad del bucket más probable
        confidence_home = probs_home[bucket_home]
        confidence_away = probs_away[bucket_away]
        confidence = round((confidence_home + confidence_away) / 2, 1)

        goal_labels = {0: "0", 1: "1", 2: "2", 3: "3+"}

        return {
            "position":          15,
            "home_team":         home,
            "away_team":         away,
            "is_p15":            True,
            "pick":              2,           # signo ficticio (P15 no tiene 1X2)
            "label":             f"{goal_labels[bucket_home]}-{goal_labels[bucket_away]}",
            "confidence":        confidence,
            "double_sign":       None,
            # Datos propios de P15
            "predicted_home_goals":  bucket_home,
            "predicted_away_goals":  bucket_away,
            "predicted_home_avg":    round(pred_home, 2),
            "predicted_away_avg":    round(pred_away, 2),
            "goal_label_home":       goal_labels[bucket_home],
            "goal_label_away":       goal_labels[bucket_away],
            "probs_home":            probs_home,
            "probs_away":            probs_away,
            # Desglose de señales
            "signals": {
                "hist_home_scored":   round(avg_home_scored, 2)   if avg_home_scored   is not None else None,
                "hist_away_scored":   round(avg_away_scored, 2)   if avg_away_scored   is not None else None,
                "hist_home_conceded": round(avg_home_conceded, 2) if avg_home_conceded is not None else None,
                "hist_away_conceded": round(avg_away_conceded, 2) if avg_away_conceded is not None else None,
                "h2h_home_avg":       round(h2h_home_avg, 2)      if h2h_home_avg      is not None else None,
                "h2h_away_avg":       round(h2h_away_avg, 2)      if h2h_away_avg      is not None else None,
                "web_home_gf_pm":     round(web_home_gf_pm, 2)    if web_home_gf_pm    is not None else None,
                "web_away_gf_pm":     round(web_away_gf_pm, 2)    if web_away_gf_pm    is not None else None,
            },
            "reasons":           reasons[:5],
            "web_home":          _slim_form(home_form),
            "web_away":          _slim_form(away_form),
            "h2h_balance":       h2h,
            "ql_history":        None,
            "home_profile":      _slim_profile(hp),
            "away_profile":      _slim_profile(ap),
        }

    # ── Análisis de un partido ────────────────────────────────────────────────

    def _analyze_match(
        self,
        position: int,
        home: str,
        away: str,
        profiles: dict,
        balance: dict,
        history: list[dict],
        home_form: Optional[dict],
        away_form: Optional[dict],
    ) -> dict:

        hk = _normalize(home)
        ak = _normalize(away)

        # Scores base: ventaja local moderada; empate equiparado al visitante.
        # En competiciones internacionales (Mundial, Eurocopa) el efecto local
        # es menor y los empates son más frecuentes que en ligas domésticas.
        scores = {1: 1.05, 2: 1.00, 3: 1.00}
        reasons: list[str] = []

        # ── 1. Balance H2H directo (team_balance) ────────────────────────────
        h2h = balance.get((hk, ak))
        if h2h:
            total = h2h["home_wins"] + h2h["draws"] + h2h["away_wins"]
            if total:
                scores[1] += (h2h["home_wins"] - h2h["away_wins"]) / total * 0.55
                scores[3] += (h2h["away_wins"] - h2h["home_wins"]) / total * 0.55
                scores[2] += h2h["draws"] / total * 0.55
                best = max((1, 2, 3), key=lambda s: h2h[{1:"home_wins",2:"draws",3:"away_wins"}[s]])
                reasons.append(
                    f"H2H total: {h2h['home_wins']}-{h2h['draws']}-{h2h['away_wins']} "
                    f"(goles {h2h['goals_home']}-{h2h['goals_away']}) "
                    f"→ favorece {_LABEL[best]}"
                )

        # ── 2. Historial en Quiniela ──────────────────────────────────────────
        ql_h2h = {1: 0, 2: 0, 3: 0}
        ql_recent = {1: 0, 2: 0, 3: 0}
        recent_count = 0
        for row in history:
            rh = _normalize(row["home_team"])
            ra = _normalize(row["away_team"])
            hg, ag = row.get("home_goals"), row.get("away_goals")
            sign = None
            if hg is not None and ag is not None:
                sign = 1 if hg > ag else (2 if hg == ag else 3)
            elif row.get("numbers"):
                pos = row.get("position")
                if pos and 1 <= pos <= 15:
                    sign = row["numbers"][pos - 1]
            if sign not in (1, 2, 3):
                continue
            oriented = None
            if rh == hk and ra == ak:
                oriented = sign
            elif rh == ak and ra == hk:
                oriented = 2 if sign == 2 else (3 if sign == 1 else 1)
            if oriented:
                ql_h2h[oriented] += 1
                if recent_count < 5:
                    ql_recent[oriented] += 1
                    recent_count += 1

        ql_total = sum(ql_h2h.values())
        if ql_total:
            for s, cnt in ql_h2h.items():
                scores[s] += cnt / ql_total * 0.50
            ql_best = max((1, 2, 3), key=lambda s: ql_h2h[s])
            draw_pct_ql = ql_h2h[2] / ql_total
            reasons.append(
                f"Historial Quiniela: {ql_h2h[1]}-{ql_h2h[2]}-{ql_h2h[3]} "
                f"({round(draw_pct_ql*100)}% empates) → favorece {_LABEL[ql_best]}"
            )
            # Si el porcentaje histórico de empates es alto (>35%), reforzar
            if draw_pct_ql > 0.35:
                scores[2] += (draw_pct_ql - 0.35) * 1.2
                reasons.append(
                    f"Alta tasa histórica de empates ({round(draw_pct_ql*100)}%) → bonus empate"
                )

        ql_rec_total = sum(ql_recent.values())
        if ql_rec_total:
            for s, cnt in ql_recent.items():
                scores[s] += cnt / ql_rec_total * 0.80

        # ── 3. Perfiles estadísticos (historial propio) ───────────────────────
        hp = profiles.get(hk)
        ap = profiles.get(ak)

        if hp and ap:
            ppm_diff = hp["ppm"] - ap["ppm"]
            home_side_diff = (
                hp.get("home_win_pct", 0) / 100 - ap.get("away_win_pct", 0) / 100
            )
            for diff, weight, label in (
                (ppm_diff,       0.45, "rendimiento general"),
                (home_side_diff, 0.55, "local/visitante"),
            ):
                if diff > 0.15:
                    scores[1] += diff * weight
                    reasons.append(f"Ventaja estadística {label}: {home}")
                elif diff < -0.15:
                    scores[3] += abs(diff) * weight
                    reasons.append(f"Ventaja estadística {label}: {away}")
                # Rango de equilibrio ampliado: < 0.20 ya señala empate probable
                if abs(diff) < 0.20:
                    scores[2] += (0.20 - abs(diff)) * weight * 1.5

            # Goal diff: si los goles esperados son parecidos → empate más probable
            gd_diff = hp.get("avg_gf", 0) - ap.get("avg_gf", 0)
            if abs(gd_diff) > 0.3:
                if gd_diff > 0:
                    scores[1] += min(gd_diff * 0.3, 0.3)
                else:
                    scores[3] += min(abs(gd_diff) * 0.3, 0.3)
            else:
                # Goles esperados muy similares → refuerzo adicional al empate
                scores[2] += (0.3 - abs(gd_diff)) * 0.5
        elif hp:
            scores[1] += 0.3
            reasons.append(f"{home} con historial conocido ({hp['played']} partidos)")
        elif ap:
            scores[3] += 0.3
            reasons.append(f"{away} con historial conocido ({ap['played']} partidos)")

        # ── 4. Señal web (clasificación + forma reciente) ─────────────────────
        web_delta, web_reasons = _web_signal(home_form, away_form)
        for s, delta in web_delta.items():
            scores[s] += delta
        reasons.extend(web_reasons)

        # ── Calcular predicción ───────────────────────────────────────────────
        pick = max((1, 2, 3), key=lambda s: scores[s])
        total_pos = sum(max(v, 0) for v in scores.values()) or 1
        confidence = round(scores[pick] / total_pos * 100, 1)

        # Doble signo si la diferencia entre el pick y el segundo es pequeña
        sorted_signs = sorted((1, 2, 3), key=lambda s: scores[s], reverse=True)
        second = sorted_signs[1]
        double = None
        if scores[pick] - scores[second] < 0.35 and confidence < 60:
            double = sorted([pick, second])

        return {
            "position":       position,
            "home_team":      home,
            "away_team":      away,
            "pick":           pick,
            "label":          _LABEL[pick],
            "confidence":     confidence,
            "double_sign":    double,        # [1,2] | [1,3] | [2,3] | None
            "score_breakdown": {
                str(k): round(v, 3) for k, v in scores.items()
            },
            "reasons":        reasons[:5],
            "web_home":       _slim_form(home_form),
            "web_away":       _slim_form(away_form),
            "h2h_balance":    h2h,
            "ql_history":     ql_h2h if ql_total else None,
            "home_profile":   _slim_profile(hp),
            "away_profile":   _slim_profile(ap),
        }

    # ── Entrada pública ───────────────────────────────────────────────────────

    def analyze(self, draw_date: str) -> dict:
        """
        Analiza la jornada draw_date (YYYY-MM-DD).
        Devuelve dict con:
          fixtures         — lista de 15 análisis por partido
          predicted_sign   — lista de 15 valores 1/2/3 (predicción consenso)
          web_available    — True si se pudo obtener datos de web
          sources          — fuentes utilizadas
          draw_date        — fecha de la jornada
        """
        # 1. Partidos objetivo
        matches = self._load_target_matches(draw_date)
        if not matches:
            return {
                "available":  False,
                "draw_date":  draw_date,
                "error":      "No hay partidos registrados para esta jornada. "
                              "Cárgalos primero en la sección de Gestión de Jornada.",
                "fixtures":   [],
            }

        # 2. Equipos involucrados
        teams = set()
        for m in matches:
            teams.add(_normalize(m["home_team"]))
            teams.add(_normalize(m["away_team"]))

        # 3. Datos BD
        balance  = self._load_team_balance(teams)
        history  = self._load_quiniela_history(draw_date)
        profiles = self._build_team_profiles(history)

        # 4. Datos web
        web_results: dict[str, Optional[dict]] = {}
        web_available = False
        for m in matches:
            for team in (m["home_team"], m["away_team"]):
                if team not in web_results:
                    try:
                        form = self.fetcher.get_form(team)
                        web_results[team] = form
                        if form:
                            web_available = True
                    except Exception as e:
                        logger.debug(f"Web form error for {team}: {e}")
                        web_results[team] = None

        # 5. Analizar cada partido
        fixtures = []
        for m in sorted(matches, key=lambda x: int(x["position"])):
            pos   = int(m["position"])
            home  = m["home_team"]
            away  = m["away_team"]
            if pos == 15:
                # P15 — Pleno al 15: análisis de goles, no de signo
                fixture = self._analyze_p15(
                    home       = home,
                    away       = away,
                    profiles   = profiles,
                    balance    = balance,
                    history    = history,
                    home_form  = web_results.get(home),
                    away_form  = web_results.get(away),
                )
            else:
                fixture = self._analyze_match(
                    position   = pos,
                    home       = home,
                    away       = away,
                    profiles   = profiles,
                    balance    = balance,
                    history    = history,
                    home_form  = web_results.get(home),
                    away_form  = web_results.get(away),
                )
            fixtures.append(fixture)

        # Para P1-P14: pick es 1/2/3. Para P15: lista [home_goals, away_goals]
        predicted_sign = []
        for f in fixtures:
            if f.get("is_p15"):
                predicted_sign.append([f["predicted_home_goals"], f["predicted_away_goals"]])
            else:
                predicted_sign.append(f["pick"])

        # 6. Estadísticas globales
        confidences   = [f["confidence"] for f in fixtures]
        avg_conf      = round(sum(confidences) / len(confidences), 1) if confidences else 0
        high_conf     = sum(1 for c in confidences if c >= CONFIDENCE_HIGH)
        medium_conf   = sum(1 for c in confidences if CONFIDENCE_MEDIUM <= c < CONFIDENCE_HIGH)
        with_double   = sum(1 for f in fixtures if f["double_sign"])
        with_web      = sum(1 for f in fixtures if f["web_home"] or f["web_away"])
        with_balance  = sum(1 for f in fixtures if f["h2h_balance"])
        with_ql_hist  = sum(1 for f in fixtures if f["ql_history"])

        # Detectar fuentes activas
        sources = []
        if with_balance:
            sources.append(f"H2H directo ({with_balance} partidos)")
        if with_ql_hist:
            sources.append(f"Historial Quiniela ({with_ql_hist} partidos)")
        if len(profiles):
            sources.append(f"Perfiles estadísticos ({len(profiles)} equipos)")
        if web_available:
            sources.append(f"Datos web actuales ({with_web} equipos)")

        return {
            "available":        True,
            "draw_date":        draw_date,
            "fixtures":         fixtures,
            "predicted_sign":   predicted_sign,
            "web_available":    web_available,
            "sources":          sources,
            "stats": {
                "avg_confidence":  avg_conf,
                "high_confidence": high_conf,
                "medium_confidence": medium_conf,
                "doubles_suggested": with_double,
                "with_web_data":   with_web,
                "with_h2h":        with_balance,
                "with_ql_history": with_ql_hist,
            },
        }


# ── Helpers de presentación ───────────────────────────────────────────────────

def _slim_form(form: Optional[dict]) -> Optional[dict]:
    if not form:
        return None
    return {
        "team_name":   form.get("team_name"),
        "competition": form.get("competition"),
        "position":    form.get("position"),
        "points":      form.get("points"),
        "played":      form.get("played"),
        "won":         form.get("won"),
        "drawn":       form.get("drawn"),
        "lost":        form.get("lost"),
        "goals_for":   form.get("goals_for"),
        "goals_against": form.get("goals_against"),
        "last_5":      form.get("last_5"),
    }


def _slim_profile(profile: Optional[dict]) -> Optional[dict]:
    if not profile:
        return None
    return {
        "name":          profile.get("name"),
        "played":        profile.get("played"),
        "ppm":           profile.get("ppm"),
        "win_pct":       profile.get("win_pct"),
        "draw_pct":      profile.get("draw_pct"),
        "home_win_pct":  profile.get("home_win_pct"),
        "away_win_pct":  profile.get("away_win_pct"),
        "avg_gf":        profile.get("avg_gf"),
        "avg_ga":        profile.get("avg_ga"),
    }
