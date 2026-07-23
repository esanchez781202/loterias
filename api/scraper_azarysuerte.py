"""
Scraper de azarysuerte.es — fuente alternativa a la SELAE.

Estrategia:
  1. Intenta descargar el CSV con historial completo desde el inicio de cada sorteo.
  2. Si el CSV no está disponible, raspa el HTML con las últimas 50 tiradas.
  3. No usa Cloudflare → funciona desde Docker sin problemas de antivirus.

Uso:
    from scraper_azarysuerte import fetch_azarysuerte
    draws = fetch_azarysuerte("euromillon")   # lista de dicts listos para la BD
"""
import re
import logging
import requests
from datetime import datetime
from typing import Optional

try:
    from bs4 import BeautifulSoup
    _BS4 = True
except ImportError:
    _BS4 = False

logger = logging.getLogger(__name__)

BASE = "http://www.azarysuerte.es"

# Rutas CSV a probar para cada lotería (el servidor no usa PHP routing para estos)
CSV_CANDIDATES: dict = {
    "euromillon": [
        f"{BASE}/downloads/Azar_y_Suerte_Hist_Euromillones.csv",
        f"{BASE}/ficheros/Azar_y_Suerte_Hist_Euromillones.csv",
        f"{BASE}/csv/Azar_y_Suerte_Hist_Euromillones.csv",
    ],
    "primitiva": [
        f"{BASE}/downloads/Azar_y_Suerte_Hist_Primitiva.csv",
        f"{BASE}/downloads/Azar_y_Suerte_Hist_LaPrimitiva.csv",
        f"{BASE}/ficheros/Azar_y_Suerte_Hist_Primitiva.csv",
        f"{BASE}/csv/Azar_y_Suerte_Hist_Primitiva.csv",
    ],
    "bonoloto": [
        f"{BASE}/downloads/Azar_y_Suerte_Hist_Bonoloto.csv",
        f"{BASE}/ficheros/Azar_y_Suerte_Hist_Bonoloto.csv",
        f"{BASE}/csv/Azar_y_Suerte_Hist_Bonoloto.csv",
    ],
    "gordo": [
        f"{BASE}/downloads/Azar_y_Suerte_Hist_ElGordo.csv",
        f"{BASE}/downloads/Azar_y_Suerte_Hist_GordoPrimitiva.csv",
        f"{BASE}/ficheros/Azar_y_Suerte_Hist_ElGordo.csv",
        f"{BASE}/csv/Azar_y_Suerte_Hist_ElGordo.csv",
    ],
}

# Páginas HTML con los últimos 50 sorteos
HTML_PAGES: dict = {
    "euromillon": f"{BASE}/HistoricoEM.php",
    "primitiva":  f"{BASE}/HistoricoLP.php",
    "bonoloto":   f"{BASE}/HistoricoBN.php",
    "gordo":      f"{BASE}/HistoricoEG.php",
}

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-ES,es;q=0.9",
}


# ─────────────────────────────────────────────────────────────────────────────
# Utilidades
# ─────────────────────────────────────────────────────────────────────────────

def _get(url: str, timeout: int = 30) -> Optional[requests.Response]:
    try:
        r = requests.get(url, headers=_HEADERS, timeout=timeout)
        r.raise_for_status()
        return r
    except Exception as e:
        logger.debug(f"    GET {url} → {e}")
        return None


def _parse_date_str(s: str):
    s = s.strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def _is_html(text: str) -> bool:
    return text.strip().startswith("<")


# ─────────────────────────────────────────────────────────────────────────────
# Parsers CSV
# ─────────────────────────────────────────────────────────────────────────────

