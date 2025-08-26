import os
import json
from dotenv import load_dotenv
from autogen import ConversableAgent
from autogen.oai.client import OpenAIWrapper

# Load environment variables
load_dotenv()

# --------------------------------
# Config
# --------------------------------
USE_OLLAMA: bool = os.getenv("USE_OLLAMA", "false").lower() == "true"
ollama_model: str = os.getenv("OLLAMA_MODEL", "llama3")
openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4")

# --------------------------------
# Agent reply function
# --------------------------------


def reply_func(recipient, messages=None, sender=None, config=None):
    msg = messages[-1] if messages else {}
    text = msg.get("text") or ""
    fields = msg.get("fields") or []

    if not text or not fields:
        return True, {
            "name": recipient.name,
            "role": "assistant",
            "summary": {},
            "content": json.dumps({"error": "Missing text or fields"})
        }

    try:
        # Construct prompt
        prompt = f"""You are an intelligent invoice parser. Extract the following fields from the text:
Fields: {fields}

Text:
{text}

Return a JSON dictionary like:
{{
  "field1": {{"value": "...", "score": 0.95}},
  "field2": {{"value": "...", "score": 0.88}}
}}"""

        rsp = recipient.llm_config["llm_client"].create(
            model=recipient.llm_config["config_list"][0]["model"],
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2
        )

        content = rsp.choices[0].message.content.strip()

        try:
            extracted = json.loads(content)
        except json.JSONDecodeError:
            extracted = {}
            content = json.dumps({
                "error": "Invalid JSON returned by LLM",
                "raw": content
            })

        return True, {
            "name": recipient.name,
            "role": "assistant",
            "summary": extracted,
            "content": content
        }

    except Exception as e:
        return True, {
            "name": recipient.name,
            "role": "assistant",
            "summary": {},
            "content": f"Error during LLM call: {str(e)}"
        }

# --------------------------------
# Factory function to create the agent
# --------------------------------


def create_text_agent():
    print(f"[INFO] ✅ Using Ollama model: {ollama_model}")
    config = {
        "config_list": [
            {
                "model": ollama_model,
                "base_url": "http://localhost:11434/v1",
                "api_key": "NULL",  # Ignored by Ollama
            }
        ],
        "llm_client": None  # autogen resolves this internally
    }

    agent = ConversableAgent(
        name="TextAgent",
        human_input_mode="NEVER",
        llm_config=config,
    )
    agent.register_reply(trigger=lambda *_: True, reply_func=reply_func)
    return agent

   