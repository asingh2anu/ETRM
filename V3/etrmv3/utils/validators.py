import re
from dateutil import parser
from rapidfuzz import process, fuzz

# Header words that indicate non-product fields
HEADER_WORDS = {
    "shipped qty", "volume", "net wt", "gross wt",
    "code :", "erg ", "the property described"
}

def _non_empty(v: str) -> bool:
    return bool(v and v.strip())

def is_product(v: str) -> bool:
    if not _non_empty(v):
        return False
    # Exclude if any header word is present in lowercase form
    return not any(h in v.lower() for h in HEADER_WORDS)

def is_shipper(v: str) -> bool:
    return bool(re.search(r"[A-Za-z]", v)) and len(v.strip()) > 3

def is_bol_number(v: str) -> bool:
    # Matches 6 to 20 chars: uppercase letters, digits, -, _, /
    return bool(re.fullmatch(r"[A-Z0-9\-_/]{6,20}", v or ""))

# Regex for common date formats
DATE_RX = re.compile(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})")
ISO_RX = re.compile(r"(\d{4})[/-](\d{2})[/-](\d{2})")

def normalize_date(v: str) -> str | None:
    v = (v or "").strip()
    if ISO_RX.fullmatch(v):
        return v
    m = DATE_RX.fullmatch(v)
    if not m:
        return None
    d, mn, y = map(int, m.groups())
    y = 2000 + y if y < 100 else y  # Two digit year fix
    try:
        dt = parser.parse(f"{y}-{mn}-{d}")
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return None

def is_date(v: str) -> bool:
    return normalize_date(v) is not None

ALLOWED_MOT = {"ROAD", "RAIL", "SEA", "AIR", "TRUCK", "SHIP", "PLANE", "BARGE", "PIPELINE"}

def normalize_mot(v: str) -> str | None:
    if not v:
        return None
    # Use fuzzy matching to find best allowed mode of transport
    best, score, _ = process.extractOne(v.upper().replace(" ", ""), ALLOWED_MOT, scorer=fuzz.WRatio)
    return best.title() if score >= 80 else None

def is_mot(v: str) -> bool:
    return normalize_mot(v) is not None

def is_location(v: str) -> bool:
    # Consider a location if it contains ',' or USA/CANADA keywords
    return bool(v and ("," in v or "USA" in v.upper() or "CANADA" in v.upper()))

# Validator mapping by field name
VALIDATORS = {
    "Product": is_product,
    "Origin": is_location,
    "Destination": is_location,
    "Shipper": is_shipper,
    "BOL Number": is_bol_number,
    "BOL Date": is_date,
    "MOT": is_mot,
    "Ship To": _non_empty,
}

# Normalizer mapping by field name
NORMALIZERS = {
    "BOL Date": normalize_date,
    "MOT": normalize_mot,
}
