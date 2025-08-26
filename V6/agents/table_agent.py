import json
from autogen.agentchat import ConversableAgent
from utils.table_utils import extract_fields_from_tables


def create_table_agent() -> ConversableAgent:
    def reply_func(*args, **kwargs):
        messages = kwargs.get("messages", args[0] if args else [])
        pdf_path = messages[-1]["content"]

        fields, matched, err = extract_fields_from_tables(pdf_path)
        conf = 0.85 if matched else 0.25

        msg = {
            "content": json.dumps(
                {"agent": "TableAgent", "confidence": conf, "fields": fields, "error": err}
            ),
            "name": "TableAgent",
            "role": "assistant",
        }
        return True, msg            # 2-tuple ✔

    ag = ConversableAgent("TableAgent")
    ag.register_reply(lambda *_: True, reply_func)
    return ag
