import os
import json
import nltk
from nltk.corpus import wordnet
from autogen.agentchat import ConversableAgent
import ollama  # ✅ Added

# Ensure NLTK WordNet is downloaded
try:
    _ = wordnet.synsets("test")
except LookupError:
    nltk.download("wordnet")
    nltk.download("omw-1.4")

# ------------------------------
# Synonym lookup (WordNet)
# ------------------------------
def synonyms(term: str) -> list[str]:
    """Return WordNet synonyms for a given term."""
    term_lower = term.lower()
    s = {
        lemma.name().replace("_", " ")
        for syn in wordnet.synsets(term)
        for lemma in syn.lemmas()
        if lemma.name().lower() != term_lower
    }
    return sorted(s)

# ------------------------------
# Local LLM expansion via Ollama
# ------------------------------
def llm_expand(term: str, model: str = "llama3"):
    """Use local Ollama to expand a term with synonyms and explanation."""
    try:
        prompt = f"Explain the term '{term}' and list common synonyms."
        response = ollama.chat(
            model=model,
            messages=[{"role": "user", "content": prompt}]
        )
        return response["message"]["content"]
    except Exception as e:
        return f"Error from Ollama: {e}"

# ------------------------------
# AutoGen reply function
# ------------------------------
def reply_func(recipient, messages=None, **_):
    """AutoGen agent reply to return synonyms and LLM expansion."""
    term = (messages or [{}])[-1].get("content", "").strip()
    payload = {
        "term": term,
        "local_synonyms": synonyms(term),
        "llm_expansion": llm_expand(term)  # ✅ Local Ollama call
    }
    return True, {
        "name": recipient.name,
        "role": "assistant",
        "content": json.dumps(payload)
    }

# ------------------------------
# Factory
# ------------------------------
def create_abbreviation_agent():
    """Factory method to create the AbbreviationAgent."""
    a = ConversableAgent(name="AbbreviationAgent", human_input_mode="NEVER")
    a.register_reply(trigger=lambda *_: True, reply_func=reply_func)
    return a
