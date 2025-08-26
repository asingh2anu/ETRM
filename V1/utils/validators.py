# utils/validators.py
import re
from dateutil import parser

HEADER_WORDS = {"shipped qty", "volume", "net wt", "gross wt", "code :", "erg "}

def _non_empty(v: str) -> bool:
    return bool(v and v.strip())

def is_product(v: str):
    if not _non_empty(v): return False
    low = v.lower()
    if any(h in low for h in HEADER_WORDS):
        return False
    return bool(re.search(r"[A-Za-z]", v))

def is_shipper(v: str):
    return bool(re.search(r"[A-Za-z]", v)) and len(v.strip()) > 3

def is_bol_number(v: str):
    return bool(re.fullmatch(r"[A-Z0-9\-_/]{6,20}", v or ""))

def normalize_date(v: str):
    try:
        dt = parser.parse(v.strip(), fuzzy=True)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return None

def is_date(v: str):
    return normalize_date(v) is not None

def is_location(v: str):
    return bool(v and ("," in v or "USA" in v.upper() or "CANADA" in v.upper()))

def is_mot(v: str):
    return v and v.upper().strip(".") in {"RAILCAR", "TRUCK", "PIPELINE", "BARGE", "VESSEL", "RR", "RAIL"}

VALIDATORS = {
    "Product":      is_product,
    "Origin":       is_location,
    "Destination":  is_location,
    "Shipper":      is_shipper,
    "BOL Number":   is_bol_number,
    "BOL Date":     is_date,
    "MOT":          is_mot,
    "Ship To":      _non_empty,
}

NORMALIZERS = {
    "BOL Date": normalize_date
}
