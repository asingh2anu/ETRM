# --- Add near top of utils/autocorrection.py ---
import re
from datetime import datetime

PRODUCT_MAPPING = {
    # keep if you use elsewhere; mapping is NOT applied to ProductName
    "RD99": "Renewable Diesel",
    "RD100": "Renewable Diesel 100",
    "ULSD": "Ultra Low Sulfur Diesel",
    "JET A": "Jet Fuel A",
}

HEADER_TOKENS = {"hazmat","id","product","shipped","qty","volume","net","wt","gross","weight"}

def _looks_like_table_header(s: str) -> bool:
    tokens = re.findall(r"[A-Za-z]+", (s or "").lower())
    return sum(t in HEADER_TOKENS for t in tokens) >= 4

def _has_alphanumeric_code(s: str) -> bool:
    return bool(re.search(r"[A-Za-z]+\\d+[A-Za-z]*", s or ""))

def autocorrect_product(product_str: str, *, field_name: str = "") -> str:
    if not product_str:
        return ""
    s = str(product_str).strip()

    # Skip typical table headers
    if _looks_like_table_header(s):
        return s

    # If it looks like a product code (RD99C, ULSD15), preserve it (normalized to upper)
    if _has_alphanumeric_code(s):
        return s.upper()

    # Fix only obvious typos when no code present
    s = re.sub(r"\\bdise+el\\b", "diesel", s, flags=re.I)

    # Do NOT translate codes to marketing names for ProductName
    upper = s.upper()
    if field_name.lower() not in {"productname","product","product_name"} and upper in PRODUCT_MAPPING:
        return PRODUCT_MAPPING[upper]

    return s

def autocorrect_field(field_name: str, value: str) -> str:
    if not value:
        return ""
    fname = (field_name or "").strip().lower()

    if "product" in fname:
        return autocorrect_product(value, field_name=fname)

    # keep your existing logic for dates/PO/etc if needed
    return str(value).strip()
