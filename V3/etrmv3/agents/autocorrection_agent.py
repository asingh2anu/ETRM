from autogen.agentchat import ConversableAgent
from rapidfuzz import process, fuzz
import json

CANONICAL_FIELDS = [
    "Product", "Origin", "Destination", "Shipper",
    "BOL Number", "BOL Date", "MOT", "Ship To"
]

def correct(term: str, threshold=85):
    """Fuzzy match a field name to canonical field list."""
    norm = " ".join(term.split()).strip()
    if not norm:
        return norm, 0.0
    best, score, _ = process.extractOne(norm, CANONICAL_FIELDS, scorer=fuzz.WRatio)
    return (best, score / 100.0) if score >= threshold else (norm, 0.0)

def reply_func(recipient, messages=None, **_):
    """AutoGen agent reply function to correct a single field name."""
    term = (messages or [{}])[-1].get("content", "")
    fixed, conf = correct(term)
    return True, {
        "name": recipient.name,
        "role": "assistant",
        "content": json.dumps({
            "original": term,
            "corrected": fixed,
            "confidence": round(conf, 2),
            "note": "Fuzzy-matched" if conf else "No high-confidence match"
        })
    }

def create_autocorrection_agent():
    """Factory for AutoCorrectionAgent."""
    agent = ConversableAgent(name="AutoCorrectionAgent", human_input_mode="NEVER")
    agent.register_reply(trigger=lambda *_: True, reply_func=reply_func)
    return agent
