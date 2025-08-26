import os
import re
import shutil
from typing import List, Dict, Any, Tuple, Optional
import fitz  # PyMuPDF
import pandas as pd
from sentence_transformers import SentenceTransformer, util

from utils.ocr_utils import extract_text_from_pdf, convert_pdf_to_images, extract_text_from_images
from utils.table_utils import extract_fields_from_tables
from utils.patterns import PATTERNS
from agents.field_agent import FieldAgent
from agents.autocorrection_agent import create_autocorrection_agent
from agents.validation_agent import ValidationAgent

# ------------------- Helper Dictionaries -------------------
ABBREVIATIONS = {
    "qty": "quantity", "amt": "amount", "inv": "invoice", "desc": "description",
    "cust": "customer", "num": "number", "addr": "address", "tel": "telephone",
    "dept": "department", "Pvt": "Private", "Ltd": "Limited", "Co": "Company",
    "Corp": "Corporation", "Intl": "International"
}

ADDRESS_KEYWORDS = ["street", "st.", "road", "rd", "avenue", "ave", "lane",
                    "ln", "blvd", "zip", "postal", "city", "state", "from", "to"]

# ------------------- Helper Functions -------------------
def expand_abbreviation(value: str) -> str:
    tokens = value.split()
    expanded = [ABBREVIATIONS.get(token, token) for token in tokens]
    return ' '.join(expanded)

def merge_multiline_addresses(lines: List[str]) -> List[str]:
    """Merge consecutive lines that look like part of an address block."""
    merged, buffer = [], []
    for line in lines:
        if any(k in line.lower() for k in ADDRESS_KEYWORDS) or re.search(r"\d{5}", line):
            buffer.append(line)
        else:
            if buffer:
                merged.append(" ".join(buffer))
                buffer = []
            merged.append(line)
    if buffer:
        merged.append(" ".join(buffer))
    return merged

