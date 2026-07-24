-- ═══════════════════════════════════════════════════════════════
--  Analizador de Loterías Españolas — Esquema inicial
-- ═══════════════════════════════════════════════════════════════

-- Configuración de loterías
CREATE TABLE IF NOT EXISTS lotteries (
    code             VARCHAR(20)  PRIMARY KEY,
    name             VARCHAR(100) NOT NULL,
    game_id          VARCHAR(20)  NOT NULL,   -- ID usado por la SELAE
    max_main         INTEGER      NOT NULL,
    main_count       INTEGER      NOT NULL,
    max_extra        INTEGER      DEFAULT NULL,
    extra_count      INTEGER      DEFAULT NULL,
    extra_name       VARCHAR(50)  DEFAULT NULL,
    has_complementario BOOLEAN    DEFAULT FALSE,
    has_reintegro    BOOLEAN      DEFAULT FALSE,
    has_clave        BOOLEAN      DEFAULT FALSE
);

INSERT INTO lotteries VALUES
  ('primitiva', 'La Primitiva',             'LAPR', 49, 6, NULL, NULL, NULL,        TRUE,  TRUE,  FALSE),
  ('euromillon', 'EuroMillón',              'EMIL', 50, 5, 12,   2,    'Estrellas', FALSE, FALSE, FALSE),
  ('gordo',      'El Gordo de la Primitiva','ELGR', 54, 5, NULL, NULL, NULL,        FALSE, FALSE, TRUE),
  ('bonoloto',   'Bonoloto',                'BONO', 49, 6, NULL, NULL, NULL,        TRUE,  TRUE,  FALSE),
  ('quiniela',  'La Quiniela',              'LAQU', 3,  15, NULL, NULL, NULL,        FALSE, FALSE, FALSE)
ON CONFLICT DO NOTHING;

-- Sorteos
CREATE TABLE IF NOT EXISTS draws (
    id               SERIAL      PRIMARY KEY,
    lottery_code     VARCHAR(20) NOT NULL REFERENCES lotteries(code),
    draw_date        DATE        NOT NULL,
    numbers          INTEGER[]   NOT NULL,
    extra_numbers    INTEGER[]   DEFAULT NULL,  -- estrellas EuroMillón
    complementario   INTEGER     DEFAULT NULL,
    reintegro        INTEGER     DEFAULT NULL,
    clave            INTEGER     DEFAULT NULL,  -- El Gordo
    source           VARCHAR(20) DEFAULT 'manual', -- 'selae' | 'csv' | 'manual'
    raw_data         JSONB       DEFAULT NULL,
    created_at       TIMESTAMP   DEFAULT NOW(),
    UNIQUE(lottery_code, draw_date)
);

CREATE INDEX IF NOT EXISTS idx_draws_lottery      ON draws(lottery_code);
CREATE INDEX IF NOT EXISTS idx_draws_date         ON draws(draw_date DESC);
CREATE INDEX IF NOT EXISTS idx_draws_lottery_date ON draws(lottery_code, draw_date DESC);

-- ── Historial de predicciones y resultados reales ─────────────────
-- strategy_id: 1-5 = estrategias individuales, -1 = consenso
CREATE TABLE IF NOT EXISTS prediction_results (
    id                  SERIAL       PRIMARY KEY,
    lottery_code        VARCHAR(20)  NOT NULL REFERENCES lotteries(code),
    target_date         DATE         NOT NULL,
    strategy_id         SMALLINT     NOT NULL DEFAULT -1,
    strategy_name       TEXT,
    predicted_numbers   INTEGER[]    NOT NULL,
    predicted_extras    INTEGER[],
    actual_numbers      INTEGER[],            -- null hasta registrar resultado
    actual_extras       INTEGER[],
    main_hits           SMALLINT,             -- aciertos en números principales
    extra_hits          SMALLINT,             -- aciertos en extras/estrellas
    recorded_at         TIMESTAMPTZ  DEFAULT NOW(),
    UNIQUE (lottery_code, target_date, strategy_id)
);

CREATE INDEX IF NOT EXISTS idx_pred_lottery_date ON prediction_results(lottery_code, target_date DESC);
CREATE INDEX IF NOT EXISTS idx_pred_strategy     ON prediction_results(lottery_code, strategy_id);

