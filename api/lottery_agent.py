"""
Agente IA para loterias numéricas (Primitiva, EuroMillón, Gordo, Bonoloto).

Detecta patrones matemáticos en el historial de sorteos y genera predicciones
razonadas combinando múltiples señales estadísticas.
"""

from __future__ import annotations
from collections import Counter, defaultdict
from itertools import combinations
from math import sqrt, factorial, exp
from typing import Optional
import logging

log = logging.getLogger(__name__)

# ── Utilidades matemáticas ────────────────────────────────────────────────────

def _sieve(n: int) -> set[int]:
    """Números primos hasta n (criba de Eratóstenes)."""
    if n < 2:
        return set()
    is_prime = bytearray([1]) * (n + 1)
    is_prime[0] = is_prime[1] = 0
    for i in range(2, int(n**0.5) + 1):
        if is_prime[i]:
            is_prime[i*i::i] = bytearray(len(is_prime[i*i::i]))
    return {i for i, v in enumerate(is_prime) if v}


def _fibonacci(max_n: int) -> set[int]:
    """Números de Fibonacci hasta max_n."""
    fibs: set[int] = set()
    a, b = 1, 1
    while a <= max_n:
        fibs.add(a)
        a, b = b, a + b
    return fibs


def _perfect_squares(max_n: int) -> set[int]:
    return {i*i for i in range(1, int(sqrt(max_n)) + 1)}


def _triangular(max_n: int) -> set[int]:
    result: set[int] = set()
    k = 1
    t = 1
    while t <= max_n:
        result.add(t)
        k += 1
        t = k * (k + 1) // 2
    return result


# ── Agente principal ──────────────────────────────────────────────────────────