# ------------------- Extraction Agent -------------------
class ExtractionAgent:
    def __init__(self, excel_path: str = "ETRM VALIDATION.xlsx", pdf_dir: str = "."):
        self.sbert_model = SentenceTransformer("all-MiniLM-L6-v2")
        self.field_agent = FieldAgent(excel_path=excel_path)
        self.pdf_dir = pdf_dir

    # ----------- Semantic Extraction with Address Boost -----------
    def semantic_extract_sbert(self, text: str, fields: List[str]) -> Dict[str, str]:
        sentences = merge_multiline_addresses(text.split("\n"))
        sentence_embeddings = self.sbert_model.encode(sentences, convert_to_tensor=True)
        out = {f: "N/A" for f in fields}

        for field in fields:
            field_embedding = self.sbert_model.encode(field, convert_to_tensor=True)
            scores = util.cos_sim(field_embedding, sentence_embeddings)[0]

            # Address-aware boost
            if field.lower() in ["origin", "destination", "shippernameaddress", "consigneenameaddress"]:
                for idx, sent in enumerate(sentences):
                    if any(k in sent.lower() for k in ADDRESS_KEYWORDS):
                        scores[idx] += 0.1
                    if any(marker in sent.lower() for marker in ["shipping from", "ship to", "sold to", "consignee", "shipper"]):
                        scores[idx] += 0.15

            best_idx = int(scores.argmax())
            best_text = sentences[best_idx].strip()

            # Avoid headers like "Shipping From:" with no real address
            if len(best_text.split()) <= 3 and ":" in best_text:
                out[field] = "N/A"
            else:
                out[field] = best_text
        return out

    # ----------- Regex + Table + OCR + Coords -----------
    def extract_with_coordinates(self, pdf_path: str) -> List[Dict[str, Any]]:
        doc = fitz.open(pdf_path)
        coords_data = []
        for page_num in range(doc.page_count):
            page = doc.load_page(page_num)
            for block in page.get_text("blocks"):  # type: ignore
                x0, y0, x1, y1, text, *_ = block
                coords_data.append({
                    "page": page_num + 1,
                    "bbox": (x0, y0, x1, y1),
                    "text": text.strip()
                })
        doc.close()
        return coords_data

    def table_extract(self, pdf_path: str, fields: List[str]) -> Tuple[Dict[str, str], List[str], str]:
        try:
            all_fields, matched, err = extract_fields_from_tables(pdf_path)

            # Special case: ProductDetails → get first product line instead of headers
            if "ProductDetails" in all_fields and "Hazmat" in all_fields["ProductDetails"]:
                lines = all_fields["ProductDetails"].split("\n")
                for l in lines:
                    if re.search(r"[A-Z]{2,}\d{2,}", l):  # detect product code like RD99C
                        all_fields["ProductDetails"] = l.strip()
                        break

            filtered = {f: all_fields.get(f, "N/A") for f in fields}
            matched_filtered = [f for f in matched if f in fields]
            return filtered, matched_filtered, err
        except Exception as e:
            return {f: "N/A" for f in fields}, [], f"TableError: {e}"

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

    # ----------- Main Processing -----------
    def process_pdf(self, pdf_path: str, template: str) -> Dict[str, Any]:
        selected_fields = self.field_agent.get_fields(template)
        if not selected_fields:
            raise ValueError(f"No fields found for template {template}")

        text = extract_text_from_pdf(pdf_path)
        errors, status = [], []

        # Agents
        semantic_fields = self.semantic_extract_sbert(text, selected_fields)
        semantic = {"agent": "TextAgent", "confidence": 0.90, "fields": semantic_fields}

        t_fields, t_matched, t_err = self.table_extract(pdf_path, selected_fields)
        if t_err: errors.append(t_err)
        status.append("TableAgent extracted: " + (", ".join(t_matched) if t_matched else "N/A"))
        table = {"agent": "TableAgent", "confidence": 0.88 if t_matched else 0.0, "fields": t_fields}

        i_fields, i_matched, i_err = self.image_ocr_extract(pdf_path, selected_fields)
        if i_err: errors.append(i_err)
        status.append("ImageAgent extracted: " + (", ".join(i_matched) if i_matched else "N/A"))
        image = {"agent": "ImageAgent", "confidence": 0.82 if i_matched else 0.0, "fields": i_fields}

        coords_data = self.extract_with_coordinates(pdf_path)

        # Collect results
        results = [semantic, table, image]
        collected = {f: [] for f in selected_fields}
        for r in results:
            agent = r.get("agent", "Unknown")
            conf = float(r.get("confidence", 0.0))
            for k, v in r.get("fields", {}).items():
                if v and v != "N/A":
                    collected[k].append({"agent": agent, "confidence": conf, "value": v})

        # AutoCorrection
        auto_agent = create_autocorrection_agent()
        rows = []
        for field in selected_fields:
            cands = collected.get(field, [])
            value, agent, conf_val = "N/A", "N/A", 0.0
            if cands:
                # Priority: Regex/TextAgent > TableAgent > ImageAgent
                priority = {"TextAgent": 1, "TableAgent": 2, "ImageAgent": 3}
                cands.sort(key=lambda x: priority.get(x["agent"], 100))
                value = cands[0]["value"]
                agent = cands[0]["agent"]
                conf_val = cands[0]["confidence"]

            abbreviation_expanded = expand_abbreviation(value)

            rows.append({
                "Field": field,
                "Value": value,
                "Agent": agent,
                "Confidence": conf_val,
                "AllAgents": cands,
                "AbbreviationExpanded": abbreviation_expanded,
            })

        # ✅ Run validation
        val_agent = ValidationAgent()
        extracted_map = {r["Field"]: r["Value"] for r in rows}
        validation_results = val_agent.validate(
            os.path.basename(pdf_path),
            {"extracted_data": extracted_map}
        )

        return {
            "pdf": os.path.basename(pdf_path),
            "template": template,
            "selected_fields": selected_fields,
            "extracted_data": rows,
            "status": status,
            "errors": errors,
            "coordinates": coords_data,
            "validation": validation_results
        }

    # ----------- Wrapper for backward compatibility -----------
    def process_invoice(self, pdf_path: str, template: Optional[str] = None) -> Dict[str, Any]:
        return self.process_pdf(pdf_path, template or "default")


    def extract_from_field_agent(self, field_agent_output: dict):
        """
        Takes FieldAgent output JSON directly as input.
        Uses regex + semantic search to extract key-value pairs for fields.
        """
        filename = field_agent_output.get("filename")
        fields = field_agent_output.get("field_data", {}).get("field_list", {}).get("fields", [])

        if not filename or not fields:
            return {"status": "error", "message": "Missing filename or fields in input"}

        # 🔍 Candidate locations for the PDF
        candidate_paths = [
            os.path.join(self.pdf_dir, filename),
            os.path.join(os.getcwd(), filename),
            os.path.abspath(filename)
        ]

        pdf_path = None
        for path in candidate_paths:
            path = os.path.abspath(path)
            if os.path.exists(path):
                pdf_path = path
                break

        if not pdf_path:
            return {"status": "error", "message": f"PDF not found in {candidate_paths}"}

        # 1️⃣ Extract raw text
        text = extract_text_from_pdf(pdf_path)

        # 2️⃣ Semantic extraction
        semantic_fields = self.semantic_extract_sbert(text, fields)

        # 3️⃣ Regex extraction
        regex_fields = {}
        for field in fields:
            regex = PATTERNS.get(field)
            if regex:
                match = regex.search(text)
                if match:
                    group_index = int(match.lastindex) if match.lastindex else 1
                    regex_fields[field] = (match.group(group_index) or "").strip()

        # 4️⃣ Merge results (prefer regex > semantic)
        final_extracted = {}
        for field in fields:
            if field in regex_fields and regex_fields[field]:
                final_extracted[field] = regex_fields[field]
            else:
                final_extracted[field] = semantic_fields.get(field, "N/A")

        return {
            "pdf": filename,
            "template": field_agent_output.get("template"),
            "extracted_data": final_extracted,
            "status": "success"
        }
    