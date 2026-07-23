"""
Funciones de análisis estadístico de sorteos de lotería.
"""
from collections import Counter, defaultdict
from itertools import combinations
from datetime import date
from typing import Optional


# ── Utilidades ────────────────────────────────────────────────────────────────

def _main_freq(draws: list, max_main: int) -> list:
    freq = [0] * (max_main + 1)
    for d in draws:
        for n in d["numbers"]:
            if 1 <= n <= max_main:
                freq[n] += 1
    return freq


def _extra_freq(draws: list, max_extra: int) -> list:
    freq = [0] * (max_extra + 1)
    for d in draws:
        for n in (d.get("extra_numbers") or []):
            if 1 <= n <= max_extra:
                freq[n] += 1
    return freq


def _comp_freq(draws: list, max_main: int) -> list:
    freq = [0] * (max_main + 1)
    for d in draws:
        c = d.get("complementario")
        if c and 1 <= c <= max_main:
            freq[c] += 1
    return freq


# ── Análisis principales ──────────────────────────────────────────────────────

def frequency(draws: list, lot: dict) -> dict:
    max_main = lot["max_main"]
    mf = _main_freq(draws, max_main)
    cf = _comp_freq(draws, max_main) if lot.get("has_complementario") else None
    ef = _extra_freq(draws, lot["max_extra"]) if lot.get("max_extra") else None
    return {
        "main": mf,
        "complementario": cf,
        "extra": ef,
        "total": len(draws),
    }


def pairs(draws: list, top_n: int = 25) -> list:
    cnt = Counter()
    for d in draws:
        for p in combinations(sorted(d["numbers"]), 2):
            cnt[p] += 1
    total = len(draws)
    return [
        {"numbers": list(p), "count": c, "pct": round(c / total * 100, 2)}
        for p, c in cnt.most_common(top_n)
    ]


def trios(draws: list, top_n: int = 15) -> list:
    cnt = Counter()
    for d in draws:
        for t in combinations(sorted(d["numbers"]), 3):
            cnt[t] += 1
    total = len(draws)
    return [
        {"numbers": list(t), "count": c, "pct": round(c / total * 100, 2)}
        for t, c in cnt.most_common(top_n)
    ]


def gaps(draws: list, lot: dict) -> dict:
    """Cuántos sorteos han pasado desde que cada número salió por última vez."""
    max_main = lot["max_main"]
    sorted_draws = sorted(draws, key=lambda d: str(d["draw_date"]))
    last_seen: dict = {}
    for i, d in enumerate(sorted_draws):
        for n in d["numbers"]:
            last_seen[n] = i

    total = len(sorted_draws)
    result = {}
    for n in range(1, max_main + 1):
        result[n] = total - 1 - last_seen.get(n, -1)
    return result


def stats(draws: list, lot: dict) -> dict:
    max_main = lot["max_main"]
    mf = _main_freq(draws, max_main)
    sorted_nums = sorted(range(1, max_main + 1), key=lambda n: mf[n], reverse=True)
    total = len(draws)
    g = gaps(draws, lot)

    return {
        "total_draws": total,
        "hot": [{"n": n, "count": mf[n], "pct": round(mf[n] / total * 100, 2)} for n in sorted_nums[:10]],
        "cold": [{"n": n, "count": mf[n], "pct": round(mf[n] / total * 100, 2)} for n in sorted_nums[-10:]],
        "overdue": sorted(
            [{"n": n, "gap": v} for n, v in g.items()],
            key=lambda x: -x["gap"]
        )[:10],
    }


# ── Recomendaciones ───────────────────────────────────────────────────────────

def compute_strategy_weights(perf_rows: list) -> dict:
    """
    Calcula factores de ajuste por estrategia (id 1-5) basados en
    el rendimiento histórico almacenado en prediction_results.

    perf_rows: lista de tuplas (strategy_id, avg_main_hits, n_predictions)

    Retorna dict {strategy_id: weight_factor} donde el promedio de pesos = 1.0.
    Los IDs con pocas predicciones (<3) se ignoran.
    """
    valid = [(sid, avg_hits) for sid, avg_hits, n in perf_rows
             if n >= 3 and sid >= 1]
    if len(valid) < 2:
        return {}
    overall_avg = sum(avg for _, avg in valid) / len(valid)
    if overall_avg == 0:
        return {}
    return {sid: round(float(avg) / overall_avg, 4) for sid, avg in valid}