def _parse_csv_euromillon(text: str) -> list:
    """
    Formato esperado (separador ; o ,):
        DD/MM/YYYY;N1;N2;N3;N4;N5;E1;E2
    """
    draws = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or not line[0].isdigit():
            continue
        parts = re.split(r'[;,\t]+', line)
        if len(parts) < 7:
            continue
        try:
            d = _parse_date_str(parts[0])
            if not d:
                continue
            nums   = sorted(int(x) for x in parts[1:6])
            extras = sorted(int(x) for x in parts[6:8])
            if not (all(1 <= n <= 50 for n in nums) and
                    all(1 <= e <= 12 for e in extras)):
                continue
            draws.append({
                "draw_date":      d,
                "numbers":        nums,
                "extra_numbers":  extras,
                "complementario": None,
                "reintegro":      None,
                "clave":          None,
            })
        except (ValueError, IndexError):
            continue
    return draws


def _parse_csv_6num(text: str, max_main: int = 49) -> list:
    """Primitiva y Bonoloto: 6 números + complementario + reintegro."""
    draws = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or not line[0].isdigit():
            continue
        parts = re.split(r'[;,\t]+', line)
        if len(parts) < 7:
            continue
        try:
            d = _parse_date_str(parts[0])
            if not d:
                continue
            nums = sorted(int(x) for x in parts[1:7])
            comp = int(parts[7]) if len(parts) > 7 and parts[7].strip().isdigit() else None
            rein = int(parts[8]) if len(parts) > 8 and parts[8].strip().isdigit() else None
            if not all(1 <= n <= max_main for n in nums):
                continue
            draws.append({
                "draw_date":      d,
                "numbers":        nums,
                "extra_numbers":  None,
                "complementario": comp,
                "reintegro":      rein,
                "clave":          None,
            })
        except (ValueError, IndexError):
            continue
    return draws


def _parse_csv_gordo(text: str) -> list:
    """El Gordo: 5/54 + clave."""
    draws = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or not line[0].isdigit():
            continue
        parts = re.split(r'[;,\t]+', line)
        if len(parts) < 6:
            continue
        try:
            d = _parse_date_str(parts[0])
            if not d:
                continue
            nums  = sorted(int(x) for x in parts[1:6])
            clave = int(parts[6]) if len(parts) > 6 and parts[6].strip().isdigit() else None
            if not all(1 <= n <= 54 for n in nums):
                continue
            draws.append({
                "draw_date":      d,
                "numbers":        nums,
                "extra_numbers":  None,
                "complementario": None,
                "reintegro":      None,
                "clave":          clave,
            })
        except (ValueError, IndexError):
            continue
    return draws


# ─────────────────────────────────────────────────────────────────────────────
# Parsers HTML
# ─────────────────────────────────────────────────────────────────────────────

_DATE_RE = re.compile(r'(?:Sorteo del \w+ d[ií]a\s+|)(\d{2}/\d{2}/\d{4})', re.I)


def _parse_html_euromillon(html: str) -> list:
    """
    HistoricoEM.php: bloques con fecha + 7 números (5 principales + 2 estrellas).
    """
    draws = []

    if _BS4:
        soup = BeautifulSoup(html, "lxml")
        # azarysuerte muestra cada sorteo dentro de un contenedor
        # Buscar todas las cadenas de texto que contienen la fecha del sorteo
        for tag in soup.find_all(string=_DATE_RE):
            m = _DATE_RE.search(str(tag))
            if not m:
                continue
            d = _parse_date_str(m.group(1))
            if not d:
                continue
            # Subir al contenedor padre y buscar los números ahí
            block = tag.find_parent() or tag
            # Expandir hacia arriba si el bloque es muy pequeño
            for _ in range(3):
                p = block.find_parent()
                if p and len(p.get_text()) > len(block.get_text()):
                    block = p
                else:
                    break
            text_block = block.get_text(" ")
            # Extraer todos los números de 1-2 dígitos
            raw_nums = [int(x) for x in re.findall(r'\b(\d{1,2})\b', text_block)]
            mains  = [n for n in raw_nums if 1 <= n <= 50]
            stars  = [n for n in raw_nums if 1 <= n <= 12]
            if len(mains) >= 5 and len(stars) >= 2:
                draws.append({
                    "draw_date":      d,
                    "numbers":        sorted(mains[:5]),
                    "extra_numbers":  sorted(stars[:2]),
                    "complementario": None,
                    "reintegro":      None,
                    "clave":          None,
                })
    else:
        # Fallback sin BS4
        lines = html.splitlines()
        n7 = re.compile(
            r'^\s*(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})'
            r'\s+(\d{1,2})\s+(\d{1,2})\s*$'
        )
        for i, line in enumerate(lines):
            m = _DATE_RE.search(line)
            if not m:
                continue
            d = _parse_date_str(m.group(1))
            for j in range(i + 1, min(i + 8, len(lines))):
                nm = n7.match(lines[j])
                if nm:
                    all7 = [int(nm.group(k)) for k in range(1, 8)]
                    draws.append({
                        "draw_date":      d,
                        "numbers":        sorted(all7[:5]),
                        "extra_numbers":  sorted(all7[5:]),
                        "complementario": None,
                        "reintegro":      None,
                        "clave":          None,
                    })
                    break

    return draws


