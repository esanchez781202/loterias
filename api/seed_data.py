"""
Genera sorteos históricos plausibles para todas las loterías (2020 → hoy).
Útil cuando la API de la SELAE no está disponible o bloquea las peticiones.
Los números se generan con reglas reales de cada juego y semilla fija.

Uso:
    python seed_data.py                 # inserta datos si la BD está vacía
    python seed_data.py --force         # borra e inserta de nuevo
"""
import psycopg2
import random
import sys
from datetime import date, timedelta
import os

DATABASE_URL = os.getenv("DATABASE_URL",
                         "postgresql://loterias:loterias123@db:5432/loterias")

# ── Generadores por lotería ────────────────────────────────────────────────────

def pick(rng, count: int, pool: range) -> list:
    sample = rng.sample(list(pool), count)
    return sorted(sample)


def gen_primitiva(rng, start: date, end: date) -> list:
    """La Primitiva: 6/49 + comp + reintegro. Jueves (3) y sábado (5)."""
    draws = []
    d = start
    while d <= end:
        if d.weekday() in (3, 5):
            nums = pick(rng, 6, range(1, 50))
            comp = rng.choice([n for n in range(1, 50) if n not in nums])
            draws.append(dict(date=d, numbers=nums, complementario=comp,
                              reintegro=rng.randint(0, 9)))
        d += timedelta(days=1)
    return draws


def gen_euromillon(rng, start: date, end: date) -> list:
    """EuroMillón: 5/50 + 2 estrellas/12. Martes (1) y viernes (4)."""
    draws = []
    d = start
    while d <= end:
        if d.weekday() in (1, 4):
            draws.append(dict(date=d,
                              numbers=pick(rng, 5, range(1, 51)),
                              extra_numbers=pick(rng, 2, range(1, 13))))
        d += timedelta(days=1)
    return draws


def gen_gordo(rng, start: date, end: date) -> list:
    """El Gordo: 5/54 + clave 0-9. Domingo (6)."""
    draws = []
    d = start
    while d <= end:
        if d.weekday() == 6:
            draws.append(dict(date=d,
                              numbers=pick(rng, 5, range(1, 55)),
                              clave=rng.randint(0, 9)))
        d += timedelta(days=1)
    return draws


def gen_bonoloto(rng, start: date, end: date) -> list:
    """Bonoloto: 6/49 + comp + reintegro. Lun-Sáb excepto jueves (3)."""
    draws = []
    d = start
    while d <= end:
        if d.weekday() in (0, 1, 2, 4, 5):
            nums = pick(rng, 6, range(1, 50))
            comp = rng.choice([n for n in range(1, 50) if n not in nums])
            draws.append(dict(date=d, numbers=nums, complementario=comp,
                              reintegro=rng.randint(0, 9)))
        d += timedelta(days=1)
    return draws


# ── Persistencia ──────────────────────────────────────────────────────────────

def gen_quiniela(rng, start: date, end: date) -> list:
    """La Quiniela: 14 signos + Pleno al 15 (goles 0,1,2,M=3)."""
    draws = []
    d = start
    while d <= end:
        if d.weekday() == 6:
            nums = []
            for _ in range(14):
                roll = rng.random()
                if roll < 0.45:
                    nums.append(1)
                elif roll < 0.72:
                    nums.append(2)
                else:
                    nums.append(3)
            goal_weights = [0, 1, 1, 2, 2, 3]
            nums.extend([rng.choice(goal_weights), rng.choice(goal_weights)])
            draws.append(dict(date=d, numbers=nums))
        d += timedelta(days=1)
    return draws


def insert_draws(cur, lottery_code: str, draws: list) -> int:
    added = 0
    for d in draws:
        cur.execute(
            """
            INSERT INTO draws
                (lottery_code, draw_date, numbers, extra_numbers,
                 complementario, reintegro, clave, source)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'synthetic')
            ON CONFLICT (lottery_code, draw_date) DO NOTHING
            RETURNING id
            """,
            (lottery_code, d["date"], d["numbers"],
             d.get("extra_numbers"), d.get("complementario"),
             d.get("reintegro"), d.get("clave")),
        )
        if cur.fetchone():
            added += 1
    return added


# ── Punto de entrada ──────────────────────────────────────────────────────────

def seed(force: bool = False) -> dict:
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    results = {}

    start = date(2020, 1, 1)
    end   = date.today()

    configs = [
        ("primitiva",  random.Random(1001), gen_primitiva),
        ("euromillon", random.Random(2002), gen_euromillon),
        ("gordo",      random.Random(3003), gen_gordo),
        ("bonoloto",   random.Random(4004), gen_bonoloto),
        ("quiniela",   random.Random(5005), gen_quiniela),
    ]

    for code, rng, generator in configs:
        if not force:
            cur.execute("SELECT COUNT(*) FROM draws WHERE lottery_code=%s", (code,))
            existing = cur.fetchone()[0]
            if existing > 0:
                results[code] = {"skipped": True, "existing": existing}
                print(f"  {code}: ya tiene {existing} sorteos, saltando.")
                continue

        if force:
            cur.execute("DELETE FROM draws WHERE lottery_code=%s AND source='synthetic'", (code,))

        draws = generator(rng, start, end)
        added = insert_draws(cur, code, draws)
        results[code] = {"added": added, "generated": len(draws)}
        print(f"  {code}: {added} sorteos insertados (de {len(draws)} generados)")

    conn.commit()
    cur.close()
    conn.close()
    return results


if __name__ == "__main__":
    force = "--force" in sys.argv
    print(f"Generando datos históricos sintéticos (force={force})…")
    result = seed(force=force)
    print("Listo:", result)