def sum_stats(draws: list, lot: dict) -> dict:
    """
    Estadísticas de la suma de los números principales por sorteo.
    Útil para la estrategia de Suma Equilibrada.
    """
    mc = lot["main_count"]
    sums = sorted(
        sum(d["numbers"])
        for d in draws
        if d.get("numbers") and len(d["numbers"]) >= mc
    )
    if not sums:
        return {}

    n    = len(sums)
    mean = sum(sums) / n
    var  = sum((s - mean) ** 2 for s in sums) / n
    std  = var ** 0.5

    def pct(p: float) -> float:
        idx = p / 100 * (n - 1)
        lo, hi = int(idx), min(int(idx) + 1, n - 1)
        return sums[lo] + (idx - lo) * (sums[hi] - sums[lo])

    # Distribución en ~15 cubos
    span = max(sums[-1] - sums[0], 1)
    bucket = max(1, span // 15)
    dist: dict[int, int] = {}
    for s in sums:
        b = ((s - sums[0]) // bucket) * bucket + sums[0]
        dist[b] = dist.get(b, 0) + 1

    return {
        "mean":         round(mean, 1),
        "std":          round(std,  1),
        "median":       round(pct(50), 1),
        "p25":          round(pct(25), 1),
        "p75":          round(pct(75), 1),
        "min":          sums[0],
        "max":          sums[-1],
        "total":        n,
        "distribution": {str(k): v for k, v in sorted(dist.items())},
    }


def recommend_bets(draws: list, lot: dict, strategy_weights: dict | None = None) -> list:
    """
    Genera 5 apuestas recomendadas usando estrategias estadísticas distintas.
    Cada apuesta incluye números, estrellas/extras si aplica, justificación y
    métricas de rendimiento histórico simulado.
    """
    if not draws:
        return []

    total      = len(draws)
    max_main   = lot["max_main"]
    main_count = lot["main_count"]
    max_extra  = lot.get("max_extra") or 0
    extra_count= lot.get("extra_count") or 0

    # ── Frecuencias globales ──
    mf = _main_freq(draws, max_main)
    ef = _extra_freq(draws, max_extra) if max_extra else []

    # ── Frecuencias recientes (últimos 20 sorteos) ──
    recent  = draws[:20]
    rf      = _main_freq(recent, max_main)
    ref     = _extra_freq(recent, max_extra) if max_extra else []

    # ── Gap (sorteos desde última aparición) ──
    g = gaps(draws, lot)

    # ── Puntaje de pares: suma de co-apariciones de cada número ──
    pair_cnt = Counter()
    for d in draws:
        for p in combinations(sorted(d.get("numbers") or []), 2):
            pair_cnt[p] += 1
    ps = defaultdict(float)   # pair_score por número
    for (a, b), cnt in pair_cnt.items():
        ps[a] += cnt
        ps[b] += cnt

    # ── Tendencia: freq últimos 20 vs anteriores 20 ──
    prev20 = draws[20:40]
    pf     = _main_freq(prev20, max_main) if prev20 else [0] * (max_main + 1)

    # ── Normalización 0-1 ──
    def n01(arr, idx):
        mx = max((arr[i] for i in range(1, max_main + 1)), default=1) or 1
        return (arr[idx] if idx < len(arr) else 0) / mx

    def n01g(n):
        mx = max(g.values(), default=1) or 1
        return g.get(n, 0) / mx

    def n01ps(n):
        mx = max(ps.values(), default=1) or 1
        return ps[n] / mx

    def n01trend(n):
        "Positivo si sube en frecuencia reciente, negativo si baja."
        val = n01(rf, n) - n01(pf, n)
        return (val + 1) / 2   # normalizar 0-1

    # ── Función para elegir top-K por score ──
    def top_k(score_fn, k=main_count):
        ranked = sorted(range(1, max_main + 1), key=lambda n: -score_fn(n))
        return sorted(ranked[:k])

    # ── Extras (estrellas EuroMillón) ──
    def top_extras(score_fn, k=extra_count):
        if not extra_count or not max_extra:
            return []
        ranked = sorted(range(1, max_extra + 1), key=lambda n: -score_fn(n))
        return sorted(ranked[:k])

    def ef_n01(n):
        mx = max((ef[i] for i in range(1, max_extra + 1)), default=1) if ef else 1
        return (ef[n] if n < len(ef) else 0) / (mx or 1)

    def ref_n01(n):
        mx = max((ref[i] for i in range(1, max_extra + 1)), default=1) if ref else 1
        return (ref[n] if n < len(ref) else 0) / (mx or 1)

    # ── Simulación histórica ──
    def simulate(nums, extras=None):
        bet = set(nums)
        extra_bet = set(extras or [])
        dist = defaultdict(int)
        for d in draws:
            k = len(bet & set(d.get("numbers") or []))
            dist[k] += 1
        pct3 = sum(v for k, v in dist.items() if k >= 3) / total * 100
        exp  = sum(k * v for k, v in dist.items()) / total
        return {"distribution": dict(dist),
                "pct_3plus": round(pct3, 1),
                "expected_matches": round(exp, 2)}

    def num_detail(nums):
        return [{"number": n,
                 "frequency": mf[n] if n < len(mf) else 0,
                 "pct": round((mf[n] if n < len(mf) else 0) / total * 100, 1),
                 "gap": g.get(n, 0),
                 "recent_freq": rf[n] if n < len(rf) else 0,
                 "is_hot":   n01(rf, n) >= 0.65,
                 "is_rising": n01trend(n) >= 0.6}
                for n in nums]

    def extra_detail(extras):
        if not extras:
            return []
        return [{"number": n,
                 "frequency": ef[n] if n < len(ef) else 0,
                 "pct": round((ef[n] if n < len(ef) else 0) / total * 100, 1)}
                for n in extras]

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 1 — Los Más Frecuentes
    # ════════════════════════════════════════════════════════════════════
    s1_nums   = top_k(lambda n: n01(mf, n))
    s1_extras = top_extras(lambda n: ef_n01(n))
    s1_sim    = simulate(s1_nums, s1_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 2 — Racha Caliente (tendencia reciente alcista)
    # ════════════════════════════════════════════════════════════════════
    def s2_score(n): return 0.25 * n01(mf, n) + 0.55 * n01(rf, n) + 0.20 * n01trend(n)
    s2_nums   = top_k(s2_score)
    s2_extras = top_extras(lambda n: 0.4 * ef_n01(n) + 0.6 * ref_n01(n))
    s2_sim    = simulate(s2_nums, s2_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 3 — Números Pendientes (largo gap + buena historia)
    # ════════════════════════════════════════════════════════════════════
    def s3_score(n): return 0.70 * n01g(n) + 0.30 * n01(mf, n)
    s3_nums   = top_k(s3_score)
    # Estrellas pendientes también
    def s3_extra_gap(n):
        last_seen = total  # no aparece nunca
        for i, d in enumerate(draws):
            if n in (d.get("extra_numbers") or []):
                last_seen = i; break
        return last_seen / total
    s3_extras = top_extras(lambda n: 0.6 * s3_extra_gap(n) + 0.4 * ef_n01(n))
    s3_sim    = simulate(s3_nums, s3_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 4 — Mejores Compañeros (pares con mayor co-aparición)
    # ════════════════════════════════════════════════════════════════════
    def s4_score(n): return 0.20 * n01(mf, n) + 0.80 * n01ps(n)
    s4_nums   = top_k(s4_score)
    s4_extras = top_extras(lambda n: ef_n01(n))   # extras: más frecuentes
    s4_sim    = simulate(s4_nums, s4_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 5 — Equilibrada (combinación ponderada multi-factor)
    # ════════════════════════════════════════════════════════════════════
    def s5_score(n):
        return (0.30 * n01(mf,  n) +
                0.25 * n01(rf,  n) +
                0.20 * n01g(n)     +
                0.15 * n01ps(n)    +
                0.10 * n01trend(n))
    s5_nums   = top_k(s5_score)
    s5_extras = top_extras(lambda n: 0.5 * ef_n01(n) + 0.3 * ref_n01(n) + 0.2 * s3_extra_gap(n))
    s5_sim    = simulate(s5_nums, s5_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 6 — Suma Equilibrada
    # Selecciona números cuya suma total se acerque a la media histórica
    # de la suma de cada sorteo (el centro de la distribución estadística).
    # ════════════════════════════════════════════════════════════════════
    sums_hist = [
        sum(d["numbers"])
        for d in draws
        if d.get("numbers") and len(d["numbers"]) >= main_count
    ]
    mean_sum = sum(sums_hist) / len(sums_hist) if sums_hist else (max_main + 1) * main_count / 2
    std_sum  = (sum((s - mean_sum) ** 2 for s in sums_hist) / max(1, len(sums_hist))) ** 0.5

    # Valor ideal por número: si la suma fuera exactamente mean_sum, cada número
    # sería mean_sum / main_count.
    target_per_num = mean_sum / main_count

    def s6_score(n: int) -> float:
        freq_c    = n01(mf, n)                                        # frecuencia histórica
        prox_c    = 1 - abs(n - target_per_num) / max_main            # proximidad al ideal
        balance_c = 1 - abs(n - (max_main + 1) / 2) / (max_main / 2) # equilibrio bajo/alto
        return 0.30 * freq_c + 0.50 * prox_c + 0.20 * balance_c

    s6_nums = top_k(s6_score)

    # Ajuste fino: si la suma está a más de 0.75σ del objetivo,
    # intenta un único swap para acercarla.
    s6_sum = sum(s6_nums)
    if abs(s6_sum - mean_sum) > std_sum * 0.75:
        best_gain   = 0.0
        best_swap   = None
        for i, old_n in enumerate(s6_nums):
            for new_n in range(1, max_main + 1):
                if new_n in s6_nums:
                    continue
                new_sum  = s6_sum - old_n + new_n
                gain     = abs(s6_sum - mean_sum) - abs(new_sum - mean_sum)
                # Solo swapear si el nuevo número tiene al menos 20% de la frecuencia del original
                if gain > best_gain and mf[new_n] >= mf[old_n] * 0.20:
                    best_gain = gain
                    best_swap = (i, new_n)
        if best_swap:
            i, new_n     = best_swap
            s6_nums[i]   = new_n
            s6_nums      = sorted(s6_nums)
            s6_sum       = sum(s6_nums)

    s6_extras = top_extras(lambda n: ef_n01(n))
    s6_sim    = simulate(s6_nums, s6_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 7 — Paridad Histórica (Pares / Impares)
    # ════════════════════════════════════════════════════════════════════
    even_hist7 = [
        sum(1 for n in d["numbers"] if n % 2 == 0)
        for d in draws if d.get("numbers") and len(d["numbers"]) >= main_count
    ]
    target_even7 = round(sum(even_hist7) / len(even_hist7)) if even_hist7 else main_count // 2
    target_odd7  = main_count - target_even7

    s7_nums = list(top_k(lambda n: n01(mf, n)))
    for _ in range(main_count):
        cur_even7 = sum(1 for n in s7_nums if n % 2 == 0)
        if cur_even7 == target_even7:
            break
        need_even = cur_even7 < target_even7
        to_remove = sorted([n for n in s7_nums if (n % 2 == 0) != need_even], key=lambda n: mf[n])
        to_add    = sorted([n for n in range(1, max_main + 1)
                            if (n % 2 == 0) == need_even and n not in s7_nums], key=lambda n: -mf[n])
        if not to_remove or not to_add:
            break
        s7_nums.remove(to_remove[0])
        s7_nums.append(to_add[0])
    s7_nums   = sorted(s7_nums)
    s7_extras = top_extras(lambda n: ef_n01(n))
    s7_sim    = simulate(s7_nums, s7_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 8 — Rango Bajo/Alto
    # ════════════════════════════════════════════════════════════════════
    mid8      = max_main // 2
    low_hist8 = [
        sum(1 for n in d["numbers"] if n <= mid8)
        for d in draws if d.get("numbers") and len(d["numbers"]) >= main_count
    ]
    target_low8  = round(sum(low_hist8) / len(low_hist8)) if low_hist8 else main_count // 2
    target_high8 = main_count - target_low8

    s8_nums = list(top_k(lambda n: n01(mf, n)))
    for _ in range(main_count):
        cur_low8 = sum(1 for n in s8_nums if n <= mid8)
        if cur_low8 == target_low8:
            break
        need_low = cur_low8 < target_low8
        to_remove = sorted([n for n in s8_nums if (n <= mid8) != need_low], key=lambda n: mf[n])
        to_add    = sorted([n for n in range(1, max_main + 1)
                            if (n <= mid8) == need_low and n not in s8_nums], key=lambda n: -mf[n])
        if not to_remove or not to_add:
            break
        s8_nums.remove(to_remove[0])
        s8_nums.append(to_add[0])
    s8_nums   = sorted(s8_nums)
    s8_extras = top_extras(lambda n: ef_n01(n))
    s8_sim    = simulate(s8_nums, s8_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 9 — Dispersión por Decenas
    # ════════════════════════════════════════════════════════════════════
    def decade9(n): return (n - 1) // 10

    cov_hist9 = [
        len(set(decade9(n) for n in d["numbers"]))
        for d in draws if d.get("numbers") and len(d["numbers"]) >= main_count
    ]
    num_decades = (max_main + 9) // 10
    target_cov9 = round(sum(cov_hist9) / len(cov_hist9)) if cov_hist9 else min(main_count, num_decades)

    s9_nums = list(top_k(lambda n: n01(mf, n)))
    for _ in range(main_count):
        cur_cov = len(set(decade9(n) for n in s9_nums))
        if cur_cov >= target_cov9:
            break
        dec_count = defaultdict(list)
        for n in s9_nums:
            dec_count[decade9(n)].append(n)
        most_dec, most_members = max(dec_count.items(), key=lambda x: len(x[1]))
        if len(most_members) <= 1:
            break
        missing_decs = set(range(num_decades)) - set(dec_count.keys())
        if not missing_decs:
            break
        best_new = max(
            [n for n in range(1, max_main + 1) if decade9(n) in missing_decs and n not in s9_nums],
            key=lambda n: mf[n], default=None
        )
        if best_new is None:
            break
        worst_old = min(most_members, key=lambda n: mf[n])
        s9_nums.remove(worst_old)
        s9_nums.append(best_new)
    s9_nums   = sorted(s9_nums)
    s9_extras = top_extras(lambda n: ef_n01(n))
    s9_sim    = simulate(s9_nums, s9_extras)

    # ════════════════════════════════════════════════════════════════════
    # Estrategia 10 — Agrupación Temporal (bandas de recencia)
    # Bandas: 0-4 (reciente), 5-14 (medio), 15-29 (alejado), 30+ (dormido)
    # ════════════════════════════════════════════════════════════════════
    def band10(gap: int) -> int:
        if gap <= 4:  return 0
        if gap <= 14: return 1
        if gap <= 29: return 2
        return 3

    BAND10_LABELS = ["0-4 (reciente)", "5-14 (medio)", "15-29 (alejado)", "30+ (dormido)"]
    cur_gaps10 = g  # gaps ya calculados

    band_hist10: dict = defaultdict(int)
    band_total10 = 0
    for d in draws[:200]:
        for n in (d.get("numbers") or []):
            band_hist10[band10(cur_gaps10.get(n, total))] += 1
            band_total10 += 1

    if band_total10 > 0:
        raw10 = {b: main_count * band_hist10[b] / band_total10 for b in range(4)}
        target_band10: dict = {}
        remaining10 = main_count
        for b in sorted(raw10, key=lambda b: -raw10[b]):
            count = min(round(raw10[b]), remaining10)
            target_band10[b] = count
            remaining10 -= count
        if remaining10 > 0:
            best_b = max(raw10, key=lambda b: raw10[b])
            target_band10[best_b] = target_band10.get(best_b, 0) + remaining10
    else:
        target_band10 = {0: 1, 1: max(1, main_count // 3),
                         2: max(1, main_count // 3),
                         3: main_count - 1 - 2 * max(1, main_count // 3)}

    s10_nums = []
    for b in range(4):
        needed = target_band10.get(b, 0)
        if needed <= 0:
            continue
        avail = sorted(
            [n for n in range(1, max_main + 1)
             if band10(cur_gaps10.get(n, total)) == b and n not in s10_nums],
            key=lambda n: -mf[n]
        )
        s10_nums.extend(avail[:needed])
    if len(s10_nums) < main_count:
        fill = sorted([n for n in range(1, max_main + 1) if n not in s10_nums], key=lambda n: -mf[n])
        s10_nums.extend(fill[:main_count - len(s10_nums)])
    s10_nums   = sorted(s10_nums[:main_count])
    s10_extras = top_extras(lambda n: ef_n01(n))
    s10_sim    = simulate(s10_nums, s10_extras)

    # ════════════════════════════════════════════════════════════════════
    # Ensamblado final
    # ════════════════════════════════════════════════════════════════════
    bets = [
        {
            "id": 1, "icon": "🔥",
            "strategy": "Los Más Frecuentes",
            "description": "Números que más veces han salido a lo largo de toda la historia registrada.",
            "rationale": [
                f"Top {main_count} números por frecuencia histórica global",
                "Estrategia clásica basada en la ley de los grandes números",
                "Números con mayor probabilidad empírica observada",
            ],
        },
        {
            "id": 2, "icon": "⚡",
            "strategy": "Racha Caliente",
            "description": "Números con mayor actividad en los últimos 20 sorteos y tendencia alcista.",
            "rationale": [
                "55% peso en frecuencia de los últimos 20 sorteos",
                "20% peso en tendencia reciente vs periodo anterior",
                "25% peso en frecuencia histórica global",
            ],
        },
        {
            "id": 3, "icon": "⏳",
            "strategy": "Números Pendientes",
            "description": "Números que llevan más sorteos sin salir y que estadísticamente tienen mayor probabilidad de aparecer.",
            "rationale": [
                f"70% peso en el gap (sorteos sin aparecer)",
                "30% peso en frecuencia histórica (para evitar números raros)",
                "Basado en el principio de regresión a la media",
            ],
        },
        {
            "id": 4, "icon": "🔗",
            "strategy": "Mejores Compañeros",
            "description": "Números que históricamente han aparecido juntos con mayor frecuencia, formando combinaciones sólidas.",
            "rationale": [
                "80% peso en puntuación de co-aparición en pares",
                "20% peso en frecuencia histórica general",
                "Maximiza la cohesión histórica entre los números elegidos",
            ],
        },
        {
            "id": 5, "icon": "⚖️",
            "strategy": "Estrategia Equilibrada",
            "description": "Combinación multi-factor que balancea frecuencia global, tendencia reciente, números pendientes y cohesión de pares.",
            "rationale": [
                "30% frecuencia histórica · 25% tendencia reciente",
                "20% números pendientes · 15% cohesión de pares",
                "10% tendencia alcista — máxima diversificación estadística",
            ],
        },
        {
            "id": 6, "icon": "📐",
            "strategy": "Suma Equilibrada",
            "description": (
                f"Combinación cuya suma total ({s6_sum}) se acerca a la media histórica "
                f"de las sumas de sorteos ({mean_sum:.1f} ± {std_sum:.1f}). "
                "El 95% de los sorteos cae dentro de ±2σ de esta media."
            ),
            "rationale": [
                f"Suma objetivo (media histórica): {mean_sum:.1f}",
                f"Suma conseguida: {s6_sum}  (desviación: {abs(s6_sum - mean_sum):.1f})",
                f"Rango típico ±1σ: {mean_sum - std_sum:.1f} – {mean_sum + std_sum:.1f}",
                "50% peso en proximidad al valor ideal por número",
                "30% frecuencia histórica · 20% equilibrio bajo/alto",
            ],
            # Campos extra para la visualización
            "sum_target":   round(mean_sum, 1),
            "sum_achieved": s6_sum,
            "sum_std":      round(std_sum, 1),
            "sum_p25":      round(sorted(sums_hist)[len(sums_hist) // 4], 1) if sums_hist else None,
            "sum_p75":      round(sorted(sums_hist)[len(sums_hist) * 3 // 4], 1) if sums_hist else None,
        },
        {
            "id": 7, "icon": "⚖️",
            "strategy": "Paridad Histórica",
            "description": (
                f"Combinación con {sum(1 for n in s7_nums if n % 2 == 0)} pares y "
                f"{sum(1 for n in s7_nums if n % 2 != 0)} impares, igual a la media "
                f"histórica ({target_even7} pares / {target_odd7} impares por sorteo)."
            ),
            "rationale": [
                f"Media histórica: {target_even7} números pares / {target_odd7} impares",
                f"Esta combinación: {sum(1 for n in s7_nums if n % 2 == 0)} pares / {sum(1 for n in s7_nums if n % 2 != 0)} impares",
                "Ajuste por selección de frecuencia + corrección de paridad",
                "La distribución par/impar raramente es extrema (todo pares o todo impares)",
            ],
            "even_count":    sum(1 for n in s7_nums if n % 2 == 0),
            "odd_count":     sum(1 for n in s7_nums if n % 2 != 0),
            "target_even":   target_even7,
            "target_odd":    target_odd7,
        },
        {
            "id": 8, "icon": "📏",
            "strategy": "Rango Bajo/Alto",
            "description": (
                f"Combinación con {sum(1 for n in s8_nums if n <= mid8)} bajos (1-{mid8}) y "
                f"{sum(1 for n in s8_nums if n > mid8)} altos ({mid8+1}-{max_main}), "
                f"ajustada a la media histórica ({target_low8} bajos / {target_high8} altos)."
            ),
            "rationale": [
                f"Punto de corte: {mid8} (mitad del rango 1-{max_main})",
                f"Media histórica: {target_low8} bajos / {target_high8} altos por sorteo",
                f"Esta combinación: {sum(1 for n in s8_nums if n <= mid8)} bajos / {sum(1 for n in s8_nums if n > mid8)} altos",
                "Selección por frecuencia + corrección de rango",
            ],
            "low_count":     sum(1 for n in s8_nums if n <= mid8),
            "high_count":    sum(1 for n in s8_nums if n > mid8),
            "target_low":    target_low8,
            "target_high":   target_high8,
            "mid_point":     mid8,
        },
        {
            "id": 9, "icon": "🗂️",
            "strategy": "Dispersión por Decenas",
            "description": (
                f"Combinación que cubre {len(set(decade9(n) for n in s9_nums))} decenas distintas, "
                f"igualando la cobertura media histórica ({target_cov9} decenas por sorteo). "
                "Evita la concentración de números en el mismo grupo de 10."
            ),
            "rationale": [
                f"Cobertura media histórica: {target_cov9} decenas distintas por sorteo",
                f"Esta combinación cubre: {len(set(decade9(n) for n in s9_nums))} decenas",
                f"Decenas presentes: {sorted(set(decade9(n)*10+1 for n in s9_nums))}",
                "Maximiza la dispersión espacial sin sacrificar frecuencia",
            ],
            "decades_covered": len(set(decade9(n) for n in s9_nums)),
            "target_coverage": target_cov9,
            "decade_map":      {str(n): decade9(n) for n in s9_nums},
        },
        {
            "id": 10, "icon": "📅",
            "strategy": "Agrupación Temporal",
            "description": (
                "Combinación cuya distribución de recencia (cuántos sorteos hace que apareció "
                "cada número) replica el patrón más frecuente en la historia: mezcla de "
                "números recientes, medios y dormidos."
            ),
            "rationale": [
                f"Bandas: 0-4 ({target_band10.get(0,0)} nums), 5-14 ({target_band10.get(1,0)} nums), "
                f"15-29 ({target_band10.get(2,0)} nums), 30+ ({target_band10.get(3,0)} nums)",
                "Selección del número con mayor frecuencia en cada banda objetivo",
                "Evita combinar sólo números recientes o sólo dormidos",
                "Basado en los últimos 200 sorteos como referencia temporal",
            ],
            "band_dist": {
                str(b): sum(1 for n in s10_nums if band10(cur_gaps10.get(n, total)) == b)
                for b in range(4)
            },
            "target_band_dist": {str(b): target_band10.get(b, 0) for b in range(4)},
            "band_labels":      {str(i): lbl for i, lbl in enumerate(BAND10_LABELS)},
        },
    ]

    all_nums   = [s1_nums,   s2_nums,   s3_nums,   s4_nums,   s5_nums,   s6_nums,   s7_nums,   s8_nums,   s9_nums,   s10_nums]
    all_extras = [s1_extras, s2_extras, s3_extras, s4_extras, s5_extras, s6_extras, s7_extras, s8_extras, s9_extras, s10_extras]
    all_sims   = [s1_sim,    s2_sim,    s3_sim,    s4_sim,    s5_sim,    s6_sim,    s7_sim,    s8_sim,    s9_sim,    s10_sim]

    for i, bet in enumerate(bets):
        nums   = all_nums[i]
        extras = all_extras[i]
        sim    = all_sims[i]
        bet.update({
            "numbers":         nums,
            "extra_numbers":   extras,
            "number_stats":    num_detail(nums),
            "extra_stats":     extra_detail(extras),
            "distribution":    sim["distribution"],
            "pct_3plus":       sim["pct_3plus"],
            "expected_matches":sim["expected_matches"],
            "total_simulated": total,
        })

    # ── Aplicar pesos dinámicos si existen ───────────────────────────
    if strategy_weights:
        for bet in bets:
            w = strategy_weights.get(bet["id"])
            if w and w != 1.0:
                bet["pct_3plus"]        = round(bet["pct_3plus"]        * w, 1)
                bet["expected_matches"] = round(bet["expected_matches"]  * w, 2)
                bet["weight_factor"]    = w
                bet["rationale"].append(
                    f"Peso ajustado ×{w:.2f} por rendimiento histórico real"
                )

    # Ordenar por rendimiento esperado (ya ajustado si hay pesos)
    bets.sort(key=lambda b: -(b["pct_3plus"] + b["expected_matches"] * 5))
    for rank, b in enumerate(bets):
        b["rank"] = rank + 1

    return bets


# ── Análisis de apuesta ───────────────────────────────────────────────────────

def analyze_bet(draws: list, lot: dict, bet_numbers: list,
                bet_extras: list = None) -> dict:
    """
    Analiza una apuesta del usuario contra el historial completo.
    Devuelve:
      - distribution: cuántos sorteos tuvieron 0,1,2,3... aciertos
      - best_match: el sorteo con más aciertos
      - number_stats: calor/frío de cada número apostado
      - suggested_bet: apuesta optimizada sustituyendo los más fríos
      - last_draw_match: aciertos en el último sorteo
      - recent_matches: sorteos con ≥2 aciertos (hasta 30)
    """
    if not draws or not bet_numbers:
        return {}

    bet_set   = set(bet_numbers)
    extra_set = set(bet_extras or [])
    total     = len(draws)
    max_main  = lot["max_main"]

    # Frecuencias globales para toda la lotería
    mf = _main_freq(draws, max_main)
    ef = _extra_freq(draws, lot.get("max_extra") or 0) if lot.get("max_extra") else []

    # Ranking de todos los números por frecuencia (1 = más frecuente)
    all_sorted = sorted(range(1, max_main + 1), key=lambda n: -mf[n])
    rank_map   = {n: i + 1 for i, n in enumerate(all_sorted)}

    # ── Estadísticas de cada número apostado ──
    number_stats = []
    for n in sorted(bet_numbers):
        f    = mf[n] if n <= max_main else 0
        rank = rank_map.get(n, max_main)
        quartile = rank / max_main           # 0=muy caliente, 1=muy frío
        number_stats.append({
            "number":    n,
            "frequency": f,
            "pct":       round(f / total * 100, 1),
            "rank":      rank,
            "is_hot":    quartile <= 0.25,
            "is_warm":   0.25 < quartile <= 0.5,
            "is_cold":   0.5  < quartile <= 0.75,
            "is_vcold":  quartile > 0.75,
        })

    # ── Estadísticas de extras (estrellas) ──
    extra_stats = []
    if bet_extras and ef:
        max_extra = lot.get("max_extra") or 12
        ex_sorted = sorted(range(1, max_extra + 1), key=lambda n: -(ef[n] if n < len(ef) else 0))
        ex_rank   = {n: i + 1 for i, n in enumerate(ex_sorted)}
        for n in sorted(bet_extras):
            f    = ef[n] if n < len(ef) else 0
            rank = ex_rank.get(n, max_extra)
            extra_stats.append({
                "number": n, "frequency": f,
                "pct": round(f / total * 100, 1),
                "rank": rank, "is_hot": rank <= max_extra // 4,
            })

    # ── Recorrer cada sorteo ──
    match_results = []
    for d in draws:
        draw_nums  = set(d.get("numbers") or [])
        draw_extra = set(d.get("extra_numbers") or [])
        matched    = sorted(bet_set & draw_nums)
        matched_ex = sorted(extra_set & draw_extra)
        match_results.append({
            "date":              str(d.get("draw_date") or d.get("date") or ""),
            "numbers":           d.get("numbers") or [],
            "extra_numbers":     d.get("extra_numbers") or [],
            "matched":           matched,
            "matched_count":     len(matched),
            "extra_matched":     matched_ex,
            "extra_matched_count": len(matched_ex),
        })

    # ── Distribución de aciertos ──
    distribution = {}
    for m in match_results:
        k = m["matched_count"]
        distribution[k] = distribution.get(k, 0) + 1

    # ── Mejor coincidencia histórica ──
    best = max(match_results,
               key=lambda x: x["matched_count"] + x["extra_matched_count"] * 0.5)

    # ── Aciertos en el último sorteo ──
    # Usar max por draw_date en lugar de asumir draws[0] = más reciente
    last_draw_match = (
        max(match_results, key=lambda x: str(x.get("date", "")))
        if match_results else None
    )

    # ── Apuesta mejorada ──
    # Reemplazar hasta 2 números muy fríos por los más calientes disponibles
    hot_pool   = [n for n in all_sorted if n not in bet_set]
    cold_order = sorted(bet_numbers, key=lambda n: mf[n])  # más frío primero
    to_replace = [n for n in cold_order
                  if rank_map.get(n, max_main) > max_main * 0.6][:2]

    improved   = list(bet_numbers)
    improvements = []
    for i, cold in enumerate(to_replace):
        if i < len(hot_pool):
            hot = hot_pool[i]
            improved = [hot if x == cold else x for x in improved]
            improvements.append({
                "replaced":    cold,
                "with":        hot,
                "old_freq":    mf[cold],
                "new_freq":    mf[hot],
                "old_rank":    rank_map[cold],
                "new_rank":    rank_map[hot],
            })

    # Estadísticas de apuesta mejorada comparadas vs sorteos
    improved_set     = set(improved)
    improved_matches = []
    for d in draws:
        draw_nums = set(d.get("numbers") or [])
        improved_matches.append(len(improved_set & draw_nums))

    improved_dist = {}
    for k in improved_matches:
        improved_dist[k] = improved_dist.get(k, 0) + 1

    # ── Top 30 sorteos con ≥ 2 aciertos ──
    recent = sorted(
        [m for m in match_results if m["matched_count"] >= 2],
        key=lambda x: -(x["matched_count"] + x["extra_matched_count"] * 0.5)
    )[:30]

    return {
        "bet":                  sorted(bet_numbers),
        "extra_bet":            sorted(bet_extras or []),
        "total_draws_analyzed": total,
        "distribution":         distribution,
        "improved_distribution": improved_dist,
        "best_match":           best,
        "last_draw_match":      last_draw_match,
        "number_stats":         number_stats,
        "extra_stats":          extra_stats,
        "suggested_bet":        {
            "numbers":      sorted(improved),
            "improvements": improvements,
        },
        "recent_matches": recent,
    }




# ── La Quiniela ───────────────────────────────────────────────────────────────

# Codificación interna: 1=local(1), 2=empate(X), 3=visitante(2)
_QL = {1: "1", 2: "X", 3: "2"}
_QL_GOAL = {0: "0", 1: "1", 2: "2", 3: "M"}
_QL_SIGN_POS = 14
_QL_TOTAL_POS = 15
_QL_CANONICAL_LEN = 16


def _ql_labels(combo: list) -> list:
    normalized = normalize_quiniela_numbers(combo)
    if not normalized:
        return []
    return [_QL.get(r, "?") for r in normalized[:_QL_SIGN_POS]] + [_ql_score_label(normalized[14], normalized[15])]


def _ql_score_label(home: int, away: int) -> str:
    return f"{_QL_GOAL.get(home, '?')}-{_QL_GOAL.get(away, '?')}"


def _ql_legacy_score(sign: int) -> tuple[int, int]:
    if sign == 1:
        return (1, 0)
    if sign == 2:
        return (1, 1)
    return (0, 1)


def normalize_quiniela_numbers(numbers: list) -> Optional[list]:
    """Canonical Quiniela format: 14 signs + P15 home goals + P15 away goals.

    Sign values are 1=home, 2=X, 3=away. P15 goals use 0, 1, 2, 3 where
    3 represents "M" (three or more goals). Legacy 15-sign rows are accepted
    by deriving a minimal P15 score from the old sign.
    """
    try:
        nums = [int(n) for n in (numbers or [])]
    except (TypeError, ValueError):
        return None
    if len(nums) >= _QL_CANONICAL_LEN:
        signs = nums[:_QL_SIGN_POS]
        p15 = nums[_QL_SIGN_POS:_QL_CANONICAL_LEN]
        if all(n in (1, 2, 3) for n in signs) and all(n in (0, 1, 2, 3) for n in p15):
            return signs + p15
        return None
    if len(nums) >= _QL_TOTAL_POS and all(n in (1, 2, 3) for n in nums[:_QL_TOTAL_POS]):
        return nums[:_QL_SIGN_POS] + list(_ql_legacy_score(nums[_QL_SIGN_POS]))
    return None


def _normalize_quiniela_draw(draw: dict) -> dict | None:
    nums = normalize_quiniela_numbers(draw.get("numbers") or [])
    if not nums:
        return None
    d = dict(draw)
    d["numbers"] = nums
    d["legacy_p15"] = len(draw.get("numbers") or []) == _QL_TOTAL_POS
    return d


def _complete_quiniela_draws(draws: list) -> list:
    complete = []
    for d in draws:
        normalized = _normalize_quiniela_draw(d)
        if normalized:
            complete.append(normalized)
    return complete


def _quiniela_hits(pred: list, actual: list) -> int:
    p = normalize_quiniela_numbers(pred)
    a = normalize_quiniela_numbers(actual)
    if not p or not a:
        return 0
    sign_hits = sum(1 for i, r in enumerate(p[:_QL_SIGN_POS]) if r == a[i])
    p15_hit = 1 if p[14] == a[14] and p[15] == a[15] else 0
    return sign_hits + p15_hit


def quiniela_hits(pred: list, actual: list) -> int:
    return _quiniela_hits(pred, actual)


def _quiniela_distribution(draws: list, combo: list) -> dict:
    dist = Counter()
    for d in _complete_quiniela_draws(draws):
        dist[_quiniela_hits(combo, d["numbers"])] += 1
    return dict(dist)


def _quiniela_position_stats(combo: list, pos_freq: list, p15_counter: Counter) -> list:
    normalized = normalize_quiniela_numbers(combo) or []
    detail = []
    for i, pick in enumerate(normalized[:_QL_SIGN_POS]):
        pf = pos_freq[i] if i < len(pos_freq) else {1: 0, 2: 0, 3: 0}
        total = sum(pf.values()) or 1
        ordered = sorted((1, 2, 3), key=lambda r: (-pf.get(r, 0), r))
        rank = ordered.index(pick) + 1 if pick in ordered else 3
        pct = round(pf.get(pick, 0) / total * 100, 1)
        top = ordered[0]
        second = ordered[1]
        detail.append({
            "position": i + 1,
            "number": pick,
            "label": _QL.get(pick, "?"),
            "frequency": pf.get(pick, 0),
            "pct": pct,
            "rank": rank,
            "top_pick": top,
            "top_label": _QL.get(top, "?"),
            "top_pct": round(pf.get(top, 0) / total * 100, 1),
            "margin": round((pf.get(top, 0) - pf.get(second, 0)) / total * 100, 1),
            "is_hot": rank == 1 and pct >= 42,
            "is_warm": rank == 1 and pct < 42,
            "is_cold": rank == 2,
            "is_vcold": rank == 3,
        })
    if len(normalized) >= _QL_CANONICAL_LEN:
        score = (normalized[14], normalized[15])
        total_scores = sum(p15_counter.values()) or 1
        ordered_scores = sorted(
            p15_counter.keys() or [score],
            key=lambda s: (-p15_counter.get(s, 0), s[0], s[1]),
        )
        if score not in ordered_scores:
            ordered_scores.append(score)
        top = ordered_scores[0]
        second = ordered_scores[1] if len(ordered_scores) > 1 else top
        freq = p15_counter.get(score, 0)
        pct = round(freq / total_scores * 100, 1)
        top_pct = round(p15_counter.get(top, 0) / total_scores * 100, 1)
        detail.append({
            "position": _QL_TOTAL_POS,
            "is_p15": True,
            "number": list(score),
            "label": _ql_score_label(*score),
            "frequency": freq,
            "pct": pct,
            "rank": ordered_scores.index(score) + 1,
            "top_pick": list(top),
            "top_label": _ql_score_label(*top),
            "top_pct": top_pct,
            "margin": round((p15_counter.get(top, 0) - p15_counter.get(second, 0)) / total_scores * 100, 1),
            "is_hot": pct >= 18,
            "is_warm": pct < 18 and pct >= 10,
            "is_cold": pct < 10,
            "is_vcold": pct < 5,
        })
    return detail


def quiniela_stats(draws: list) -> dict:
    """Analisis estadistico para La Quiniela: 14 signos + Pleno al 15."""
    complete = _complete_quiniela_draws(draws)
    if not complete:
        return {}

    total = len(complete)
    n_pos = _QL_SIGN_POS
    pos_freq: list[dict] = [{1: 0, 2: 0, 3: 0} for _ in range(n_pos)]
    overall = {1: 0, 2: 0, 3: 0}
    profile_counter = Counter()
    p15_home = Counter()
    p15_away = Counter()
    p15_score = Counter()
    legacy_p15 = 0

    for d in complete:
        nums = (d.get("numbers") or [])[:n_pos]
        p15 = tuple((d.get("numbers") or [])[14:16])
        profile_counter[(nums.count(1), nums.count(2), nums.count(3))] += 1
        if d.get("legacy_p15"):
            legacy_p15 += 1
        if len(p15) == 2:
            p15_home[p15[0]] += 1
            p15_away[p15[1]] += 1
            p15_score[p15] += 1
        for i, r in enumerate(nums):
            pos_freq[i][r] += 1
            overall[r] += 1

    pos_pct = []
    positions = []
    for i, pf in enumerate(pos_freq):
        t = sum(pf.values()) or 1
        pct = {r: round(pf[r] / t * 100, 1) for r in (1, 2, 3)}
        ranked = sorted((1, 2, 3), key=lambda r: (-pf[r], r))
        top = ranked[0]
        second = ranked[1]
        pos_pct.append(pct)
        positions.append({
            "position": i + 1,
            "counts": {str(r): pf[r] for r in (1, 2, 3)},
            "pct": {str(r): pct[r] for r in (1, 2, 3)},
            "predicted": top,
            "label": _QL.get(top, "?"),
            "confidence": pct[top],
            "margin": round(pct[top] - pct[second], 1),
        })

    def pct_map(counter: Counter) -> dict:
        t = sum(counter.values()) or 1
        return {str(k): round(counter.get(k, 0) / t * 100, 1) for k in (0, 1, 2, 3)}

    if p15_score:
        top_score = sorted(p15_score.keys(), key=lambda s: (-p15_score[s], s[0], s[1]))[0]
    else:
        top_score = (
            max((0, 1, 2, 3), key=lambda n: p15_home.get(n, 0)),
            max((0, 1, 2, 3), key=lambda n: p15_away.get(n, 0)),
        )
    predicted = [p["predicted"] for p in positions] + list(top_score)
    total_signs = sum(overall.values()) or 1
    last_draw = dict(complete[0])
    last_draw["labels"] = _ql_labels(last_draw.get("numbers") or [])

    return {
        "total": total,
        "pos_freq": pos_freq,
        "pos_pct": pos_pct,
        "positions": positions,
        "predicted": predicted,
        "pred_labels": _ql_labels(predicted),
        "last_draw": last_draw,
        "overall": {
            "counts": {str(r): overall[r] for r in (1, 2, 3)},
            "pct": {str(r): round(overall[r] / total_signs * 100, 1) for r in (1, 2, 3)},
            "labels": {"1": "1", "2": "X", "3": "2"},
        },
        "p15": {
            "counts": {
                "home": {str(k): p15_home.get(k, 0) for k in (0, 1, 2, 3)},
                "away": {str(k): p15_away.get(k, 0) for k in (0, 1, 2, 3)},
            },
            "pct": {
                "home": pct_map(p15_home),
                "away": pct_map(p15_away),
            },
            "score_distribution": [
                {
                    "score": [h, a],
                    "label": _ql_score_label(h, a),
                    "count": count,
                    "pct": round(count / total * 100, 1),
                }
                for (h, a), count in p15_score.most_common(12)
            ],
            "predicted": list(top_score),
            "label": _ql_score_label(*top_score),
            "legacy_count": legacy_p15,
        },
        "profile_distribution": [
            {
                "home": h,
                "draw": x,
                "away": a,
                "pattern": f"{h}-{x}-{a}",
                "count": count,
                "pct": round(count / total * 100, 1),
            }
            for (h, x, a), count in profile_counter.most_common(12)
        ],
        "most_predictable": sorted(positions, key=lambda p: -p["confidence"])[:5],
        "most_open": sorted(positions, key=lambda p: (p["margin"], -p["confidence"]))[:5],
    }


def quiniela_recommend(draws: list, team_context: Optional[dict] = None) -> list:
    """Recomendacion de Quiniela restringida al contexto historico de equipos."""
    complete = _complete_quiniela_draws(draws)
    s6 = normalize_quiniela_numbers((team_context or {}).get("numbers") or [])
    if team_context and team_context.get("available") and s6:
        team_conf = round(float(team_context.get("confidence") or 0), 1)
        return [{
            "id": 6,
            "rank": 1,
            "icon": "EQ",
            "strategy": "Contexto de Equipos",
            "description": "Analiza historico de los equipos, H2H reciente y rachas de victorias/derrotas.",
            "numbers": s6,
            "combo": s6,
            "labels": _ql_labels(s6),
            "p15_label": _ql_score_label(s6[14], s6[15]),
            "confidence": team_conf,
            "team_context": team_context,
            "analysis_scope": "team_results_only",
            "rationale": [
                f"Usa equipos registrados para {team_context.get('target_date')}",
                f"Campana analizada: {team_context.get('campaign')}",
                "Prioriza resultados recientes entre los equipos enfrentados y rachas actuales",
                "Combina forma reciente, H2H, local/visitante, campana y goal average",
                f"Pleno al 15 estimado por goles esperados: {_ql_score_label(s6[14], s6[15])}",
            ],
            "position_stats": [],
            "number_stats": [],
            "distribution": {},
            "pct_10plus": 0,
            "pct_3plus": 0,
            "expected_matches": 0,
            "total_simulated": len(complete),
            "is_quiniela": True,
        }]
    return []


def quiniela_analyze_bet(draws: list, bet_numbers: list) -> dict:
    """Analiza una apuesta de Quiniela: 14 signos + marcador P15."""
    complete = _complete_quiniela_draws(draws)
    bet = normalize_quiniela_numbers(bet_numbers or [])
    if not complete or not bet:
        return {}

    stats = quiniela_stats(complete)
    pos_freq = stats["pos_freq"]
    p15_dist = Counter(tuple(d["numbers"][14:16]) for d in complete)
    total = len(complete)

    match_results = []
    for d in complete:
        actual = d.get("numbers") or []
        matched_positions = [i + 1 for i, r in enumerate(bet[:_QL_SIGN_POS]) if r == actual[i]]
        if bet[14] == actual[14] and bet[15] == actual[15]:
            matched_positions.append(_QL_TOTAL_POS)
        match_results.append({
            "date": str(d.get("draw_date") or d.get("date") or ""),
            "numbers": actual,
            "labels": _ql_labels(actual),
            "matched_positions": matched_positions,
            "matched_count": len(matched_positions),
            "hits": len(matched_positions),
        })

    distribution = Counter(m["matched_count"] for m in match_results)
    best = max(match_results, key=lambda x: x["matched_count"])
    last_draw_match = max(match_results, key=lambda x: str(x.get("date", "")))

    suggested = stats["predicted"]
    improved_dist = _quiniela_distribution(complete, suggested)
    improvements = []
    for i, (old, new) in enumerate(zip(bet[:_QL_SIGN_POS], suggested[:_QL_SIGN_POS])):
        if old == new:
            continue
        pf = pos_freq[i]
        t = sum(pf.values()) or 1
        improvements.append({
            "position": i + 1,
            "remove": old,
            "remove_label": _QL.get(old, "?"),
            "add": new,
            "add_label": _QL.get(new, "?"),
            "remove_pct": round(pf.get(old, 0) / t * 100, 1),
            "add_pct": round(pf.get(new, 0) / t * 100, 1),
        })
    if bet[14:16] != suggested[14:16]:
        old_score = tuple(bet[14:16])
        new_score = tuple(suggested[14:16])
        t = sum(p15_dist.values()) or 1
        improvements.append({
            "position": _QL_TOTAL_POS,
            "is_p15": True,
            "remove": list(old_score),
            "remove_label": _ql_score_label(*old_score),
            "add": list(new_score),
            "add_label": _ql_score_label(*new_score),
            "remove_pct": round(p15_dist.get(old_score, 0) / t * 100, 1),
            "add_pct": round(p15_dist.get(new_score, 0) / t * 100, 1),
        })

    threshold = 8
    recent = sorted(
        [m for m in match_results if m["matched_count"] >= threshold],
        key=lambda x: -x["matched_count"],
    )[:30]

    return {
        "is_quiniela": True,
        "bet": bet,
        "labels": _ql_labels(bet),
        "total_draws_analyzed": total,
        "distribution": dict(distribution),
        "improved_distribution": improved_dist,
        "best_match": best,
        "last_draw_match": last_draw_match,
        "number_stats": _quiniela_position_stats(bet, pos_freq, p15_dist),
        "position_stats": _quiniela_position_stats(bet, pos_freq, p15_dist),
        "suggested_bet": {
            "numbers": suggested,
            "labels": _ql_labels(suggested),
            "p15_label": _ql_score_label(suggested[14], suggested[15]),
            "improvements": improvements,
        },
        "recent_matches": recent,
        "hit_threshold": threshold,
    }


def analyze(draws: list, lot: dict, analysis_type: str = "all") -> dict:
    if not draws:
        return {}

    result = {}
    t = analysis_type

    if t in ("all", "frequency"):
        result["frequency"] = frequency(draws, lot)
    if t in ("all", "pairs"):
        result["pairs"] = pairs(draws)
    if t in ("all", "trios"):
        result["trios"] = trios(draws)
    if t in ("all", "stats"):
        result["stats"] = stats(draws, lot)
    if t in ("all", "gaps"):
        result["gaps"] = gaps(draws, lot)
    if t in ("all", "sums"):
        result["sums"] = sum_stats(draws, lot)

    return result