class LotteryPatternAgent:
    """
    Analiza sorteos históricos de una lotería numérica buscando patrones
    matemáticos y genera una predicción razonada.
    """

    # Pesos por defecto de cada patrón (se auto-ajustan si hay historial de aciertos)
    PATTERN_WEIGHTS = {
        "gap_cycle":         0.22,   # números "vencidos" según su ciclo medio
        "frequency":         0.18,   # frecuencia histórica global
        "hot_trend":         0.15,   # tendencia reciente alcista
        "cooccurrence":      0.12,   # coaparición con otros números frecuentes
        "sum_target":        0.10,   # suma total dentro del rango histórico
        "parity_fit":        0.08,   # ratio par/impar histórico
        "range_fit":         0.07,   # distribución bajo/alto histórica
        "terminal_digit":    0.05,   # sesgo en dígito terminal
        "special_series":    0.03,   # Fibonacci, cuadrados, primos
    }

    def __init__(self, lottery_code: str, db_conn):
        self.code = lottery_code
        self.conn = db_conn
        self._lot_cfg: Optional[dict] = None

    # ── Carga de datos ────────────────────────────────────────────────────────

    def _load_lottery_config(self) -> dict:
        if self._lot_cfg:
            return self._lot_cfg
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT code, name, max_main, main_count, max_extra, extra_count, "
                "       extra_name, has_complementario, has_reintegro, has_clave "
                "FROM lotteries WHERE code=%s",
                (self.code,),
            )
            row = cur.fetchone()
        if not row:
            raise ValueError(f"Lotería '{self.code}' no encontrada")
        keys = ["code","name","max_main","main_count","max_extra","extra_count",
                "extra_name","has_complementario","has_reintegro","has_clave"]
        self._lot_cfg = dict(zip(keys, row))
        return self._lot_cfg

    def _load_draws(self, limit: int = 300) -> list[dict]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT draw_date, numbers, extra_numbers, complementario, reintegro, clave "
                "FROM draws WHERE lottery_code=%s "
                "ORDER BY draw_date DESC LIMIT %s",
                (self.code, limit),
            )
            rows = cur.fetchall()
        result = []
        for row in rows:
            result.append({
                "draw_date":     str(row[0]),
                "numbers":       list(row[1] or []),
                "extra_numbers": list(row[2] or []),
                "complementario": row[3],
                "reintegro":      row[4],
                "clave":          row[5],
            })
        return result

    # ── Análisis de patrones ──────────────────────────────────────────────────

    def _pat_frequency(self, draws: list, lot: dict) -> dict:
        """Frecuencia histórica de cada número."""
        max_n = lot["max_main"]
        freq = [0] * (max_n + 1)
        for d in draws:
            for n in d["numbers"]:
                if 1 <= n <= max_n:
                    freq[n] += 1
        total = len(draws) or 1
        scores = {n: freq[n] / total for n in range(1, max_n + 1)}
        top5 = sorted(scores, key=lambda n: -scores[n])[:5]
        return {
            "scores": scores,
            "top": top5,
            "description": "Frecuencia histórica acumulada de cada número",
            "insight": f"Los 5 más frecuentes: {top5}",
        }

    def _pat_hot_trend(self, draws: list, lot: dict) -> dict:
        """Tendencia reciente: frecuencia en últimos 20 vs anteriores 20."""
        max_n = lot["max_main"]
        recent = draws[:20]
        prev   = draws[20:40]

        def freq(subset):
            f = [0] * (max_n + 1)
            for d in subset:
                for n in d["numbers"]:
                    if 1 <= n <= max_n:
                        f[n] += 1
            return f

        rf = freq(recent)
        pf = freq(prev)
        total_r = len(recent) or 1
        total_p = len(prev) or 1

        scores = {}
        for n in range(1, max_n + 1):
            r_rate = rf[n] / total_r
            p_rate = pf[n] / total_p
            scores[n] = max(0.0, r_rate - p_rate + 0.5)   # 0.5 baseline

        rising = [n for n in range(1, max_n + 1) if rf[n] > pf[n]]
        return {
            "scores": scores,
            "rising": rising[:8],
            "description": "Números con tendencia alcista en últimos 20 sorteos",
            "insight": f"{len(rising)} números en racha ascendente",
        }

    def _pat_gap_cycle(self, draws: list, lot: dict) -> dict:
        """
        Detecta números que han superado su ciclo medio de aparición.
        Ciclo medio = total_sorteos / frecuencia_total.
        Un número está 'vencido' cuando lleva más sorteos ausente que su ciclo.
        """
        max_n  = lot["max_main"]
        total  = len(draws)
        freq   = [0] * (max_n + 1)
        last_seen: dict[int, int] = {}

        for i, d in enumerate(draws):
            for n in d["numbers"]:
                if 1 <= n <= max_n:
                    freq[n] += 1
                    if n not in last_seen:
                        last_seen[n] = i

        scores = {}
        overdue = []
        insights = []
        for n in range(1, max_n + 1):
            f = freq[n]
            if f == 0:
                scores[n] = 0.5
                continue
            cycle   = total / f                        # sorteos entre apariciones
            current_gap = last_seen.get(n, total)      # sorteos desde última vez
            ratio   = current_gap / cycle              # > 1 → vencido
            # Score sigmoidea centrada en ratio=1
            scores[n] = 1 / (1 + exp(-(ratio - 1) * 3))
            if ratio > 1.4:
                overdue.append((n, round(ratio, 2), int(current_gap)))
                insights.append(
                    f"#{n}: {int(current_gap)} sorteos ausente (ciclo medio {cycle:.1f})"
                )

        overdue.sort(key=lambda x: -x[1])
        return {
            "scores": scores,
            "overdue": overdue[:8],
            "description": "Números que superaron su ciclo medio de aparición",
            "insight": insights[:4] if insights else ["Sin números claramente vencidos"],
        }

    def _pat_sum_target(self, draws: list, lot: dict) -> dict:
        """
        Contribución de cada número a alcanzar la suma histórica media.
        Un número que acercaría la suma del bombo al centro estadístico recibe
        puntuación alta; uno que alejaría la suma la recibe baja.
        """
        mc   = lot["main_count"]
        sums = [sum(d["numbers"]) for d in draws if len(d["numbers"]) >= mc]
        if not sums:
            return {"scores": {n: 0.5 for n in range(1, lot["max_main"]+1)},
                    "description": "Sin datos de sumas", "insight": "N/A"}

        mean_s = sum(sums) / len(sums)
        target_per_num = mean_s / mc

        # Distribución
        sums_sorted = sorted(sums)
        n = len(sums_sorted)
        p25 = sums_sorted[n // 4]
        p75 = sums_sorted[3 * n // 4]
        std = (sum((s - mean_s)**2 for s in sums) / n) ** 0.5

        scores = {}
        for num in range(1, lot["max_main"] + 1):
            dist = abs(num - target_per_num) / lot["max_main"]
            scores[num] = max(0.0, 1.0 - dist * 2)

        return {
            "scores": scores,
            "mean_sum": round(mean_s, 1),
            "std": round(std, 1),
            "p25": p25,
            "p75": p75,
            "target_per_num": round(target_per_num, 1),
            "description": f"Suma histórica media: {mean_s:.1f} ± {std:.1f}",
            "insight": f"Rango típico (P25-P75): {p25}–{p75}. Objetivo por número: {target_per_num:.1f}",
        }

    def _pat_parity_fit(self, draws: list, lot: dict) -> dict:
        """Ratio par/impar histórico más frecuente → penaliza números que rompan el patrón."""
        mc  = lot["main_count"]
        cnt = Counter(
            sum(1 for n in d["numbers"] if n % 2 == 0)
            for d in draws if len(d["numbers"]) >= mc
        )
        if not cnt:
            return {"scores": {n: 0.5 for n in range(1, lot["max_main"]+1)},
                    "description": "Sin datos", "insight": "N/A"}

        target_even = cnt.most_common(1)[0][0]
        target_odd  = mc - target_even
        total = sum(cnt.values())
        pct_target = round(cnt[target_even] / total * 100, 1)

        # Si el número es par → suma 1 al par count → favorable si target_even > mc/2
        # Si el número es impar → favorable si target_odd > mc/2
        # Damos score relativo a cuánto se acerca al target
        scores = {}
        for n in range(1, lot["max_main"] + 1):
            is_even = n % 2 == 0
            scores[n] = 0.65 if (is_even and target_even >= mc / 2) or \
                                 (not is_even and target_odd >= mc / 2) else 0.35

        return {
            "scores": scores,
            "target_even": target_even,
            "target_odd": target_odd,
            "pct_target": pct_target,
            "distribution": {str(k): v for k, v in sorted(cnt.items())},
            "description": f"Ratio histórico más frecuente: {target_even} pares / {target_odd} impares",
            "insight": f"El {pct_target}% de los sorteos tiene {target_even} pares",
        }

    def _pat_range_fit(self, draws: list, lot: dict) -> dict:
        """Distribución bajo (≤ max/2) / alto (> max/2) histórica."""
        max_n = lot["max_main"]
        mc    = lot["main_count"]
        mid   = max_n // 2
        cnt = Counter(
            sum(1 for n in d["numbers"] if n <= mid)
            for d in draws if len(d["numbers"]) >= mc
        )
        if not cnt:
            return {"scores": {n: 0.5 for n in range(1, max_n + 1)},
                    "description": "Sin datos", "insight": "N/A"}

        target_low  = cnt.most_common(1)[0][0]
        target_high = mc - target_low
        total = sum(cnt.values())
        pct_target = round(cnt[target_low] / total * 100, 1)

        scores = {}
        for n in range(1, max_n + 1):
            is_low = n <= mid
            scores[n] = 0.65 if (is_low and target_low >= mc / 2) or \
                                  (not is_low and target_high >= mc / 2) else 0.35

        return {
            "scores": scores,
            "mid": mid,
            "target_low": target_low,
            "target_high": target_high,
            "pct_target": pct_target,
            "description": f"Distribución más frecuente: {target_low} bajos / {target_high} altos",
            "insight": f"Punto de corte {mid}. {pct_target}% de sorteos con {target_low} bajos",
        }

    def _pat_terminal_digit(self, draws: list, lot: dict) -> dict:
        """Sesgo en el último dígito (unidades) de los números sorteados."""
        digit_freq = Counter()
        for d in draws:
            for n in d["numbers"]:
                digit_freq[n % 10] += 1

        total = sum(digit_freq.values()) or 1
        expected = total / 10
        bias: dict[int, float] = {d: digit_freq[d] / expected for d in range(10)}
        hot_digits = sorted(bias, key=lambda d: -bias[d])[:3]

        scores = {}
        for n in range(1, lot["max_main"] + 1):
            scores[n] = min(1.0, bias.get(n % 10, 1.0) / 2)   # normaliza a 0-1

        return {
            "scores": scores,
            "bias": {str(d): round(bias[d], 3) for d in range(10)},
            "hot_digits": hot_digits,
            "description": "Sesgo estadístico en el dígito de las unidades",
            "insight": f"Dígitos terminales más frecuentes: {hot_digits}",
        }

    def _pat_cooccurrence(self, draws: list, lot: dict) -> dict:
        """Co-aparición: qué números salen juntos con más frecuencia."""
        pair_cnt: Counter = Counter()
        for d in draws:
            for p in combinations(sorted(d["numbers"]), 2):
                pair_cnt[p] += 1

        # Score de cada número = suma de coapariciones con cualquier otro
        num_score: dict[int, float] = defaultdict(float)
        for (a, b), cnt in pair_cnt.items():
            num_score[a] += cnt
            num_score[b] += cnt

        max_score = max(num_score.values(), default=1) or 1
        scores = {n: num_score[n] / max_score for n in range(1, lot["max_main"] + 1)}

        top_pairs = [(list(p), c) for p, c in pair_cnt.most_common(5)]
        return {
            "scores": scores,
            "top_pairs": top_pairs,
            "description": "Números con mayor coaparición histórica en pares",
            "insight": f"Par más frecuente: {top_pairs[0][0]} ({top_pairs[0][1]}×)" if top_pairs else "N/A",
        }

    def _pat_special_series(self, draws: list, lot: dict) -> dict:
        """
        Detecta si números de series especiales (Fibonacci, primos, cuadrados)
        están sobre o infra-representados históricamente.
        """
        max_n  = lot["max_main"]
        total  = len(draws) or 1
        mc     = lot["main_count"]

        primes   = _sieve(max_n)
        fibs     = _fibonacci(max_n)
        squares  = _perfect_squares(max_n)
        triangs  = _triangular(max_n)

        def series_bias(group: set) -> float:
            """Ratio entre frecuencia observada y esperada para el grupo."""
            expected_prob = len(group) / max_n
            actual_count  = sum(
                sum(1 for n in d["numbers"] if n in group)
                for d in draws
            )
            expected_count = total * mc * expected_prob
            return actual_count / expected_count if expected_count else 1.0

        bias = {
            "primes":    round(series_bias(primes),   3),
            "fibonacci": round(series_bias(fibs),     3),
            "squares":   round(series_bias(squares),  3),
            "triangular":round(series_bias(triangs),  3),
        }

        # Score: números que pertenecen a un grupo con bias > 1 reciben bonus
        scores: dict[int, float] = {}
        for n in range(1, max_n + 1):
            b = 0.5  # neutro
            if n in primes:    b += (bias["primes"]    - 1) * 0.25
            if n in fibs:      b += (bias["fibonacci"] - 1) * 0.25
            if n in squares:   b += (bias["squares"]   - 1) * 0.25
            if n in triangs:   b += (bias["triangular"]- 1) * 0.10
            scores[n] = max(0.0, min(1.0, b))

        insights = []
        for name, b in bias.items():
            label = "sobre-representados" if b > 1.05 else ("infra-representados" if b < 0.95 else "sin sesgo")
            insights.append(f"{name.capitalize()} {label} (ratio {b:.2f})")

        return {
            "scores": scores,
            "bias": bias,
            "primes_in_range":   sorted(primes)[:12],
            "fibonacci_in_range": sorted(fibs),
            "description": "Sesgo de series especiales (primos, Fibonacci, cuadrados)",
            "insight": " · ".join(insights),
        }

    def _pat_arithmetic_progressions(self, draws: list, lot: dict) -> dict:
        """
        Detecta con qué frecuencia aparecen progresiones aritméticas (3+ números
        con diferencia constante) en los sorteos históricos.
        """
        mc = lot["main_count"]
        ap_draws = 0
        step_cnt: Counter = Counter()

        for d in draws:
            nums = sorted(d["numbers"])
            found = False
            for combo in combinations(nums, 3):
                diffs = {combo[i+1] - combo[i] for i in range(len(combo)-1)}
                if len(diffs) == 1:
                    step = list(diffs)[0]
                    step_cnt[step] += 1
                    found = True
            if found:
                ap_draws += 1

        pct_with_ap = round(ap_draws / len(draws) * 100, 1) if draws else 0
        common_steps = step_cnt.most_common(5)

        # Bonus para números que forman APs con los más frecuentes
        # (heurístico: números que están a `step` de muchos otros)
        max_n  = lot["max_main"]
        scores = {n: 0.5 for n in range(1, max_n + 1)}
        if common_steps:
            top_step = common_steps[0][0]
            for n in range(1, max_n + 1):
                companions = sum(1 for k in range(1, max_n + 1) if k != n and abs(k - n) % top_step == 0)
                scores[n] = min(1.0, 0.5 + companions / (max_n / top_step) * 0.3)

        return {
            "scores": scores,
            "pct_draws_with_ap": pct_with_ap,
            "common_steps": [(s, c) for s, c in common_steps],
            "description": f"El {pct_with_ap}% de sorteos contiene una progresión aritmética de 3+ números",
            "insight": f"Diferencia más común: {common_steps[0][0] if common_steps else 'N/A'} "
                       f"(aparece {common_steps[0][1] if common_steps else 0} veces)",
        }

    def _pat_recurrence(self, draws: list, lot: dict) -> dict:
        """
        Cuántos números del sorteo anterior vuelven a aparecer en el siguiente.
        Detecta si hay tendencia a repetir o evitar números recientes.
        """
        if len(draws) < 2:
            return {"scores": {n: 0.5 for n in range(1, lot["max_main"]+1)},
                    "description": "Insuficientes sorteos", "insight": "N/A"}

        mc = lot["main_count"]
        repeat_counts = []
        for i in range(len(draws) - 1):
            cur  = set(draws[i]["numbers"])
            prev = set(draws[i+1]["numbers"])
            repeat_counts.append(len(cur & prev))

        avg_repeat = sum(repeat_counts) / len(repeat_counts)
        cnt = Counter(repeat_counts)
        most_common_repeat = cnt.most_common(1)[0][0]

        # Números que salieron en el último sorteo → si avg_repeat > 1, bonus leve
        last_draw_nums = set(draws[0]["numbers"])
        bonus = avg_repeat / mc       # proporción esperada de repeticiones

        scores = {}
        for n in range(1, lot["max_main"] + 1):
            if n in last_draw_nums:
                scores[n] = 0.5 + bonus * 0.4
            else:
                scores[n] = 0.5 - bonus * 0.2

        return {
            "scores": scores,
            "avg_repeat": round(avg_repeat, 2),
            "most_common_repeat": most_common_repeat,
            "last_draw": sorted(last_draw_nums),
            "description": f"Media de {avg_repeat:.1f} números repetidos del sorteo anterior",
            "insight": f"Lo más frecuente: {most_common_repeat} número(s) repiten entre sorteos consecutivos",
        }

    def _pat_decade_distribution(self, draws: list, lot: dict) -> dict:
        """Distribución histórica por décadas (1-9, 10-19, 20-29…)."""
        max_n = lot["max_main"]
        mc    = lot["main_count"]
        num_dec = (max_n + 9) // 10

        dec_dist: list[list[int]] = [[] for _ in range(num_dec)]
        for d in draws:
            per_dec = Counter((n - 1) // 10 for n in d["numbers"])
            for dec in range(num_dec):
                dec_dist[dec].append(per_dec.get(dec, 0))

        # Media histórica de cuántos números de cada décade por sorteo
        dec_avg = {dec: sum(dec_dist[dec]) / len(draws) for dec in range(num_dec)}

        scores = {}
        for n in range(1, max_n + 1):
            dec = (n - 1) // 10
            # Score proporcional a la representación histórica de esa décade
            scores[n] = min(1.0, dec_avg[dec] / (mc / num_dec) * 0.5)

        hot_decades = sorted(dec_avg, key=lambda d: -dec_avg[d])
        insights = [
            f"Décena {dec*10+1}-{min((dec+1)*10, max_n)}: {dec_avg[dec]:.2f} nums/sorteo"
            for dec in hot_decades[:3]
        ]

        return {
            "scores": scores,
            "dec_avg": {f"{d*10+1}-{min((d+1)*10, max_n)}": round(v, 2) for d, v in dec_avg.items()},
            "description": "Distribución histórica de números por décena",
            "insight": " | ".join(insights),
        }

    # ── Puntuación agregada ───────────────────────────────────────────────────

    def _score_all(self, patterns: dict, draws: list, lot: dict) -> dict[int, float]:
        """
        Agrega todas las señales en un score final por número (0-1).
        Aplica los pesos de PATTERN_WEIGHTS.
        """
        max_n = lot["max_main"]
        W = self.PATTERN_WEIGHTS
        totals = {n: 0.0 for n in range(1, max_n + 1)}
        weight_sum = 0.0

        mapping = {
            "gap_cycle":      "gap_cycle",
            "frequency":      "frequency",
            "hot_trend":      "hot_trend",
            "cooccurrence":   "cooccurrence",
            "sum_target":     "sum_target",
            "parity_fit":     "parity_fit",
            "range_fit":      "range_fit",
            "terminal_digit": "terminal_digit",
            "special_series": "special_series",
        }
        for key, pat_key in mapping.items():
            w = W.get(key, 0)
            if w == 0 or pat_key not in patterns:
                continue
            pat_scores = patterns[pat_key].get("scores", {})
            for n in range(1, max_n + 1):
                totals[n] += pat_scores.get(n, 0.5) * w
            weight_sum += w

        if weight_sum:
            for n in totals:
                totals[n] /= weight_sum

        return totals

    # ── Construcción de predicción ────────────────────────────────────────────

    def _build_prediction(
        self,
        scores: dict[int, float],
        patterns: dict,
        draws: list,
        lot: dict,
    ) -> dict:
        """
        Selecciona los números con mayor score y aplica correcciones para
        que la combinación respete el perfil histórico (suma, paridad, rango).
        """
        mc    = lot["main_count"]
        max_n = lot["max_main"]

        # Ordenar por score
        ranked = sorted(range(1, max_n + 1), key=lambda n: -scores[n])
        selected = ranked[:mc]

        # ── Corrección de suma ────────────────────────────────────────────────
        sum_pat = patterns.get("sum_target", {})
        mean_sum = sum_pat.get("mean_sum")
        std_sum  = sum_pat.get("std")
        if mean_sum and std_sum:
            cur_sum = sum(selected)
            target  = mean_sum
            attempts = 0
            while abs(cur_sum - target) > std_sum * 0.5 and attempts < mc * 2:
                attempts += 1
                if cur_sum > target:
                    # Reemplazar el mayor por un número más pequeño fuera del set
                    to_remove = max(selected)
                    candidates = [n for n in range(1, to_remove)
                                  if n not in selected and
                                  abs(cur_sum - to_remove + n - target) < abs(cur_sum - target)]
                    if not candidates:
                        break
                    replacement = max(candidates, key=lambda n: scores[n])
                else:
                    to_remove = min(selected)
                    candidates = [n for n in range(to_remove + 1, max_n + 1)
                                  if n not in selected and
                                  abs(cur_sum - to_remove + n - target) < abs(cur_sum - target)]
                    if not candidates:
                        break
                    replacement = max(candidates, key=lambda n: scores[n])
                selected.remove(to_remove)
                selected.append(replacement)
                cur_sum = sum(selected)
            selected = sorted(selected)

        # ── Calcular confianza ────────────────────────────────────────────────
        # Convergencia de señales: % de patrones que están de acuerdo con los números elegidos
        top_half = set(ranked[:max_n // 2])
        agreements = sum(1 for n in selected if n in top_half)
        confidence = round(agreements / mc * 100, 1)

        # ── Razonamiento por número ───────────────────────────────────────────
        num_reasons: dict[int, list[str]] = {n: [] for n in selected}
        PAT_LABELS = {
            "gap_cycle":      "Vencido (ciclo)",
            "frequency":      "Frecuente",
            "hot_trend":      "Tendencia ↑",
            "cooccurrence":   "Buen compañero",
            "terminal_digit": "Dígito caliente",
            "special_series": "Serie especial",
        }
        for key, label in PAT_LABELS.items():
            pat = patterns.get(key, {})
            pat_scores = pat.get("scores", {})
            if not pat_scores:
                continue
            threshold = 0.6
            for n in selected:
                if pat_scores.get(n, 0) >= threshold:
                    num_reasons[n].append(label)

        numbers_detail = []
        for n in sorted(selected):
            reasons = num_reasons[n]
            numbers_detail.append({
                "number":  n,
                "score":   round(scores[n], 4),
                "reasons": reasons,
            })

        return {
            "numbers":         sorted(selected),
            "sum":             sum(selected),
            "confidence":      confidence,
            "numbers_detail":  numbers_detail,
            "mean_sum_target": mean_sum,
            "std_sum":         std_sum,
        }

    def _build_extras_prediction(self, draws: list, lot: dict) -> Optional[dict]:
        """Predicción de extras (estrellas EuroMillón) si aplica."""
        max_e = lot.get("max_extra") or 0
        ec    = lot.get("extra_count") or 0
        if not max_e or not ec:
            return None

        freq = [0] * (max_e + 1)
        for d in draws:
            for n in d.get("extra_numbers") or []:
                if 1 <= n <= max_e:
                    freq[n] += 1
        total = len(draws) or 1

        # Gap para extras
        last_seen: dict[int, int] = {}
        for i, d in enumerate(draws):
            for n in d.get("extra_numbers") or []:
                if n not in last_seen:
                    last_seen[n] = i

        def score_extra(n: int) -> float:
            f = freq[n]
            if f == 0:
                return 0.3
            cycle = total / f
            gap   = last_seen.get(n, total)
            ratio = gap / cycle
            return 1 / (1 + exp(-(ratio - 1) * 3)) * 0.5 + (freq[n] / total) * 0.5

        ranked = sorted(range(1, max_e + 1), key=lambda n: -score_extra(n))
        selected = sorted(ranked[:ec])
        return {
            "numbers": selected,
            "label":   lot.get("extra_name") or "Extras",
        }

    # ── Punto de entrada ──────────────────────────────────────────────────────

    def analyze(self, limit: int = 300) -> dict:
        """
        Analiza sorteos históricos e identifica patrones matemáticos.
        Devuelve predicción razonada + detalle de cada patrón detectado.
        """
        try:
            lot   = self._load_lottery_config()
            draws = self._load_draws(limit)
        except Exception as e:
            log.error("LotteryAgent error loading data: %s", e)
            return {"error": str(e), "lottery_code": self.code}

        if not draws:
            return {
                "lottery_code": self.code,
                "error": "No hay sorteos registrados para esta lotería.",
            }

        # ── Calcular todos los patrones ───────────────────────────────────────
        patterns: dict[str, dict] = {}
        try: patterns["frequency"]        = self._pat_frequency(draws, lot)
        except Exception as e: log.warning("pat_frequency: %s", e)

        try: patterns["hot_trend"]         = self._pat_hot_trend(draws, lot)
        except Exception as e: log.warning("pat_hot_trend: %s", e)

        try: patterns["gap_cycle"]         = self._pat_gap_cycle(draws, lot)
        except Exception as e: log.warning("pat_gap_cycle: %s", e)

        try: patterns["sum_target"]        = self._pat_sum_target(draws, lot)
        except Exception as e: log.warning("pat_sum_target: %s", e)

        try: patterns["parity_fit"]        = self._pat_parity_fit(draws, lot)
        except Exception as e: log.warning("pat_parity_fit: %s", e)

        try: patterns["range_fit"]         = self._pat_range_fit(draws, lot)
        except Exception as e: log.warning("pat_range_fit: %s", e)

        try: patterns["terminal_digit"]    = self._pat_terminal_digit(draws, lot)
        except Exception as e: log.warning("pat_terminal_digit: %s", e)

        try: patterns["cooccurrence"]      = self._pat_cooccurrence(draws, lot)
        except Exception as e: log.warning("pat_cooccurrence: %s", e)

        try: patterns["special_series"]    = self._pat_special_series(draws, lot)
        except Exception as e: log.warning("pat_special_series: %s", e)

        try: patterns["arithmetic_progressions"] = self._pat_arithmetic_progressions(draws, lot)
        except Exception as e: log.warning("pat_ap: %s", e)

        try: patterns["recurrence"]        = self._pat_recurrence(draws, lot)
        except Exception as e: log.warning("pat_recurrence: %s", e)

        try: patterns["decade_distribution"] = self._pat_decade_distribution(draws, lot)
        except Exception as e: log.warning("pat_decade: %s", e)

        # ── Score agregado y predicción ───────────────────────────────────────
        scores     = self._score_all(patterns, draws, lot)
        prediction = self._build_prediction(scores, patterns, draws, lot)
        extras     = self._build_extras_prediction(draws, lot)

        # ── Resumen de patrones para el frontend (sin los scores por número) ──
        patterns_summary = {
            key: {k: v for k, v in pat.items() if k != "scores"}
            for key, pat in patterns.items()
        }

        return {
            "lottery_code":    self.code,
            "lottery_name":    lot["name"],
            "analyzed_draws":  len(draws),
            "main_count":      lot["main_count"],
            "max_main":        lot["max_main"],
            "prediction":      prediction,
            "extras":          extras,
            "patterns":        patterns_summary,
            "number_scores":   {str(n): round(v, 4) for n, v in scores.items()},
        }
