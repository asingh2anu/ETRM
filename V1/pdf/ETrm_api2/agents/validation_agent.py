import json
from autogen.agentchat import ConversableAgent
from utils.validators import VALIDATORS, NORMALIZERS  # <─ our new helpers

def reply_func(recipient, messages=None, **_):
    raw = (messages or [{}])[-1].get("content","{}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        result = {"error":"Payload must be JSON"}
    else:
        result = {}
        for field, checker in VALIDATORS.items():
            v_raw = str(data.get(field,"") or "")
            norm  = NORMALIZERS.get(field, lambda x:x)(v_raw)
            value = norm or v_raw
            ok    = checker(value)
            result[field] = {
                "original": v_raw,
                "cleaned":  value,
                "is_valid": ok,
                "error": "" if ok else "Failed validation"
            }
    return True, {
        "name": recipient.name,
        "role": "assistant",
        "content": json.dumps(result)
    }

def create_validation_agent():
    a = ConversableAgent(name="ValidationAgent", human_input_mode="NEVER")
    a.register_reply(trigger=lambda *_: True, reply_func=reply_func)
    return a
