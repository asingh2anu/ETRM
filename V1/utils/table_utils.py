# utils/table_utils.py
import pdfplumber
from typing import Dict, List, Tuple
from utils.patterns import FIELDS, PATTERNS

def _flatten_table(table: List[List[str]]) -> str:
    return "\n".join(" ".join((c or "").strip() for c in row) for row in table)

def extract_fields_from_tables(pdf_path: str) -> Tuple[Dict[str, str], List[str]]:
    """
    Return (fields_dict, matched_list)
    """
    all_text = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            tables = page.extract_tables() or []
            for tbl in tables:
                all_text.append(_flatten_table(tbl))

    joined = "\n".join(all_text)

    out: Dict[str, str] = {f: "N/A" for f in FIELDS}
    for field, regex in PATTERNS.items():
        m = regex.search(joined)
        if m:
            out[field] = (m.group(m.lastindex) or "").strip()

    matched = [f for f, v in out.items() if v != "N/A"]
    return out, matched