def _parse_html_6num(html: str, max_main: int = 49) -> list:
    """HistoricoLP.php / HistoricoBN.php: fecha + 6 nums + C + R."""
    draws = []

    if _BS4:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup.find_all(string=_DATE_RE):
            m = _DATE_RE.search(str(tag))
            if not m:
                continue
            d = _parse_date_str(m.group(1))
            if not d:
                continue
            block = tag.find_parent() or tag
            for _ in range(3):
                p = block.find_parent()
                if p and len(p.get_text()) > len(block.get_text()):
                    block = p
                else:
                    break
            text_block = block.get_text(" ")
            raw_nums = [int(x) for x in re.findall(r'\b(\d{1,2})\b', text_block)
                        if 1 <= int(x) <= max_main]
            comp_m = re.search(r'C(?:ompl?\w*)?\s*(\d{1,2})', text_block, re.I)
            rein_m = re.search(r'R(?:eint?\w*)?\s*(\d{1,2})', text_block, re.I)
            if len(raw_nums) >= 6:
                draws.append({
                    "draw_date":      d,
                    "numbers":        sorted(raw_nums[:6]),
                    "extra_numbers":  None,
                    "complementario": int(comp_m.group(1)) if comp_m else None,
                    "reintegro":      int(rein_m.group(1)) if rein_m else None,
                    "clave":          None,
                })
    else:
        lines = html.splitlines()
        n6 = re.compile(
            r'^\s*(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})'
            r'\s+(\d{1,2})\s*$'
        )
        for i, line in enumerate(lines):
            m = _DATE_RE.search(line)
            if not m:
                continue
            d   = _parse_date_str(m.group(1))
            nums = comp = rein = None
            for j in range(i + 1, min(i + 10, len(lines))):
                if not nums:
                    nm = n6.match(lines[j])
                    if nm:
                        nums = sorted(int(nm.group(k)) for k in range(1, 7))
                cm = re.search(r'C\s+(\d{1,2})', lines[j])
                rm = re.search(r'R\s+(\d{1,2})', lines[j])
                if cm and not comp:
                    comp = int(cm.group(1))
                if rm and not rein:
                    rein = int(rm.group(1))
            if d and nums:
                draws.append({
                    "draw_date":      d,
                    "numbers":        nums,
                    "extra_numbers":  None,
                    "complementario": comp,
                    "reintegro":      rein,
                    "clave":          None,
                })

    return draws


