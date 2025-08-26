import os
import re
import json
import traceback
from typing import Dict, List, Any
from dotenv import load_dotenv

# Safe import REGEX_MAP
try:
    from utils.patterns import REGEX_MAP  # your field-regex dictionary
except ImportError:
    REGEX_MAP = {}
    print("[WARN] REGEX_MAP not found in utils.patterns")

from utils.table_utils import extract_fields_from_tables
from utils.ocr_utils import (
    convert_pdf_to_images,
    extract_text_from_images,
    extract_text_from_pdf
)
from utils.validators import VALIDATORS  # for quick sanity-check

from openai import AzureOpenAI

load_dotenv()

# ------------------------------------------------------------------ #
# Configuration & Constants
# ------------------------------------------------------------------ #
FIELDS = list(VALIDATORS.keys()) if VALIDATORS else []
AZURE_DEPLOY = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME") or "default-deploy"
AZURE_KEY = os.getenv("AZURE_OPENAI_KEY") or ""
AZURE_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT") or ""
AZURE_VERSION = os.getenv("AZURE_OPENAI_VERSION") or "2024-02-15"

# ------------------------------------------------------------------ #
# Azure OpenAI Client
# ------------------------------------------------------------------ #
client = AzureOpenAI(
    api_key=AZURE_KEY,
    azure_endpoint=AZURE_ENDPOINT,
    api_version=AZURE_VERSION,
)

SEM_PROMPT = (
    "You are an invoice extraction assistant. "
    "Given the raw text below, extract ONLY these fields:\n"
    "Product, Origin, Destination, Shipper, BOL Number, BOL Date, MOT, Ship To\n"
    "Return JSON with those exact keys. Use 'N/A' for missing.\n\n"
    "-----\n{chunk}\n-----"
)

def gpt_extract(raw_text: str) -> Dict[str, str]:
    if not raw_text:
        return {f: "N/A" for f in FIELDS}
    try:
        rsp = client.chat.completions.create(
            model=AZURE_DEPLOY,
            messages=[{"role": "user", "content": SEM_PROMPT.format(chunk=raw_text[:7000])}],
            temperature=0.1
        )
        content = rsp.choices[0].message.content if rsp.choices else "{}"
        return json.loads(content) if content else {f: "N/A" for f in FIELDS}
    except Exception as e:
        print(f"[ERROR] GPT extraction failed: {e}")
        return {f: "N/A" for f in FIELDS}

# ------------------------------------------------------------------ #
# Direct Agent – regex on full PDF text
# ------------------------------------------------------------------ #
def direct_extract(text: str) -> Dict[str, str]:
    out = {f: "N/A" for f in FIELDS}
    if not REGEX_MAP:
        return out
    for field, pat in REGEX_MAP.items():
        m = re.search(pat, text or "", flags=re.I | re.M)
        if m:
            out[field] = m.group(1).strip()
    return out

# ------------------------------------------------------------------ #
# Table Agent – pdf-plumber tables
# ------------------------------------------------------------------ #
def table_extract(pdf_path: str) -> Dict[str, str]:
    try:
        fields, *_ = extract_fields_from_tables(pdf_path)
        return {f: fields.get(f, "N/A") for f in FIELDS}
    except Exception as e:
        print(f"[ERROR] Table extraction failed: {e}")
        return {f: "N/A" for f in FIELDS}

# ------------------------------------------------------------------ #
# Image Agent – OCR every page
# ------------------------------------------------------------------ #
def image_extract(pdf_path: str) -> Dict[str, str]:
    try:
        images, tmp = convert_pdf_to_images(pdf_path, dpi=400)
        text = extract_text_from_images(images)
        return direct_extract(text)
    except Exception as e:
        print(f"[ERROR] Image extraction failed: {e}")
        return {f: "N/A" for f in FIELDS}

# ------------------------------------------------------------------ #
# Orchestrator
# ------------------------------------------------------------------ #
def run_orchestrator(pdf_path: str) -> Dict[str, Any]:
    errors, status = [], []

    try:
        full_text = extract_text_from_pdf(pdf_path)
    except Exception as e:
        full_text = ""
        errors.append(f"PDFTextError: {e}")

    agents_output: Dict[str, Dict[str, str]] = {}

    # 1. Table Agent
    tbl = table_extract(pdf_path)
    agents_output["TableAgent"] = tbl
    got_tbl = [k for k, v in tbl.items() if v and v != "N/A"]
    status.append(f"TableAgent extracted: {', '.join(got_tbl) or 'N/A'}")

    # 2. Direct Agent
    direct = direct_extract(full_text)
    agents_output["DirectAgent"] = direct

    # 3. Image Agent
    img = image_extract(pdf_path)
    agents_output["ImageAgent"] = img
    got_img = [k for k, v in img.items() if v and v != "N/A"]
    status.append(f"ImageAgent extracted: {', '.join(got_img) or 'N/A'}")

    # 4. Semantic Agent
    sem = gpt_extract(full_text)
    agents_output["SemanticAgent"] = sem

    # Combine results
    extracted_data: List[Dict[str, Any]] = []
    for field in FIELDS:
        cands = []
        for agent, values in agents_output.items():
            v = values.get(field, "N/A")
            if v and v != "N/A":
                conf = 0.9 if agent == "SemanticAgent" else 0.85 if agent == "DirectAgent" else 0.82
                cands.append({"agent": agent, "confidence": conf, "value": v})
        cands = sorted(cands, key=lambda x: -x["confidence"])
        picked = cands[0] if cands else {"agent": "N/A", "confidence": 0.0, "value": "N/A"}
        extracted_data.append({
            "Field": field,
            "Value": picked["value"],
            "Agent": picked["agent"],
            "Confidence": picked["confidence"],
            "AllAgents": cands
        })

    return {"extracted_data": extracted_data, "errors": errors, "status": status}

if __name__ == "__main__":
    import sys
    print(json.dumps(run_orchestrator(sys.argv[1]), indent=2))
