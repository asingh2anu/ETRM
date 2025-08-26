import pdfplumber
from typing import Dict, List, Tuple, Optional, Sequence
from utils.patterns import FIELDS, PATTERNS

def _flatten_table(table: Sequence[Sequence[Optional[str]]]) -> str:
    """Flatten table cells into a single string."""
    return "\n".join(" ".join((c or "").strip() for c in row) for row in table)

def extract_fields_from_tables(pdf_path: str) -> Tuple[Dict[str, str], List[str], str]:
    """
    Extracts invoice fields from tables in a PDF.
    Returns:
        fields_dict: {field_name: extracted_value}
        matched_list: list of matched field names
        error_message: error string if any
    """
    all_text = []
    error_message = ""

    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                tables = page.extract_tables() or []
                for tbl in tables:
                    all_text.append(_flatten_table(tbl))
    except Exception as e:
        error_message = f"[ERROR] Could not read tables from '{pdf_path}': {e}"
        print(error_message)
        return {f: "N/A" for f in FIELDS}, [], error_message

    joined = "\n".join(all_text)
    out: Dict[str, str] = {f: "N/A" for f in FIELDS}

    for field, regex in PATTERNS.items():
        m = regex.search(joined)
        if m:
            group_idx = m.lastindex if m.lastindex else 1
            value = (m.group(group_idx) or "").strip()
            out[field] = value

    matched = [f for f, v in out.items() if v != "N/A"]
    return out, matched, error_message