def _parse_html_gordo(html: str) -> list:
    """HistoricoEG.php: fecha + 5 nums + clave."""
    draws = []

    if _BS4:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup.find_all(string=_DATE_RE):
            m = _DATE_RE.search(str(tag))
            if not m:
                continue
            d = _parse_date_str(m.group(1))
            if not d:
                continue
            block = tag.find_parent() or tag
            for _ in range(3):
                p = block.find_parent()
                if p and len(p.get_text()) > len(block.get_text()):
                    block = p
                else:
                    break
            text_block = block.get_text(" ")
            raw_nums = [int(x) for x in re.findall(r'\b(\d{1,2})\b', text_block)
                        if 1 <= int(x) <= 54]
            clave_m = re.search(
                r'(?:C/R|Clave|Reintegro|Num\.?\s*Clave)\s*(\d{1,2})',
                text_block, re.I
            )
            if len(raw_nums) >= 5:
                draws.append({
                    "draw_date":      d,
                    "numbers":        sorted(raw_nums[:5]),
                    "extra_numbers":  None,
                    "complementario": None,
                    "reintegro":      None,
                    "clave":          int(clave_m.group(1)) if clave_m else None,
                })
    else:
        lines = html.splitlines()
        n5 = re.compile(
            r'^\s*(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s*$'
        )
        for i, line in enumerate(lines):
            m = _DATE_RE.search(line)
            if not m:
                continue
            d = _parse_date_str(m.group(1))
            for j in range(i + 1, min(i + 8, len(lines))):
                nm = n5.match(lines[j])
                if nm:
                    nums  = sorted(int(nm.group(k)) for k in range(1, 6))
                    clave = None
                    for k in range(j + 1, min(j + 4, len(lines))):
                        cm = re.search(r'(?:C/R|Clave)\s*(\d)', lines[k], re.I)
                        if cm:
                            clave = int(cm.group(1))
                            break
                    draws.append({
                        "draw_date":      d,
                        "numbers":        nums,
                        "extra_numbers":  None,
                        "complementario": None,
                        "reintegro":      None,
                        "clave":          clave,
                    })
                    break

    return draws


# ─────────────────────────────────────────────────────────────────────────────
# Interfaz pública
# ─────────────────────────────────────────────────────────────────────────────

_CSV_PARSERS = {
    "euromillon": _parse_csv_euromillon,
    "primitiva":  _parse_csv_6num,
    "bonoloto":   _parse_csv_6num,
    "gordo":      _parse_csv_gordo,
}

_HTML_PARSERS = {
    "euromillon": _parse_html_euromillon,
    "primitiva":  _parse_html_6num,
    "bonoloto":   _parse_html_6num,
    "gordo":      _parse_html_gordo,
}


def fetch_azarysuerte(lottery_code: str) -> list:
    """
    Intenta obtener sorteos de azarysuerte.es para la lotería indicada.
    Retorna lista de dicts listos para insertar en BD, o [] si falla todo.
    Campos: draw_date, numbers, extra_numbers, complementario, reintegro, clave
    """
    csv_parser  = _CSV_PARSERS.get(lottery_code)
    html_parser = _HTML_PARSERS.get(lottery_code)

    if not csv_parser:
        logger.warning(f"  azarysuerte: lotería no soportada: {lottery_code}")
        return []

    # 1. Intentar CSV (historial completo)
    for csv_url in CSV_CANDIDATES.get(lottery_code, []):
        logger.info(f"  azarysuerte CSV: {csv_url}")
        r = _get(csv_url)
        if r is None:
            continue
        if _is_html(r.text):
            logger.debug("    → devuelve HTML (ruta PHP incorrecta)")
            continue
        draws = csv_parser(r.text)
        if draws:
            logger.info(f"    → {len(draws)} sorteos vía CSV")
            return draws
        logger.debug("    → CSV vacío o sin parsear")

    # 2. Intentar HTML (últimas ~50 tiradas)
    html_url = HTML_PAGES.get(lottery_code)
    if html_url and html_parser:
        logger.info(f"  azarysuerte HTML: {html_url}")
        r = _get(html_url)
        if r:
            draws = html_parser(r.text)
            if draws:
                logger.info(f"    → {len(draws)} sorteos vía HTML scraping")
                return draws
            logger.info("    → HTML sin datos parseables")

    logger.info(f"  azarysuerte: sin datos para {lottery_code}")
    return []