-- ── Balance histórico H2H entre equipos (La Quiniela) ────────────
-- team_1 y team_2 son los nombres normalizados (lower-trimmed).
-- "1" = partidos ganados por team_1 (jugando en casa o fuera),
-- x   = empates totales,
-- "2" = partidos ganados por team_2.
-- goals_1 / goals_2 = goles acumulados de cada equipo en esos cruces.
CREATE TABLE IF NOT EXISTS team_balance (
    id         SERIAL       PRIMARY KEY,
    team_1     TEXT         NOT NULL,
    team_2     TEXT         NOT NULL,
    "1"        INTEGER      NOT NULL DEFAULT 0,
    x          INTEGER      NOT NULL DEFAULT 0,
    "2"        INTEGER      NOT NULL DEFAULT 0,
    goals_1    INTEGER      NOT NULL DEFAULT 0,
    goals_2    INTEGER      NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ  DEFAULT NOW(),
    UNIQUE (team_1, team_2)
);

CREATE INDEX IF NOT EXISTS idx_team_balance_t1 ON team_balance(LOWER(team_1));
CREATE INDEX IF NOT EXISTS idx_team_balance_t2 ON team_balance(LOWER(team_2));

-- ── Caché de forma actual de equipos (scraping externo) ───────────
-- Permite almacenar la forma reciente de un equipo para no repetir
-- llamadas al exterior en cada consulta del agente.
CREATE TABLE IF NOT EXISTS team_web_form (
    id           SERIAL       PRIMARY KEY,
    team_name    TEXT         NOT NULL UNIQUE,
    competition  TEXT,
    position     SMALLINT,
    played       SMALLINT,
    won          SMALLINT,
    drawn        SMALLINT,
    lost         SMALLINT,
    goals_for    SMALLINT,
    goals_against SMALLINT,
    points       SMALLINT,
    last_5       TEXT,          -- p.ej. "WDWLW"
    fetched_at   TIMESTAMPTZ  DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_team_web_form_name ON team_web_form(LOWER(team_name));

-- ── Partidos de La Quiniela por jornada ───────────────────────────
-- Una fila por posicion P1-P15. P15 corresponde al Pleno al 15.
CREATE TABLE IF NOT EXISTS quiniela_matches (
    id             SERIAL       PRIMARY KEY,
    lottery_code   VARCHAR(20)  NOT NULL DEFAULT 'quiniela' REFERENCES lotteries(code),
    draw_date      DATE         NOT NULL,
    position       SMALLINT     NOT NULL CHECK (position BETWEEN 1 AND 15),
    home_team      TEXT         NOT NULL,
    away_team      TEXT         NOT NULL,
    home_goals     SMALLINT     DEFAULT NULL CHECK (home_goals IS NULL OR home_goals >= 0),
    away_goals     SMALLINT     DEFAULT NULL CHECK (away_goals IS NULL OR away_goals >= 0),
    created_at     TIMESTAMPTZ  DEFAULT NOW(),
    updated_at     TIMESTAMPTZ  DEFAULT NOW(),
    UNIQUE (lottery_code, draw_date, position)
);

CREATE INDEX IF NOT EXISTS idx_quiniela_matches_date ON quiniela_matches(draw_date DESC);
CREATE INDEX IF NOT EXISTS idx_quiniela_matches_home ON quiniela_matches(LOWER(home_team));
CREATE INDEX IF NOT EXISTS idx_quiniela_matches_away ON quiniela_matches(LOWER(away_team));

-- ── Control de cuota mensual de loteriasapi.com ───────────────────
-- Una fila por petición HTTP hecha a la API. Se consulta contando filas
-- del mes natural en curso, para no superar el límite del plan contratado
-- (ver LOTERIASAPI_MONTHLY_LIMIT en .env y api/loteriasapi_client.py).
CREATE TABLE IF NOT EXISTS loteriasapi_requests (
    id        SERIAL      PRIMARY KEY,
    called_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_loteriasapi_requests_called_at ON loteriasapi_requests(called_at);

-- Vista con metadatos de cada lotería
CREATE OR REPLACE VIEW lottery_stats AS
SELECT
    l.code,
    l.name,
    COUNT(d.id)          AS total_draws,
    MIN(d.draw_date)     AS first_draw,
    MAX(d.draw_date)     AS last_draw
FROM lotteries l
LEFT JOIN draws d ON d.lottery_code = l.code
GROUP BY l.code, l.name;
