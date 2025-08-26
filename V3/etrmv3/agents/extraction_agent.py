import os
import json
import logging
from typing import Dict, Any, List
from autogen import ConversableAgent
from agents.text_agent import create_text_agent
from agents.table_agent import create_table_agent
from agents.image_agent import create_image_agent
from utils.ocr_utils import extract_text_with_fallback

# Setup logging
logging.basicConfig(level=logging.DEBUG,
                    format="%(asctime)s [%(levelname)s] %(message)s")


def _merge_results(*outs: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Merge field results from multiple agents by picking the one with highest confidence."""
    merged: Dict[str, Dict[str, Any]] = {}
    for out in outs:
        for field, val in out.items():
            if field not in merged or val.get("score", 0) > merged[field].get("score", 0):
                merged[field] = val
    return merged


class ExtractionAgent:
    def __init__(self):
        logging.debug("[Init] Creating agents...")
        self.text_agent: ConversableAgent = create_text_agent()
        self.table_agent: ConversableAgent = create_table_agent()
        self.image_agent: ConversableAgent = create_image_agent()

    def _parse_response(self, response) -> Dict[str, Dict[str, Any]]:
        """Helper to extract JSON dict from agent response."""
        logging.debug("[_parse_response] Raw response: %s", response)
        try:
            if isinstance(response, dict):
                content = response.get("content", "")
                logging.debug("[_parse_response] Content: %s", content)

                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, dict):
                        return parsed
                    else:
                        logging.warning("[_parse_response] Parsed JSON is not a dict.")
                except json.JSONDecodeError:
                    logging.error("[⚠️ JSON Parse Error] Could not decode content:\n%s", content)
            else:
                logging.warning("[_parse_response] Unexpected response type: %s", type(response))
        except Exception as e:
            logging.error("[⚠️ Unexpected Parse Error] %s", str(e), exc_info=True)

        return {}  # Make sure this always returns a dict, to match the function signature



    def process_invoice(self, pdf_path: str, selected_fields: List[str]) -> Dict[str, Dict[str, Any]]:
        logging.info(f"[ExtractionAgent] 🧾 Processing invoice: {os.path.basename(pdf_path)}")
        logging.info(f"[ExtractionAgent] 🔍 Fields to extract: {selected_fields}")

        if not selected_fields:
            logging.warning("[⚠️ Warning] No fields provided for extraction.")
            return {}

        try:
            plain_text = extract_text_with_fallback(pdf_path)
            logging.debug("[Text Extracted] Length: %d characters", len(plain_text))
        except Exception as e:
            logging.error("[Error extracting text from PDF]", exc_info=True)
            return {}

        if not plain_text.strip():
            logging.warning("[⚠️ Warning] Extracted text is empty!")
            return {}

        text_fields, ocr_fields, table_fields = {}, {}, {}

        # --- Text Agent ---
        try:
            logging.debug("[TextAgent] ⏳ Sending to TextAgent...")
            text_msg = {
                "text": plain_text,
                "fields": selected_fields,
                "mode": "text"
            }
            response = self.text_agent.initiate_chat(
                recipient=self.text_agent,
                messages=[text_msg]
            )

            text_fields = self._parse_response(response)

            # Debug extracted fields
            logging.debug("[TextAgent] Raw fields: %s", json.dumps(text_fields, indent=2))

            logging.info("[TextAgent ✅] Extracted fields: %s", list(text_fields.keys()))
        except Exception as e:
            logging.error("[TextAgent ❌ Error]", exc_info=True)

        # --- Image Agent (OCR) ---
        try:
            logging.debug("[OCRAgent] ⏳ Sending to ImageAgent (OCR)...")
            image_msg = {
                "pdf_path": pdf_path,
                "fields": selected_fields,
                "mode": "ocr"
            }
            response = self.image_agent.initiate_chat(
                recipient=self.image_agent,
                messages=[image_msg]
            )

            ocr_fields = self._parse_response(response)

            # Debug extracted fields
            logging.debug("[OCRAgent] Raw fields: %s", json.dumps(ocr_fields, indent=2))

            logging.info("[OCRAgent ✅] Extracted fields: %s", list(ocr_fields.keys()))
        except Exception as e:
            logging.error("[OCRAgent ❌ Error]", exc_info=True)

        # --- Table Agent ---
        try:
            logging.debug("[TableAgent] ⏳ Sending to TableAgent...")
            table_msg = {
                "pdf_path": pdf_path,
                "fields": selected_fields,
                "mode": "table"
            }
            response = self.table_agent.initiate_chat(
                recipient=self.table_agent,
                messages=[table_msg]
            )

            table_fields = self._parse_response(response)

            # Debug extracted fields
            logging.debug("[TableAgent] Raw fields: %s", json.dumps(table_fields, indent=2))

            logging.info("[TableAgent ✅] Extracted fields: %s", list(table_fields.keys()))
        except Exception as e:
            logging.error("[TableAgent ❌ Error]", exc_info=True)

        # --- Merge Results ---
        logging.debug("[Merge] Merging field results from all agents...")
        merged_result = _merge_results(text_fields, ocr_fields, table_fields)

        logging.info("[Merged ✅] Final fields extracted: %s", list(merged_result.keys()))
        logging.debug("[Merged Result]:\n%s", json.dumps(merged_result, indent=2))

        return merged_result
