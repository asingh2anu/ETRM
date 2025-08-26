# main.py
from __future__ import annotations

import os
import re
import json
import uuid
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Union, Literal

import fitz  # PyMuPDF
import pandas as pd
from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from rapidfuzz import fuzz, process

# --- Your agents & utils (expected in your repo) ---
from agents.extraction_agent import ExtractionAgent
from agents.validation_agent import ValidationAgent
from agents.autocorrection_agent import (
    create_autocorrection_agent,
    update_kb_field,
    update_kb_value,
)
from agents.abbreviation_agent import create_abbreviation_agent
from agents.feedback_agent import FeedbackAgent
from agents.rca_agent import RCAAgent
from agents.chroma_store import ChromaStore

from utils.excel_utils import export_run_to_excel

# optional: if you have this helper, we'll use it
try:
    from utils.autocorrection import autocorrect_field
except Exception:
    def autocorrect_field(field_name: str, value: str) -> str:
        # noop fallback
        return value

# ---------------------------------
# Config
# ---------------------------------
PDF_DIR = os.getenv("PDF_DIR", r"./pdf")
DOWNLOAD_DIR = os.getenv("DOWNLOAD_DIR", "./downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

VALIDATION_EXCEL_PATH = os.getenv("VALIDATION_EXCEL_PATH")  # optional now

THRESHOLD_SCORE = 0.75  # Synonym filter score

# ---------------------------------
# App & Logging
# ---------------------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
app = FastAPI(
    title="ETRM AI PDF Extraction API",
    description="Processes PDFs using TemplateAgent, FieldAgent, and ExtractionAgent",
    version="2.3",
)

# ---------------------------------
# Global State
# ---------------------------------
LAST_UPLOADED_FILES: List[str] = []
LAST_TEMPLATE_INFO: Optional[List[dict]] = None
LAST_SELECTED_FIELDS: Optional[List[dict]] = None
AVAILABLE_FIELDS: List[str] = []
LAST_EXTRACTION_RESULTS: Optional[dict] = None

# ---------------------------------
# Initialize Agents (defensive)
# ---------------------------------
template_agent = None
field_agent = None
text_agent = None
table_agent = None
image_agent = None

try:
    from agents.template_agent import TemplateAgent
    from agents.field_agent import FieldAgent
    from agents.text_agent import create_text_agent
    from agents.table_agent import create_table_agent
    from agents.image_agent import create_image_agent

    template_agent = TemplateAgent()
    field_agent = FieldAgent()
    text_agent = create_text_agent()
    table_agent = create_table_agent()
    image_agent = create_image_agent()
    logging.info("[Startup] Primary agents initialized.")
except Exception as e:
    logging.error(f"[Startup] Skipped initializing some agents: {e}")

# Core agents
extraction_agent = ExtractionAgent(pdf_dir=PDF_DIR)
auto_agent = create_autocorrection_agent()
abbr_agent = create_abbreviation_agent()
feedback_agent = FeedbackAgent(model_name=os.getenv("FEEDBACK_MODEL", "mistral"))
RCA = RCAAgent()
chroma_store = ChromaStore(persist_dir=os.getenv("CHROMA_DIR", "chroma_data"))

# Validation agent (friendly init with fallback)
val_agent: Optional[ValidationAgent] = None
try:
    if VALIDATION_EXCEL_PATH and os.path.exists(VALIDATION_EXCEL_PATH):
        val_agent = ValidationAgent(VALIDATION_EXCEL_PATH)
        logging.info(f"[Startup] ValidationAgent loaded from env path: {VALIDATION_EXCEL_PATH}")
    else:
        # Try env or ./data fallback
        val_agent = ValidationAgent.from_env()
        logging.info("[Startup] ValidationAgent loaded via from_env() fallback")
except Exception as e:
    logging.warning(f"[Startup] ValidationAgent not initialized yet: {e}. "
                    f"Set VALIDATION_EXCEL_PATH or place Excel under ./data/")

# ---------------------------------
# Models
# ---------------------------------
class UploadRequest(BaseModel):
    filenames: List[str]

class FieldRequest(BaseModel):
    field_mode: Literal["Top 10", "Top 30", "Custom"] = "Top 10"
    match_mode: str = "Direct Header Matching"
    custom_fields: List[str] = []

# ---------------------------------
# Helpers
# ---------------------------------
def _log_chroma(collection: str, file_id: str, step: str, payload: dict, extra_meta: Optional[dict] = None):
    try:
        chroma_store.add_document(
            collection_name=collection,
            document=json.dumps(payload, default=str),
            metadata={"file_id": file_id, "step": step, "timestamp": datetime.utcnow().isoformat(), **(extra_meta or {})},
        )
    except Exception as e:
        logging.error(f"[Chroma] Failed to log {step}: {e}")

def _safe_get_extracted(extraction_results_obj: dict, key: str) -> str:
    if not isinstance(extraction_results_obj, dict):
        return ""
    data = extraction_results_obj.get("extracted_data")
    if isinstance(data, dict):
        return str(data.get(key, "")).strip()
    if isinstance(data, list):
        for row in data:
            if isinstance(row, dict) and str(row.get("Field", "")).strip().lower() == key.lower():
                return str(row.get("Value", "")).strip()
    return ""

# ---------------------------------
# 1) Upload
# ---------------------------------
@app.post("/upload_pdf")
def upload_pdf(req: UploadRequest):
    global LAST_UPLOADED_FILES
    missing, valid = [], []
    for filename in req.filenames:
        path = os.path.join(PDF_DIR, filename)
        (valid if os.path.exists(path) else missing).append(filename)
    if not valid:
        return {"status": "error", "message": "No valid files found", "missing": missing}
    LAST_UPLOADED_FILES = valid
    return {"status": "success", "uploaded_files": valid, "missing_files": missing}

# ---------------------------------
# 2) Template detection
# ---------------------------------
@app.get("/run_template_agent")
def run_template_agent():
    global LAST_TEMPLATE_INFO
    if not LAST_UPLOADED_FILES:
        return {"status": "error", "message": "No PDFs uploaded yet"}
    if not template_agent:
        raise HTTPException(500, "TemplateAgent not available")

    results = []
    for filename in LAST_UPLOADED_FILES:
        pdf_path = os.path.join(PDF_DIR, filename)
        try:
            info = template_agent.detect_template(pdf_path)
        except Exception as e:
            info = {"template": "Unknown", "quality_score": "N/A", "status": "error", "error": str(e)}
        q = info.get("quality_score", "N/A")
        if isinstance(q, (int, float)):
            q = f"{q:.2f}%"
        results.append({"filename": filename, "template": info.get("template", "Unknown"), "quality_score": q, "status": info.get("status", "ok"), "error": info.get("error")})
    LAST_TEMPLATE_INFO = results
    return {"status": "success", "templates": results}

# Template-specific field presets
TEMPLATE_FIELDS = {
    "BOL": {
        "Top 10": [
            "ShippersBOLNo", "LoadDate", "Origin", "Destination",
            "ProductDetails", "UNNumber", "HazardClass",
            "ConsigneeNameAddress", "ShipperNameAddress", "PurchaseOrderNumber",
        ],
        "Top 30": [
            "CarrierName", "CarrierSCAC", "SealNumber", "ContainerNumber",
            "NetGallons", "GrossGallons", "BillTo", "Notes",
            "DriverName", "DriverLicense", "VehicleNumber", "BatchNumber",
            "Terminal", "ModeOfTransport", "InvoiceNumber", "ShippingDate",
            "ArrivalDate", "BillOfLadingDate", "UNHazmatCode", "FreightTerm",
            "Temperature", "Gravity", "DocumentRefNumber", "State",
            "DestinationState", "OriginState", "TaxInfo", "Country",
            "CommodityCode", "HazmatInformation",
        ],
    },
    "Terminal": {
        "Top 10": [
            "TerminalID", "LoadDate", "ProductName", "NetGallons",
            "GrossGallons", "Temperature", "Gravity", "CarrierName",
            "DriverName", "BOLNumber",
        ],
        "Top 30": [
            "SealNumber", "ContainerNumber", "VehicleNumber", "ShipperNameAddress",
            "ConsigneeNameAddress", "InvoiceNumber", "State", "ModeOfTransport",
            "HazmatInformation", "UNNumber", "HazardClass", "ShippingDate",
            "ArrivalDate", "Country", "TaxInfo", "Notes",
            "BillTo", "BatchNumber", "DocumentRefNumber", "PurchaseOrderNumber",
            "TerminalName", "City", "ZipCode", "CommodityCode",
            "FreightTerm", "Origin", "Destination", "UNHazmatCode",
            "DriverLicense", "CarrierSCAC",
        ],
    },
}

# ---------------------------------
# 3) Field Agent (build AVAILABLE_FIELDS)
# ---------------------------------
@app.get("/get_available_fields")
def get_available_fields(mode: Literal["Top 10", "Top 30", "Custom", "all"] = "Top 10"):
    global AVAILABLE_FIELDS
    if not LAST_TEMPLATE_INFO:
        return {"status": "error", "message": "Run template agent first"}
    if not field_agent:
        raise HTTPException(500, "FieldAgent not available")

    template_type = LAST_TEMPLATE_INFO[0].get("template")

    if mode in ["Top 10", "Top 30", "Custom"]:
        if not isinstance(template_type, str) or not template_type or template_type == "Unknown":
            return {"status": "error", "message": f"Invalid or unknown template type: {template_type}"}
        if template_type not in TEMPLATE_FIELDS:
            return {"status": "error", "message": f"No field mappings for template {template_type}"}

        field_agent.set_template(template_type)

        if mode == "Custom":
            AVAILABLE_FIELDS = sorted(set(TEMPLATE_FIELDS[template_type]["Top 10"] + TEMPLATE_FIELDS[template_type]["Top 30"]))
        else:
            AVAILABLE_FIELDS = TEMPLATE_FIELDS[template_type][mode]

    else:  # "all"
        if not isinstance(template_type, str) or not template_type or template_type == "Unknown":
            return {"status": "error", "message": f"Invalid or unknown template type: {template_type}"}
        field_agent.set_template(template_type)
        AVAILABLE_FIELDS = field_agent.get_fields("all")

    return {"status": "success", "template": template_type, "mode": mode, "available_fields": AVAILABLE_FIELDS}

@app.post("/run_field_agent")
def run_field_agent_endpoint(req: FieldRequest):
    global LAST_SELECTED_FIELDS
    if not LAST_TEMPLATE_INFO:
        return {"status": "error", "message": "Run template agent first"}
    if not field_agent:
        raise HTTPException(500, "FieldAgent not available")

    results = []
    fields_only = {}
    synonyms_only = {}
    synonyms_filtered = {}

    for entry in LAST_TEMPLATE_INFO:
        template_type = entry.get("template")
        filename = entry.get("filename")
        if isinstance(template_type, str) and template_type and template_type != "Unknown":
            field_agent.set_template(template_type)
        else:
            return {"status": "error", "message": f"Invalid or unknown template type: {template_type}"}

        if req.field_mode == "Custom" and req.custom_fields:
            data = field_agent.process_fields("Custom", req.match_mode, custom_fields=req.custom_fields)
        else:
            data = field_agent.process_fields(req.field_mode, req.match_mode)

        fields_only[template_type] = data.get("field_list", {})
        synonyms_only[template_type] = data.get("field_synonyms", {})

        # filter synonyms
        filtered = {}
        for f, d in data.get("field_synonyms", {}).items():
            sc = d.get("final_score")
            if sc is not None and sc >= THRESHOLD_SCORE:
                filtered[f] = {"final_choice": d.get("final_choice"), "final_score": sc, "technique": d.get("technique")}
        synonyms_filtered[template_type] = filtered

        results.append({"filename": filename, "template": template_type, "quality_score": entry.get("quality_score"), "field_data": data})

    LAST_SELECTED_FIELDS = results

    # persist JSONs
    with open(os.path.join(DOWNLOAD_DIR, "fields.json"), "w", encoding="utf-8") as f:
        json.dump(fields_only, f, indent=2)
    with open(os.path.join(DOWNLOAD_DIR, "synonyms.json"), "w", encoding="utf-8") as f:
        json.dump(synonyms_only, f, indent=2)
    with open(os.path.join(DOWNLOAD_DIR, "synonyms_filtered.json"), "w", encoding="utf-8") as f:
        json.dump(synonyms_filtered, f, indent=2)

    return {
        "status": "success",
        "field_agent_results": results,
        "download_links": {
            "fields": "/download_fields",
            "synonyms": "/download_synonyms",
            "synonyms_filtered": "/download_synonyms_filtered",
        },
    }

# ---------------------------------
# Downloads
# ---------------------------------
@app.get("/download_fields")
def download_fields():
    path = os.path.join(DOWNLOAD_DIR, "fields.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return {"status": "success", "data": json.load(f)}
    return {"status": "error", "message": "Fields JSON not found"}

@app.get("/download_synonyms")
def download_synonyms():
    path = os.path.join(DOWNLOAD_DIR, "synonyms.json")
    if os.path.exists(path):
        return FileResponse(path=path, filename="synonyms.json", media_type="application/json")
    return {"status": "error", "message": "Synonyms JSON not found"}

@app.get("/download_synonyms_filtered")
def download_synonyms_filtered():
    path = os.path.join(DOWNLOAD_DIR, "synonyms_filtered.json")
    if os.path.exists(path):
        return FileResponse(path=path, filename="synonyms_filtered.json", media_type="application/json")
    return {"status": "error", "message": "Filtered Synonyms JSON not found"}

# ---------------------------------
# Utility: text dump (simple extractor)
# ---------------------------------
@app.post("/extract-bol")
async def extract_bol(file: UploadFile = File(...)):
    try:
        tmp = f"tmp_{file.filename}"
        with open(tmp, "wb") as f:
            f.write(await file.read())
        doc = fitz.open(tmp)
        pages = {f"page_{i+1}": doc[i].get_text("text") for i in range(len(doc))}  # type: ignore
        doc.close()
        os.remove(tmp)
        return JSONResponse(content={"pdf": file.filename, "extracted_text": pages, "status": "success"})
    except Exception as e:
        raise HTTPException(500, f"Extraction failed: {e}")

# ---------------------------------
# Core pipeline: process_invoice
# ---------------------------------
@app.post("/extraction_agent/process_invoice")
def process_invoice() -> Dict[str, Any]:
    global LAST_SELECTED_FIELDS, LAST_EXTRACTION_RESULTS, val_agent

    if not LAST_SELECTED_FIELDS:
        if not LAST_UPLOADED_FILES:
            raise HTTPException(400, "No uploaded files found.")
        if not template_agent or not field_agent:
            raise HTTPException(500, "Required agents are not available.")

        # bootstrap FieldAgent with Top 10 defaults
        filename = LAST_UPLOADED_FILES[0]
        pdf_path = os.path.join(PDF_DIR, filename)

        info = template_agent.detect_template(pdf_path) or {}
        raw_template = info.get("template")

        # 🔒 Ensure a real str for set_template
        template_type = raw_template if isinstance(raw_template, str) and raw_template.strip() else "Unknown"
        if template_type == "Unknown":
            raise HTTPException(status_code=400, detail=f"Template detection failed for {filename}")

        field_agent.set_template(template_type)
        data = field_agent.process_fields("Top 10", "Direct Header Matching")

        LAST_SELECTED_FIELDS = [{
            "filename": filename,
            "template": template_type,
            "quality_score": info.get("quality_score", "0.00%"),
            "field_data": data
        }]

    try:
        entry = LAST_SELECTED_FIELDS[0]
        filename = entry.get("filename")
        template_type = entry.get("template")

        extraction_results = extraction_agent.extract_from_field_agent(entry)

        # Normalize ProductDetails → ProductName (+ mirror to Product)
        if extraction_results and isinstance(extraction_results.get("extracted_data"), dict):
            emap = extraction_results["extracted_data"]
            if isinstance(emap, dict) and "ProductDetails" in emap:
                raw_val = emap.pop("ProductDetails")
                product_name_raw = re.split(r"[,\-\n]", raw_val or "")[0].strip()
                product_name = autocorrect_field("ProductName", product_name_raw)
                if product_name:
                    emap["ProductName"] = product_name
                    emap.setdefault("Product", product_name)

        # Ensure we have a ValidationAgent (retry with from_env on demand)
        if val_agent is None:
            try:
                if VALIDATION_EXCEL_PATH and os.path.exists(VALIDATION_EXCEL_PATH):
                    val_agent = ValidationAgent(VALIDATION_EXCEL_PATH)
                    logging.info(f"[LazyInit] ValidationAgent loaded from env path: {VALIDATION_EXCEL_PATH}")
                else:
                    val_agent = ValidationAgent.from_env()
                    logging.info("[LazyInit] ValidationAgent loaded via from_env() fallback")
            except Exception as e:
                raise HTTPException(500, f"ValidationAgent not configured. "
                                         f"Set VALIDATION_EXCEL_PATH env or place Excel under ./data/. Error: {e}")

        if not isinstance(filename, str) or not filename:
            raise HTTPException(500, "Invalid filename for validation.")

        validation_results = val_agent.validate(filename, extraction_results)

        # Auto-correction (map product codes)
        autocorrect_results: List[dict] = []
        PRODUCT_CODE_TO_NAME = {"RD99C": "Renewable Diesel"}
        prod_val = _safe_get_extracted(extraction_results, "ProductName") or _safe_get_extracted(extraction_results, "Product")
        if prod_val and prod_val.upper() in PRODUCT_CODE_TO_NAME:
            human = PRODUCT_CODE_TO_NAME[prod_val.upper()]
            autocorrect_results.append({
                "term": "ProductName",
                "correction": {
                    "original": prod_val,
                    "corrected": human,
                    "confidence": 1.0,
                    "note": f"Mapped code {prod_val.upper()} to common name"
                }
            })

        result = {
            "filename": filename,
            "template": template_type,
            "quality_score": entry.get("quality_score", "0.00%"),
            "selected_fields": entry.get("field_data", {}).get("field_list", {}).get("fields", []),
            "extraction_results": extraction_results,
            "validation_results": validation_results,
            "autocorrect_results": autocorrect_results,
        }

        LAST_EXTRACTION_RESULTS = result
        _log_chroma("pipeline_results", filename or "unknown_filename", "FinalPipeline", result)
        return {"status": "success", **result}

    except HTTPException:
        raise
    except Exception as e:
        RCA.log(stage="ExtractionPipeline", reason="Unhandled exception", details={"error": str(e)})
        raise HTTPException(500, f"Extraction pipeline failed: {e}")

# ---------------------------------
# Validation only
# ---------------------------------
@app.get("/validate")
def get_validation():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(404, "No validation results available.")
    return {"status": "success", "validation_results": LAST_EXTRACTION_RESULTS.get("validation_results", {})}

# ---------------------------------
# Autocorrect only
# ---------------------------------
@app.get("/autocorrect")
def run_autocorrect_only():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(400, "Run /extraction_agent/process_invoice first.")
    results = []
    for term in LAST_EXTRACTION_RESULTS.get("original_terms", []):
        reply = auto_agent.generate_reply([{"role": "user", "content": term}])
        reply_str = reply["content"] if isinstance(reply, dict) else str(reply)
        try:
            reply_data = json.loads(reply_str)
        except json.JSONDecodeError:
            reply_data = {"original": term, "corrected": term, "confidence": 0, "note": "Invalid JSON from AutoCorrectionAgent"}
        # Update KB when confident
        if reply_data.get("confidence", 0) > 0.8:
            update_kb_field(term, reply_data["corrected"], reply_data["confidence"])
        results.append({"term": term, "correction": reply_data})
    return {"status": "success", "autocorrect_results": results}

# ---------------------------------
# Abbreviation only
# ---------------------------------
@app.get("/abbreviation")
def run_abbreviation_only():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(400, "Run /extraction_agent/process_invoice first.")
    results = []
    for term in LAST_EXTRACTION_RESULTS.get("original_terms", []):
        reply = abbr_agent.generate_reply([{"role": "user", "content": term}])
        reply_str = reply["content"] if isinstance(reply, dict) else str(reply)
        try:
            reply_data = json.loads(reply_str)
        except json.JSONDecodeError:
            reply_data = {"error": "Invalid JSON from AbbreviationAgent"}
        results.append({"term": term, "abbreviation_data": reply_data})
    return {"status": "success", "abbreviation_results": results}

# ---------------------------------
# Feedback capture
# ---------------------------------
FEEDBACK_FILE = os.getenv("FEEDBACK_FILE", "feedback.json")

def _load_feedback() -> list:
    if os.path.exists(FEEDBACK_FILE):
        with open(FEEDBACK_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def _save_feedback(data: list):
    with open(FEEDBACK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

class FeedbackRequest(BaseModel):
    feedback: str

@app.post("/feedback")
def submit_feedback(req: FeedbackRequest):
    fb = _load_feedback()
    neg = any(w in req.feedback.lower() for w in ["wrong", "bad", "incorrect", "no", "not good", "down"])
    fb.append({"feedback": req.feedback, "type": "negative" if neg else "positive"})
    _save_feedback(fb)
    return {"status": "success", "negative_flag": neg}

@app.get("/feedback")
def get_feedback():
    return _load_feedback()

# ---------------------------------
# Export to Excel
# ---------------------------------
@app.get("/export_excel/{run_id}")
def export_excel(run_id: str):
    return export_run_to_excel(run_id)

# ---------------------------------
# RCA viewer
# ---------------------------------
@app.get("/rca_logs")
def get_rca_logs(last_n: int = 50):
    logs = RCA.get_logs(last_n=last_n)
    return {"status": "success", "logs": logs}

# ---------------------------------
# Full pipeline for all uploaded
# ---------------------------------
@app.get("/run_full_pipeline")
def run_full_pipeline():
    if not LAST_UPLOADED_FILES:
        return {"status": "error", "message": "No PDFs uploaded yet"}

    collated = []
    for filename in LAST_UPLOADED_FILES:
        try:
            # template
            pdf_path = os.path.join(PDF_DIR, filename)
            info = template_agent.detect_template(pdf_path) if template_agent else {"template": "Unknown", "quality_score": "N/A"}
            template_type = info.get("template", "Unknown")

            # field
            if field_agent:
                field_agent.set_template(template_type)
                field_res = field_agent.process_fields("Top 10", "Direct Header Matching")
                selected = field_res.get("field_list", {}).get("fields", [])
            else:
                field_res, selected = {}, []

            # extraction
            extracted = extraction_agent.process_invoice(pdf_path, template_type) or {}
            extracted.pop("selected_fields", None)

            # validation
            validation = (val_agent.validate(filename, extracted) if val_agent
                          else {"error": "ValidationAgent not configured"})

            collated.append({
                "filename": filename,
                "template_info": info,
                "field_agent": {"fields": field_res.get("field_list", {}), "synonyms": field_res.get("field_synonyms", {})},
                "extraction_result": extracted,
                "validation_results": validation,
            })
        except Exception as e:
            collated.append({"filename": filename, "error": str(e)})

    path = os.path.join(DOWNLOAD_DIR, "full_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(collated, f, indent=2)

    return {"status": "success", "results": collated, "download_link": "/download_full_result"}

# ---------------------------------
# Download full_result.json (missing route added)
# ---------------------------------
@app.get("/download_full_result")
def download_full_result():
    path = os.path.join(DOWNLOAD_DIR, "full_result.json")
    if os.path.exists(path):
        return FileResponse(path=path, filename="full_result.json", media_type="application/json")
    return {"status": "error", "message": "full_result.json not found"}
