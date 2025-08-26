import json
import re
from autogen.agentchat import ConversableAgent
from utils.ocr_utils import convert_pdf_to_images, extract_text_from_images

_KV = re.compile(r"^\s*([^:\n]{2,60}?)\s*[:\-]\s*(.+)$")

def _kv_pairs(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = _KV.match(line)
        if m:
            k, v = m.groups()
            out[k.strip().rstrip(':')] = v.strip()
    return out

def create_image_agent() -> ConversableAgent:
    def reply_func(*args, **kwargs):
        messages = kwargs.get("messages", args[0] if args else [])
        pdf_path = messages[-1]["content"]

        images, _ = convert_pdf_to_images(pdf_path, dpi=400)  # ✅ fixed
        fields = _kv_pairs(extract_text_from_images(images))  # ✅ fixed
        conf   = 0.83 if fields else 0.20

        msg = {
            "content": json.dumps(
                {"agent": "ImageAgent", "confidence": conf, "fields": fields}
            ),
            "name": "ImageAgent",
            "role": "assistant",
        }
        return True, msg

    agent = ConversableAgent("ImageAgent")
    agent.register_reply(lambda *_: True, reply_func)
    return agent
