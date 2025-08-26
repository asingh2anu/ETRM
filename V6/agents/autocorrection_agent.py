from autogen.agentchat import ConversableAgent
from rapidfuzz import process, fuzz
import json
import os
import re
from datetime import datetime
from typing import Optional

# -----------------------------
# Knowledge Base (JSON storage)
# -----------------------------
KB_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "autocorrect_kb.json")

def load_kb() -> dict:
    """Load feedback KB from disk."""
    if os.path.exists(KB_FILE):
        try:
            with open(KB_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"fields": {}, "values": {}}
    return {"fields": {}, "values": {}}

def save_kb(kb: dict):
    """Persist feedback KB."""
    with open(KB_FILE, "w", encoding="utf-8") as f:
        json.dump(kb, f, indent=2)

# Initialize KB in memory
CORRECTION_KB = load_kb()

# -----------------------------
# Canonical Field List
# -----------------------------
CANONICAL_FIELDS = [
    "Product", "Origin", "Destination", "Shipper",
    "BOL Number", "BOL Date", "MOT", "Ship To"
]

# Optionally maintain known values per field if you use fuzzy value correction
KNOWN_VALUES = {
    # "Origin": ["Houston, TX", "Dallas, TX"],
    # "Destination": [...],
    # Keep empty unless you truly want fuzzy value matching.
}

# -----------------------------
# Core correction logic
# -----------------------------
def correct_field(term: str, threshold=85):
    """Correct field names using KB first, then fuzzy match."""
    norm = " ".join(term.split()).strip()
    if not norm:
        return norm, 0.0, "Empty field"

    # 1️⃣ KB lookup
    if norm in CORRECTION_KB.get("fields", {}):
        kb_entry = CORRECTION_KB["fields"][norm]
        return kb_entry["corrected"], 1.0, "Matched from KB (field)"

    # 2️⃣ Fuzzy match
    best, score, _ = process.extractOne(norm, CANONICAL_FIELDS, scorer=fuzz.WRatio)
    if score >= threshold:
        return best, score / 100.0, "Fuzzy-matched"
    return norm, 0.0, "No high-confidence match"

def correct_value(field: str, value: str, threshold=85):
    """
    Correct field values using KB first, then fuzzy match against known values.

    🚧 Guardrail for product fields:
      - If field name contains 'product' (e.g., ProductName/Product/ProductDetails),
        DO NOT map or fuzzy-correct here. Return the trimmed value unchanged.
        Product normalization (e.g., keeping RD99C as code, skipping header text)
        is handled in utils.autocorrection.autocorrect_field("ProductName", ...).
    """
    norm_val = " ".join(str(value).split()).strip()
    if not norm_val:
        return norm_val, 0.0, "Empty value"

    # 🔒 Hard bypass for product-like fields
    if re.search(r"product", (field or ""), flags=re.I):
        return norm_val, 1.0, "Bypassed correction for Product*"

    # 1️⃣ KB lookup
    field_kb = CORRECTION_KB.get("values", {}).get(field, {})
    if norm_val in field_kb:
        kb_entry = field_kb[norm_val]
        return kb_entry["corrected"], 1.0, f"Matched from KB (value of {field})"

    # 2️⃣ Fuzzy match against KNOWN_VALUES (not KB) for that field (optional)
    candidates = KNOWN_VALUES.get(field, [])
    if candidates:
        best = process.extractOne(norm_val, candidates, scorer=fuzz.WRatio)
        if best and best[1] >= threshold:
            return best[0], best[1] / 100.0, f"Fuzzy-matched value for {field}"

    return norm_val, 0.0, "No high-confidence match"

def update_kb_field(original: str, corrected: str, confidence: float):
    """Update KB with new confirmed field correction."""
    CORRECTION_KB.setdefault("fields", {})
    CORRECTION_KB["fields"][original] = {"corrected": corrected, "confidence": confidence}
    save_kb(CORRECTION_KB)

def update_kb_value(field: str, original: str, corrected: str, confidence: float):
    """Update KB with new confirmed value correction under the right field."""
    CORRECTION_KB.setdefault("values", {})
    CORRECTION_KB["values"].setdefault(field, {})
    CORRECTION_KB["values"][field][original] = {"corrected": corrected, "confidence": confidence}
    save_kb(CORRECTION_KB)

# -----------------------------
# AutoGen agent reply function
# -----------------------------
def reply_func(recipient, messages=None, **_):
    """AutoGen agent reply function to correct a field or value."""
    msg = (messages or [{}])[-1]
    msg_type = msg.get("type", "field")   # "field" or "value"
    term = msg.get("content", "")
    field = msg.get("field", "")

    if msg_type == "field":
        fixed, conf, note = correct_field(term)
        result = {
            "original": term,
            "corrected": fixed,
            "confidence": round(conf, 2),
            "type": "field",
            "note": note
        }
    else:  # value correction
        fixed, conf, note = correct_value(field, term)
        result = {
            "original": term,
            "corrected": fixed,
            "confidence": round(conf, 2),
            "type": "value",
            "field": field,
            "note": note
        }

    return True, {
        "name": recipient.name,
        "role": "assistant",
        "content": json.dumps(result)
    }

def create_autocorrection_agent():
    """Factory for AutoCorrectionAgent."""
    agent = ConversableAgent(name="AutoCorrectionAgent", human_input_mode="NEVER")
    agent.register_reply(trigger=lambda *_: True, reply_func=reply_func)
    return agent

def update_kb(item_type: str, original: str, corrected: str, confidence: float, field: Optional[str] = None):
    """
    Generic KB updater.
    item_type = "field" or "value"
    """
    if item_type == "field":
        update_kb_field(original, corrected, confidence)
    elif item_type == "value":
        if not field:
            raise ValueError("Field name must be provided when updating a value correction.")
        update_kb_value(field, original, corrected, confidence)
    else:
        raise ValueError(f"Unknown type {item_type}. Must be 'field' or 'value'.")

def normalize_value(field: str, value: str) -> str:
    """Rule-based normalization for common field types"""
    if not value:
        return value

    if field.lower() in ["loaddate", "bol date"]:
        for fmt in ("%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue

    if field.lower() in ["origin", "destination", "ship to"]:
        return re.sub(r"\s+", " ", value).strip().replace(" ,", ",")

    # Intentionally no normalization here for Product*; handled elsewhere.
    return value
