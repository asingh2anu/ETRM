import os
import re
import shutil
import json
from typing import List, Dict, Any, Tuple
from dotenv import load_dotenv
from openai import AzureOpenAI
from sentence_transformers import SentenceTransformer, util  # SBERT fallback
from utils.ocr_utils import extract_text_from_pdf, convert_pdf_to_images, extract_text_from_images
from utils.table_utils import extract_fields_from_tables
from utils.patterns import PATTERNS
from utils.validators import VALIDATORS, NORMALIZERS
from agents.autocorrection_agent import create_autocorrection_agent  # NEW
from agents.autocorrection_agent import correct  # import the direct function
# Load .env file
load_dotenv()

class ExtractionAgent:
    def __init__(self):
        self.sbert_model = SentenceTransformer("all-MiniLM-L6-v2")

        # Azure OpenAI credentials
        self.azure_api_key = os.getenv("AZURE_OPENAI_KEY")
        self.azure_endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
        self.azure_deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME")
        self.azure_version = os.getenv("AZURE_OPENAI_VERSION")

    # --- Direct Agent ---
    def direct_extract(self, text: str, fields: List[str]) -> Dict[str, str]:
        out = {f: "N/A" for f in fields}
        for field in fields:
            regex = PATTERNS.get(field)
            if regex:
                m = regex.search(text)
                if m:
                    group_index = int(m.lastindex) if m.lastindex is not None else 1
                    out[field] = (m.group(group_index) or "").strip()
        return out

    # --- Semantic Agent (Azure + SBERT fallback) ---
    def semantic_extract(self, text: str, fields: List[str]) -> Tuple[Dict[str, str], str]:
        result = {f: "N/A" for f in fields}

        if not (self.azure_api_key and self.azure_endpoint and self.azure_version and self.azure_deployment):
            return self.semantic_extract_sbert(text, fields), "Azure not configured"

        try:
            client = AzureOpenAI(
                api_key=self.azure_api_key,
                api_version=self.azure_version,
                azure_endpoint=self.azure_endpoint
            )

            prompt = (
                "Extract ONLY these fields. Return each as 'Field: Value'.\n"
                f"{', '.join(fields)}\n\nDOCUMENT:\n{text}"
            )

            rsp = client.chat.completions.create(
                model=self.azure_deployment,
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
            )

            raw = ""
            if rsp and rsp.choices:
                content = getattr(rsp.choices[0].message, "content", None)
                if content:
                    raw = content

            if not raw:
                return self.semantic_extract_sbert(text, fields), "Azure returned empty"

            for line in raw.splitlines():
                parts = line.split(":", 1)
                if len(parts) == 2:
                    k, v = parts[0].strip(), parts[1].strip()
                    for fld in fields:
                        if k.lower() == fld.lower():
                            result[fld] = v or "N/A"

        except Exception as e:
            return self.semantic_extract_sbert(text, fields), f"SemanticAgent Azure error: {e}"

        return result, ""

    # --- SBERT fallback ---
    def semantic_extract_sbert(self, text: str, fields: List[str]) -> Dict[str, str]:
        sentences = text.split("\n")
        sentence_embeddings = self.sbert_model.encode(sentences, convert_to_tensor=True)
        out = {f: "N/A" for f in fields}

        for field in fields:
            field_embedding = self.sbert_model.encode(field, convert_to_tensor=True)
            scores = util.cos_sim(field_embedding, sentence_embeddings)[0]
            best_idx = int(scores.argmax())
            out[field] = sentences[best_idx].strip()

        return out

    # --- Table Agent ---
    def table_extract(self, pdf_path: str, fields: List[str]) -> Tuple[Dict[str, str], List[str], str]:
        try:
            all_fields, matched = extract_fields_from_tables(pdf_path)
            filtered = {f: all_fields.get(f, "N/A") for f in fields}
            matched_filtered = [f for f in matched if f in fields]
            return filtered, matched_filtered, ""
        except Exception as e:
            return {f: "N/A" for f in fields}, [], f"TableError: {e}"

    # --- Image OCR Agent ---
    def image_ocr_extract(self, pdf_path: str, fields: List[str]) -> Tuple[Dict[str, str], List[str], str]:
        images, tmp = convert_pdf_to_images(pdf_path, dpi=400)
        try:
            text = extract_text_from_images(images)
        finally:
            for im in images:
                try:
                    im.close()
                except Exception:
                    pass
            shutil.rmtree(tmp, ignore_errors=True)

        out = {f: "N/A" for f in fields}
        matched = []
        try:
            for field in fields:
                regex = PATTERNS.get(field)
                if regex:
                    m = regex.search(text)
                    if m:
                        group_index = int(m.lastindex) if m.lastindex is not None else 1
                        out[field] = (m.group(group_index) or "").strip()
                        matched.append(field)
            return out, matched, ""
        except Exception as e:
            return {f: "N/A" for f in fields}, [], f"OCR_Error: {e}"

    # --- Merge candidates ---
    def collect_all(self, results: List[Dict[str, Any]], fields: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        collected = {f: [] for f in fields}
        for r in results:
            agent = r.get("agent", "Unknown")
            conf = float(r.get("confidence", 0.0))
            for k, v in r.get("fields", {}).items():
                if v and v != "N/A":
                    collected[k].append({"agent": agent, "confidence": conf, "value": v})
        return collected

    def choose_best_value(self, field: str, candidates: List[Dict[str, Any]]) -> Tuple[str, str, float]:
        validator = VALIDATORS.get(field, lambda v: bool(v and v.strip()))
        normalizer = NORMALIZERS.get(field)
        valids = []
        for c in candidates:
            v = c["value"]
            if validator(v):
                if normalizer:
                    nv = normalizer(v)
                    if nv:
                        v = nv
                valids.append((v, c["agent"], c["confidence"]))
        if valids:
            priority = {"SemanticAgent": 1, "TableAgent": 2, "ImageAgent": 3, "DirectAgent": 4}
            valids.sort(key=lambda x: priority.get(x[1], 100))
            v, ag, cf = valids[0]
            return v, ag, cf
        return "N/A", "N/A", 0.0

    # --- Main Process Invoice ---
    def process_invoice(self, pdf_path: str, selected_fields: List[str]) -> Dict[str, Any]:
        if not selected_fields:
            raise ValueError("No selected fields provided for extraction.")

        text = extract_text_from_pdf(pdf_path)
        errors, status = [], []

        # 1️⃣ Direct Agent
        direct = {"agent": "DirectAgent", "confidence": 0.85,
                  "fields": self.direct_extract(text, selected_fields)}

        # 2️⃣ Semantic Agent
        s_fields, s_err = self.semantic_extract(text, selected_fields)
        if s_err:
            errors.append(f"SemanticAgent: {s_err}")
        semantic = {"agent": "SemanticAgent", "confidence": 0.90, "fields": s_fields}

        # 3️⃣ Table Agent
        t_fields, t_matched, t_err = self.table_extract(pdf_path, selected_fields)
        if t_err:
            errors.append(t_err)
        status.append("TableAgent extracted: " + (", ".join(t_matched) if t_matched else "N/A"))
        table = {"agent": "TableAgent", "confidence": 0.88 if t_matched else 0.0, "fields": t_fields}

        # 4️⃣ Image OCR Agent
        i_fields, i_matched, i_err = self.image_ocr_extract(pdf_path, selected_fields)
        if i_err:
            errors.append(i_err)
        status.append("ImageAgent extracted: " + (", ".join(i_matched) if i_matched else "N/A"))
        image = {"agent": "ImageAgent", "confidence": 0.82 if i_matched else 0.0, "fields": i_fields}

        # Merge all agent results
        collected = self.collect_all([direct, semantic, table, image], selected_fields)

        # Init AutoCorrection agent
        auto_agent = create_autocorrection_agent()

        rows = []
        for field in selected_fields:
            # Auto-correct field name directly without AutoGen messaging
            corrected_field, conf = correct(field)
            note = "Fuzzy-matched" if conf else "No high-confidence match"

            cands = collected.get(field, [])
            value, agent, conf_val = self.choose_best_value(field, cands)

            rows.append({
                "Field": corrected_field,
                "OriginalField": field,
                "Value": value,
                "Agent": agent,
                "Confidence": conf_val,
                "AllAgents": cands,
                "AutoCorrectionConfidence": conf,
                "Note": note
            })

        return {
            "pdf": os.path.basename(pdf_path),
            "selected_fields": selected_fields,
            "extracted_data": rows,
            "status": status,
            "errors": errors
        }
