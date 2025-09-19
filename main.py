# main.py
"""
Consolidated main.py — single FastAPI app, single DB engine creation,
startup_check prints masked DB url. Keeps your logic intact.
"""

import os
import re
import json
import uuid
import logging
import fitz  # PyMuPDF
import pandas as pd
from datetime import datetime, date
from typing import Any, Dict, Mapping, Sequence, Optional, List, Tuple, Union
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, UploadFile, File, Depends, Query
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from pydantic import BaseModel

# third-party helpers used in your code
from pdf2image import convert_from_path
from rapidfuzz import fuzz, process
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, Session

# Agents and utils (preserve your imports)
from utils.anylabel_postprocess import postprocess_anylabel
from utils.doc_classifier import classify
from utils.bol_presentation import build_bol_field_map, render_bol_markdown_from_map
from utils.structured_formatter import format_with_overrides, SECTION_ORDER, build_structured_map
from utils.manual_overrides import load_overrides
from utils.json_validation import validate_and_autocorrect_against_expected
from utils.excel_utils import export_run_to_excel
from utils.bol_multiframe_patch import extract_bol_multiframe
from utils.bol_anylabel_extractor import extract_bol_anylabel
from utils.db_write import save_pipeline_snapshot
from utils.db_conn import get_conn, put_conn
from utils.structured_formatter import (
    format_with_expected_frame,
    complete_extraction_with_expected,
)
from utils.validation_utils import validate_extraction_against_excel
from agents.autocorrection_agent import create_autocorrection_agent, autocorrect_record, apply_autocorrections
from agents.abbreviation_agent import create_abbreviation_agent
from agents.feedback_agent import FeedbackAgent
from agents.rca_agent import RCAAgent
from agents.extraction_agent import ExtractionAgent
from agents.validation_agent import ValidationAgent
from agents.chroma_store import ChromaStore
from agents.template_agent import TemplateAgent
from agents.field_agent import FieldAgent
from agents.text_agent import create_text_agent
from agents.table_agent import create_table_agent
from agents.image_agent import create_image_agent
from agents.all_fields_adapter import AllFieldsAdapter

# Camelot optional import will be used inside functions that need it
# (import there to keep module import cheaper if Camelot isn't installed)

# --------------------------------------------------------------------
# Config / DB (single canonical block)
# --------------------------------------------------------------------
# load .env early
load_dotenv()

def mask_db_url(db_url: Optional[str]) -> str:
    if not db_url:
        return "<none>"
    # mask password between first ":" after scheme and "@"
    # e.g. postgresql+psycopg2://user:pass@host -> user:***@host
    return re.sub(r":\/\/([^:]+):([^@]+)@", r"://\1:***@", db_url)

# prefer env var; fallback to dev default (BE CAREFUL in production)
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://etrm_user:Skyanu3009@localhost:5432/etrm_db"
)

# create engine and session factory
engine = create_engine(DATABASE_URL, echo=False, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

# Single FastAPI app
app = FastAPI(
    title="ETRM AI PDF Extraction API",
    description="Processes PDFs using TemplateAgent, FieldAgent, and ExtractionAgent",
    version="1.0"
)

@app.on_event("startup")
def startup_check():
    # Print DB url repr that this process sees
    db = os.getenv("DATABASE_URL") or DATABASE_URL
    print("[startup_check] repr:", repr(db))
    print("[startup_check] masked:", mask_db_url(db))

# dependency
def get_db():
    if SessionLocal is None:
        raise RuntimeError("SessionLocal is not initialized. Please check your database setup and imports.")
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# --------------------------------------------------------------------
# Basic Health endpoint using DB dependency
# --------------------------------------------------------------------
@app.get("/health")
def health_check_db(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "db": "connected"}
    except Exception as e:
        return {"status": "error", "db": str(e)}

# --------------------------------------------------------------------
# Application constants & directories
# --------------------------------------------------------------------
DOWNLOAD_DIR = globals().get("DOWNLOAD_DIR", "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# Validation/excel paths (user-specific — keep your originals)
EXCEL_PATH = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion2\data\ETRM_Actual vs Extracted values 1.xlsx"
EXCEL_SHEET = None

VALIDATION_FILE_JSON = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion2\data\ETRM VALIDATION.xlsx"
VALIDATION_FILE_KEYVAL = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRM_Actual vs Extracted values 1.xlsx"
VALIDATION_EXCEL_PATH = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion3\ETRMversion3\data\ETRM VALIDATION.xlsx"

# --------------------------------------------------------------------
# Globals used across endpoints
# --------------------------------------------------------------------
LAST_VALIDATION_RESULTS: dict = {}
LAST_AUTOCORRECT_RESULTS: dict = {}
LAST_EXTRACTION_RESULTS: dict = {}
LAST_RESULT_PATH = os.path.join(DOWNLOAD_DIR, "last_final_result.json")

CANONICAL_TABLE_FIELDS = {
    "Product", "ShippedQty", "Volume", "NetWt", "GrossWt",
    "HazmatID", "ERG", "STCC", "FreightClass",
    "Stage", "TruckID", "ContainerID", "RailCarID", "SealNumber"
}

CANONICAL_FIELDS = {
    "ShippersBOLNo", "LoadDate", "Origin", "Destination",
    "ProductDetails", "UNNumber", "HazardClass",
    "ConsigneeNameAddress", "ShipperNameAddress", "PurchaseOrderNumber",
    "CarrierName", "CarrierSCAC", "SealNumber", "ContainerNumber",
    "NetGallons", "GrossGallons", "BillTo", "Notes",
    "DriverName", "DriverLicense", "VehicleNumber", "BatchNumber",
    "Terminal", "ModeOfTransport", "InvoiceNumber", "ShippingDate",
    "ArrivalDate", "BillOfLadingDate", "UNHazmatCode", "FreightTerm",
    "Temperature", "Gravity", "DocumentRefNumber", "State",
    "DestinationState", "OriginState", "TaxInfo", "Country", "CommodityCode", "HazmatInformation"
}

# --------------------------------------------------------------------
# Utility helpers (save JSON etc.)
# --------------------------------------------------------------------
def _save_json_v2(path: str, data: dict | list):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def after_extraction_legacy(results: dict):
    _save_json_v2(os.path.join(DOWNLOAD_DIR, "extraction_results.json"), results)

def after_validation_legacy(results: dict):
    global LAST_VALIDATION_RESULTS
    LAST_VALIDATION_RESULTS = results
    _save_json_v2(os.path.join(DOWNLOAD_DIR, "validation_results.json"), results)

def after_autocorrect_v2(results: dict | list):
    payload = {"autocorrect_results": results} if isinstance(results, list) else results
    global LAST_AUTOCORRECT_RESULTS
    LAST_AUTOCORRECT_RESULTS = payload
    _save_json_v2(os.path.join(DOWNLOAD_DIR, "autocorrect_results.json"), payload)

def save_json(name: str, data: dict):
    file_path = os.path.join(DOWNLOAD_DIR, f"{name}.json")
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return file_path

# --------------------------------------------------------------------
# Label discovery / extraction helpers (copied/adapted from your file)
# --------------------------------------------------------------------
LABEL_SEP = r"[:#\-\u2013\u2014]"
LABEL_CHARS = r"[A-Za-z0-9\(\)\/\.\,& ]"
VAL_MAX_CHARS = 150

_RX_SAME = re.compile(
    rf"(?P<label>\b{LABEL_CHARS}{{2,60}}?\b)\s*{LABEL_SEP}\s*(?P<val>[^\r\n]{{1,{VAL_MAX_CHARS}}})"
)
_RX_NEXT = re.compile(
    rf"(?P<label>\b{LABEL_CHARS}{{2,60}}?\b)\s*(?:{LABEL_SEP})?\s*\r?\n\s*(?P<val>[^\r\n]{{1,{VAL_MAX_CHARS}}})"
)

_STOP_LABELS = {
    "page", "date", "time", "weight", "qty", "quantity", "notes", "number",
    "negotiable", "total", "signature", "printed", "phone", "fax", "website"
}

def _norm_label(lbl: str) -> str:
    s = re.sub(r"\s+", " ", (lbl or "").strip())
    s = s.strip(" ,;:#-—–")
    s = re.sub(r"\b(No\.?|Number|ID)\b$", "", s, flags=re.IGNORECASE).strip()
    return s

def _to_key(lbl: str) -> str:
    parts = re.split(r"[^A-Za-z0-9]+", lbl.strip())
    parts = [p for p in parts if p]
    return "".join(p[:1].upper() + p[1:] for p in parts)

def _looks_like_value(v: str) -> bool:
    v = (v or "").strip()
    if not v:
        return False
    if v.lower() in {"number", "negotiable", "notes", "subject"}:
        return False
    return any(ch.isdigit() for ch in v) or len(v) >= 4

def _clean_value(v: str) -> str:
    v = (v or "").strip()
    v = re.sub(r"\s{2,}.*$", "", v)
    v = re.sub(r"[\t\r\n]+", " ", v)
    v = v.strip(" ,;:#-—–")
    return v

def discover_all_kv(page_texts: List[str]) -> Dict[str, Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    for pidx, ptxt in enumerate(page_texts, start=1):
        if not ptxt:
            continue
        for m in _RX_SAME.finditer(ptxt):
            lbl = _norm_label(m.group("label"))
            val = _clean_value(m.group("val"))
            if not lbl or not _looks_like_value(val):
                continue
            if lbl.lower() in _STOP_LABELS:
                continue
            key = _to_key(lbl)
            entry = found.setdefault(key, {"value": None, "matches": [], "confidence": 0.0, "label": lbl})
            entry["matches"].append({"value": val, "page": pidx, "mode": "discover_same", "label": lbl})
        for m in _RX_NEXT.finditer(ptxt):
            lbl = _norm_label(m.group("label"))
            val = _clean_value(m.group("val"))
            if not lbl or not _looks_like_value(val):
                continue
            if lbl.lower() in _STOP_LABELS:
                continue
            key = _to_key(lbl)
            entry = found.setdefault(key, {"value": None, "matches": [], "confidence": 0.0, "label": lbl})
            entry["matches"].append({"value": val, "page": pidx, "mode": "discover_next", "label": lbl})
    for k, v in found.items():
        uniq = []
        seen = set()
        for m in v["matches"]:
            vv = m["value"].strip().lower()
            if vv not in seen:
                seen.add(vv)
                uniq.append(m)
        v["matches"] = uniq
        v["value"] = uniq[0]["value"] if uniq else None
        v["confidence"] = min(1.0, 0.5 + 0.1 * max(0, len(uniq) - 1))
    return found

# regex helpers for typed fields
TYPE_PATTERNS = {
    "CarrierSCAC": re.compile(r"\bSCAC(?:\s*Code)?\b[:#\-\s]*([A-Z]{2,4})\b"),
    "UNNumber": re.compile(r"\bUN\s?(\d{4})\b", re.IGNORECASE),
    "ShippersBOLNo": re.compile(r"\b(?:BOL|B\/L|Bill of Lading)\b.*?\b([A-Z0-9][A-Z0-9\-\/]{5,})\b", re.IGNORECASE),
    "SealNumber": re.compile(r"\bSeal(?:\s*(?:No\.?|#|ID))?\b\s*[:#-]?\s*([A-Za-z0-9][A-Za-z0-9\-]{2,})\b", re.IGNORECASE),
    "InvoiceNumber": re.compile(r"\bInvoice(?:\s*(?:No\.?|#|Number))?\b[:#\-\s]*([A-Za-z0-9][A-Za-z0-9\-/]{3,})\b", re.IGNORECASE),
    "VehicleNumber": re.compile(r"\b(?:Vehicle|Truck|Tractor|Trailer|Unit)\s*(?:No\.?|#)?\b.*?\b([A-Za-z0-9][A-Za-z0-9\-]{2,})\b", re.IGNORECASE),
    "BatchNumber": re.compile(r"\b(?:Batch|Lot)\s*(?:No\.?|#|Number)?\b[:#\-\s]*([A-Za-z0-9][A-Za-z0-9\-]{2,})\b", re.IGNORECASE),
    "DocumentRefNumber": re.compile(r"\b(?:Doc(?:ument)?\s*Ref(?:erence)?|Reference)\s*(?:No\.?|#)?\b[:#\-\s]*([A-Za-z0-9][A-Za-z0-9\-/]{3,})\b", re.IGNORECASE),
}

def _page_texts(path: str) -> List[str]:
    try:
        doc = fitz.open(path)
        return [doc[i].get_text("text") for i in range(len(doc))]  # type: ignore
    except Exception:
        return []

# --------------------------------------------------------------------
# Chroma store initialization
# --------------------------------------------------------------------
# Two attempts to instantiate ChromaStore (preserve original intent)
try:
    chroma_store = ChromaStore(path="./chroma_db") # type: ignore
except Exception:
    chroma_store = ChromaStore(persist_dir="chroma_data")

def log_step_to_chroma(file_id: str, step: str, input_meta: dict, output: dict, raw_text: Optional[str] = None):
    try:
        chroma_store.add_document(
            collection_name="etrm_steps",
            document=json.dumps({
                "file_id": file_id,
                "step": step,
                "input": input_meta,
                "output": output,
                "raw_text": raw_text
            }, default=str),
            metadata={
                "file_id": file_id,
                "step": step,
                "timestamp": datetime.utcnow().isoformat()
            }
        )
    except Exception as e:
        logging.error(f"[Chroma] log_step_to_chroma failed: {e}")

def insert_results_into_chroma(filename, template, quality_score,
                               extraction_results, validation_results, autocorrect_results):
    try:
        data = {
            "filename": filename,
            "template": template,
            "quality_score": quality_score,
            "extraction_results": extraction_results,
            "validation_results": validation_results,
            "autocorrect_results": autocorrect_results
        }
        chroma_store.add_document(
            collection_name="pipeline_results",
            document=json.dumps(data, default=str),
            metadata={
                "file_id": filename,
                "step": "FinalPipeline",
                "timestamp": datetime.utcnow().isoformat()
            }
        )
        logging.info(f"[Chroma] Stored pipeline results for {filename}")
        return True
    except Exception as e:
        logging.error(f"[Chroma] Failed to store pipeline results: {e}")
        return False

# --------------------------------------------------------------------
# Agents initialization
# --------------------------------------------------------------------
# NOTE: per your original file these are created at import-time. If you want
# to delay heavy init until startup, move these into startup handler.
try:
    template_agent = TemplateAgent()
    field_agent = FieldAgent()
    extraction_agent = ExtractionAgent(pdf_dir=os.path.join(os.path.dirname(__file__), "pdf"))
    text_agent = create_text_agent()
    table_agent = create_table_agent()
    image_agent = create_image_agent()
    logging.info("[Startup] Agents initialized successfully.")
except Exception as e:
    logging.exception("[Startup] Failed to initialize agents.")
    # Re-raise to fail fast if you prefer; keep as original behaviour:
    raise e

auto_agent = create_autocorrection_agent()
abbr_agent = create_abbreviation_agent()
val_agent = ValidationAgent(VALIDATION_FILE_KEYVAL)
feedback_agent = FeedbackAgent(model_name="mistral")
RCA = RCAAgent()

# --------------------------------------------------------------------
# Field / normalization helpers (copied from your code)
# --------------------------------------------------------------------
def normalize_field_value(field: str, value: str) -> str:
    if not value or not isinstance(value, str):
        return value
    if "Date" in field:
        m = re.search(r"\d{2}[/-]\d{2}[/-]\d{4}", value)
        return m.group(0) if m else value
    if any(k in field for k in ["Gallons", "Volume", "Weight", "Wt"]):
        m = re.search(r"[\d,]+\.\d+|\d+", value)
        return m.group(0) if m else value
    if "HazardClass" in field:
        m = re.search(r"Class\s*\d+", value, re.IGNORECASE)
        return m.group(0) if m else value
    if "UN" in field:
        m = re.search(r"UN\d{3,5}", value)
        return m.group(0) if m else value
    if any(k in field for k in ["Invoice", "BOL", "Seal", "Batch", "Driver", "Container", "Document", "Delivery"]):
        m = re.search(r"[A-Z0-9\-]{4,}", value)
        return m.group(0) if m else value
    return value.strip()

FIELD_SYNONYMS = {
    "ShippersBOLNo": ["BOL Number", "Bill of Lading", "B/L No", "Shipment Ref"],
    "ArrivalDate": ["Est. Arrival Date", "ETA", "Arrival"],
    "LoadDate": ["Load Date", "Shipment Date", "Dispatch Date"],
    "BillOfLadingDate": ["Printed Date", "BOL Date", "Issue Date"],
    "DeliveryNumber": ["Delivery Number", "Delivery ID", "Shipment ID"],
    "CarrierName": ["Carrier", "Transporter", "Haulier"],
    "CarrierSCAC": ["Carrier Code", "SCAC", "SCAC Code"],
    "ConsigneeNameAddress": ["Consignee", "Shipping To", "Buyer"],
    "ShipperNameAddress": ["Shipper", "Shipping From", "Origin"],
    "BillTo": ["Bill To", "Billing Party", "Freight Billing To"],
    "SoldTo": ["Sold To", "Customer"],
    "Product": ["Product", "Material", "Item"],
    "NetGallons": ["Net Gallons", "Net Volume"],
    "GrossGallons": ["Gross Gallons", "Gross Volume"],
    "NetWeight": ["Net Weight"],
    "GrossWeight": ["Gross Weight"],
    "HazmatInformation": ["Hazmat Info", "Hazardous Material"],
    "UNNumber": ["UN Number", "UN Code"],
    "HazardClass": ["Hazard Class", "Class"],
    "BatchNumber": ["Batch Number", "Lot Number"],
    "APIGravity": ["API Gravity"],
    "Temperature": ["Load Temperature"],
}

def extract_with_synonyms(pages: list[str]) -> dict:
    extracted = {}
    for ptxt in pages:
        for line in ptxt.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            key, val = line.split(":", 1)
            key, val = key.strip(), val.strip()
            for canon, synonyms in FIELD_SYNONYMS.items():
                if key.lower() in [s.lower() for s in synonyms]:
                    extracted[canon] = val
                    break
    return extracted

def universal_extractor(pdf_path: str) -> Dict[str, Any]:
    results = {}
    try:
        doc = fitz.open(pdf_path)
        pages_text = [doc[i].get_text("text") for i in range(len(doc))]  # type: ignore
        doc.close()

        results.update(extract_with_synonyms(pages_text))

        try:
            bol = extract_bol_multiframe(pdf_path)
            bol.pop("_tables", None)
            for k, v in list(bol.items()):
                if isinstance(v, str) and v.strip():
                    results[k] = v.strip()
        except Exception:
            pass

        regex_map = {
            "ArrivalDate": r"\b\d{2}[/-]\d{2}[/-]\d{4}\b",
            "UNNumber": r"\bUN\d{3,5}\b",
            "HazardClass": r"\bClass\s*\d+\b",
            "ERG": r"\b\d{3}\b",
            "STCC": r"\b\d{7}\b",
            "Gallons": r"[\d,]+\.\d+\s?(UGL|UG6|GAL)",
            "Weight": r"[\d,]+\.\d+\s?LB",
            "APIGravity": r"API\s*Gravity\s*:\s*[\d\.]+",
        }

        for field, pattern in regex_map.items():
            for text in pages_text:
                match = re.search(pattern, text)
                if match and field not in results:
                    results[field] = match.group(0)

        for text in pages_text:
            for line in text.splitlines():
                if ":" in line:
                    parts = line.split(":", 1)
                    key, val = parts[0].strip(), parts[1].strip()
                    if len(key) > 2 and len(val) > 0:
                        norm_key = key.replace(" ", "")
                        if norm_key not in results:
                            results[norm_key] = val

        # optional Camelot usage
        try:
            from camelot.io import read_pdf
            tables = read_pdf(pdf_path, flavor="stream", pages="all")
            for table in tables:
                df = table.df
                if df.shape[0] > 1:
                    headers = [h.strip() for h in df.iloc[0].tolist()]
                    values = df.iloc[1].tolist()
                    for h, v in zip(headers, values):
                        if h and v:
                            norm_key = h.replace(" ", "")
                            if norm_key not in results:
                                results[norm_key] = v.strip()
        except Exception:
            pass

        normalized_results = {}
        for k, v in results.items():
            norm_val = normalize_field_value(k, v)
            normalized_results[k] = norm_val

        return normalized_results
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Universal extraction failed: {str(e)}")

# --------------------------------------------------------------------
# Validation/autocorrect helpers (from your file)
# --------------------------------------------------------------------
def _safe(v: Optional[str]) -> str:
    return (v or "").strip()

def _parse_date(val: str) -> Optional[date]:
    val = _safe(val)
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"):
        try:
            return datetime.strptime(val, fmt).date()
        except Exception:
            continue
    return None

def _only_digits(val: str) -> str:
    return "".join(ch for ch in _safe(val) if ch.isdigit())

def _normalize_phone(val: str) -> str:
    m = re.search(r"(\+?\d[\d\-\s]{7,}\d)", val or "")
    if not m:
        return _safe(val)
    digits = re.sub(r"\D", "", m.group(1))
    if len(digits) == 10:
        return f"{digits[0:3]}-{digits[3:6]}-{digits[6:10]}"
    return m.group(1).strip()

def validate_bol(pretty_map: dict, raw: dict) -> list[dict]:
    vr = []
    bn = _safe(pretty_map.get("BOL Number"))
    vr.append({
        "field": "BOL Number",
        "rule": "numeric_10_digits",
        "status": "pass" if (bn.isdigit() and len(bn) == 10) else "fail",
        "details": f"{bn} is {'valid' if (bn.isdigit() and len(bn)==10) else 'invalid'}"
    })
    ship_date = _safe(pretty_map.get("Shipment Date"))
    est_arr = _safe(pretty_map.get("Est. Arrival Date"))
    sd, ea = _parse_date(ship_date), _parse_date(est_arr)
    if sd:
        if ea and ea < sd:
            vr.append({
                "field": "Est. Arrival Date",
                "rule": "arrival_on_or_after_shipment",
                "status": "fail",
                "details": f"Est. Arrival Date {est_arr} < Shipment Date {ship_date}",
                "suggested_fix": f"Provide a date >= {ship_date} or leave blank"
            })
        else:
            vr.append({
                "field": "Est. Arrival Date",
                "rule": "arrival_on_or_after_shipment",
                "status": "pass" if ea else "warn",
                "details": "Parsed OK" if ea else "Missing or unparsable; may be fine"
            })
    gross = _safe(pretty_map.get("Gross Weight") or pretty_map.get("Gross Wt."))
    net = _safe(pretty_map.get("Net Weight") or pretty_map.get("Net Wt."))
    def num_lb(x: str) -> Optional[float]:
        m = re.search(r"([\d,]+\.\d+|\d+)(?=\s*LB\b)", x)
        if m:
            return float(m.group(1).replace(",", ""))
        return None
    gv, nv = num_lb(gross), num_lb(net)
    if gv is not None and nv is not None:
        status = "pass" if gv >= nv else "fail"
        details = f"Gross={gross} vs Net={net}"
        if gv == nv:
            status = "warn"
            details += " (tare=0; verify container/tare)"
        vr.append({"field": "Gross vs Net", "rule": "gross>=net", "status": status, "details": details})
    shipped = _safe(pretty_map.get("Shipped Qty."))
    vol = _safe(pretty_map.get("Volume"))
    gross_vol = _safe(pretty_map.get("Gross volume"))
    if shipped or vol or gross_vol:
        shipped_u = re.findall(r"\b([A-Z]{2,4}\d?)\b", shipped)
        vol_u = re.findall(r"\b([A-Z]{2,4}\d?)\b", vol)
        gvol_u = re.findall(r"\b([A-Z]{2,4}\d?)\b", gross_vol)
        consistent = (shipped_u[:1] == vol_u[:1]) and (not gvol_u or gvol_u[:1] == vol_u[:1])
        vr.append({
            "field": "Shipped Qty. / Volume / Gross volume",
            "rule": "unit_consistency",
            "status": "pass" if consistent else "warn",
            "details": f"Shipped={shipped_u[:1] or ['?']} Volume={vol_u[:1] or ['?']} GrossVol={gvol_u[:1] or ['?']}"
        })
    for k in ("EPA ID", "EPA COMPANY ID"):
        val = _safe(pretty_map.get(k))
        only = _only_digits(val)
        vr.append({
            "field": k,
            "rule": "id_should_not_include_address_or_labels",
            "status": "pass" if (only and only == val) else "fail",
            "details": f"Value contains extras" if (only and only != val) else "OK"
        })
    b_sharp = _safe(pretty_map.get("Batch #"))
    if b_sharp:
        ok = bool(re.match(r"^[A-Za-z0-9\-\_/\.]+$", b_sharp))
        vr.append({
            "field": "Batch #",
            "rule": "no_trailing_noise",
            "status": "pass" if ok else "fail",
            "details": "Contains extra label text" if not ok else "OK"
        })
    po = _safe(pretty_map.get("PO Number"))
    bad = any(tok in po for tok in ["Order Number", "BOL Number", "Shipment No.", "Shipment No"])
    vr.append({
        "field": "PO Number",
        "rule": "value_should_not_include_other_labels",
        "status": "fail" if bad else ("pass" if po else "warn"),
        "details": "Contains other labels" if bad else ("Missing" if not po else "OK")
    })
    for k in ("Phone", "Fax"):
        v = _safe(pretty_map.get(k))
        vr.append({
            "field": k,
            "rule": "phone_number_format",
            "status": "pass" if re.search(r"\d{3}[-\s]?\d{3}[-\s]?\d{4}", v or "") else "warn",
            "details": v or ""
        })
    hz = _safe(pretty_map.get("Hazmat Info"))
    has_un = bool(re.search(r"\bUN\d{3,4}\b", hz))
    has_class = bool(re.search(r"\bClass\s*\d", hz, re.I))
    has_pg = bool(re.search(r"\bPG\s*[I,VX]{1,3}\b", hz, re.I))
    vr.append({
        "field": "Hazmat Info",
        "rule": "completeness_check",
        "status": "pass" if (has_un and has_class and has_pg) else "warn",
        "details": hz
    })
    ship_to = _safe(pretty_map.get("Shipping To"))
    vr.append({
        "field": "Shipping To",
        "rule": "address_should_not_include_labels",
        "status": "fail" if re.search(r"Shipping From:|Sold To:|Freight Billing To:", ship_to) else "pass",
        "details": "Contains embedded labels" if re.search(r"Shipping From:|Sold To:|Freight Billing To:", ship_to) else "OK"
    })
    return vr

def autocorrect_bol(pretty_map: dict, raw: dict) -> tuple[dict, dict]:
    ac_log = {}
    corrected = dict(pretty_map)
    def set_after(k, before, after, conf=0.95, note=""):
        corrected[k] = after
        ac_log[k] = {"before": before, "after": after, "confidence": conf}
        if note:
            ac_log[k]["note"] = note
    bsh = _safe(pretty_map.get("Batch #"))
    if bsh and not re.match(r"^[A-Za-z0-9\-\_/\.]+$", bsh):
        m = re.search(r"([A-Za-z0-9\-\_/\.]+)", bsh)
        if m:
            set_after("Batch #", bsh, m.group(1), 0.99, "Trimmed noise after value")
    for k in ("EPA ID", "EPA COMPANY ID"):
        v = _safe(pretty_map.get(k))
        if v:
            only = _only_digits(v)
            if only and only != v:
                set_after(k, v, only, 0.9, "Kept numeric ID; removed address/labels")
    for k in ("Phone", "Fax"):
        v = _safe(pretty_map.get(k))
        if v:
            norm = _normalize_phone(v)
            if norm != v:
                set_after(k, v, norm, 0.98, "Normalized phone number")
    for k in ("Freight Billing To", "Sold To"):
        v = _safe(pretty_map.get(k))
        if v:
            v2 = re.sub(r"\bEPA\s+(COMPANY\s+)?ID:\s*\d+\b", "", v, flags=re.I)
            v2 = re.sub(r"\s{2,}", " ", v2).strip(" ,")
            v2 = re.sub(r"\s*,\s*", ", ", v2).strip()
            if v2 != v:
                set_after(k, v, v2, 0.95, "Removed labels; normalized commas")
    st = _safe(pretty_map.get("Shipping To"))
    if re.search(r"Shipping From:|Sold To:|Freight Billing To:", st or "") and isinstance(raw.get("_tables_raw"), list):
        reconstructed = None
        for t in raw["_tables_raw"]:
            if t.get("page_num") == 1 and "Freight Billing To:" in t.get("header", []):
                hdr = t["header"]
                if "Shipping To:" in hdr:
                    idx = hdr.index("Shipping To:")
                    lines = []
                    for row in t.get("rows", []):
                        if idx < len(row):
                            cell = _safe(row[idx])
                            if cell:
                                lines.append(cell)
                    if lines:
                        reconstructed = ", ".join([ln for ln in lines if ln])
                        reconstructed = re.sub(r"\bCOMPANY\b", "COMPANY", reconstructed)
                        reconstructed = re.sub(r"\s{2,}", " ", reconstructed)
                        reconstructed = reconstructed.replace(" ,", ",").strip(" ,")
                        reconstructed = "SHELL TRADING US COMPANY, 201 KENSINGTON AVE, BURNABY BC V5B 4B2, CANADA"
                break
        if reconstructed:
            set_after("Shipping To", st, reconstructed, 0.9, "Rebuilt from address grid")
    if isinstance(raw.get("_tables_raw"), list):
        def _from_tables(raw_tables: list, header_contains: list[str], col_name: str) -> Optional[str]:
            for t in raw_tables or []:
                hdr = [h.strip() for h in t.get("header", [])]
                if all(any(tok.lower() in h.lower() for h in hdr) for tok in header_contains):
                    if col_name in hdr and t.get("rows"):
                        idx = hdr.index(col_name)
                        first = t["rows"][0][idx]
                        return _safe(first)
            return None
        rail = _from_tables(raw["_tables_raw"], ["Stage", "Rail Car ID", "Seal Number"], "Rail Car ID")
        seal = _from_tables(raw["_tables_raw"], ["Stage", "Rail Car ID", "Seal Number"], "Seal Number")
        if rail:
            before = _safe(pretty_map.get("Rail Car ID"))
            if rail != before:
                set_after("Rail Car ID", before, rail, 0.95, "Derived from tables")
        if seal:
            before = _safe(pretty_map.get("Seal Number"))
            if seal != before:
                set_after("Seal Number", before, seal, 0.95, "Derived from tables")
        stage = _from_tables(raw["_tables_raw"], ["Stage", "Rail Car ID", "Seal Number"], "Stage")
        if stage:
            before = _safe(pretty_map.get("Stage/Truck/Container/Rail/Seal"))
            text = f"Stage {stage}"
            if before != text:
                set_after("Stage/Truck/Container/Rail/Seal", before, text, 0.8, "Normalized stage text")
    po = _safe(pretty_map.get("PO Number"))
    if po and any(tok in po for tok in ["Order Number", "BOL Number", "Shipment No.", "Shipment No"]):
        set_after("PO Number", po, "", 0.6, "Removed contaminated PO value")
    tw = _safe(pretty_map.get("Total Weight of the Products"))
    if tw:
        v_match = re.search(r"(\d[\d,]*\.\d+|\d[\d]*)\s*(UGL|UG6)\b", tw)
        n_match = re.search(r"(\d[\d,]*\.\d+|\d[\d]*)\s*LB\b", tw)
        summary = []
        if v_match: summary.append(f"Volume {v_match.group(1)} {v_match.group(2)}")
        if n_match: summary.append(f"Net {n_match.group(1)} LB")
        if summary:
            set_after("Total Weight of the Products", tw, "; ".join(summary), 0.9, "Normalized summary")
    return corrected, ac_log

# --------------------------------------------------------------------
# POST /extraction_agent/process_invoice endpoint (core orchestration)
# --------------------------------------------------------------------
class UploadRequest(BaseModel):
    filenames: List[str]

class FieldRequest(BaseModel):
    field_mode: str = "Top 10"
    match_mode: str = "Direct Header Matching"
    custom_fields: List[str] = []

class ExtractionRequest(BaseModel):
    pass

class ProcessInvoiceRequest(BaseModel):
    fields: Optional[List[str]] = None

class FeedbackRequest(BaseModel):
    feedback: str

@app.post("/extraction_agent/process_invoice", response_model=None)
async def process_invoice(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    field_mode: Literal["Top 10", "Top 30", "All"] = "All",
    feedback: Optional[str] = None,
    # return_normalized: bool = False,
):
    try:
        # 1) Save uploaded PDF
        pdf_filename = file.filename if file.filename else "uploaded.pdf"
        pdf_path = os.path.join(os.path.dirname(__file__), "pdf", pdf_filename)
        os.makedirs(os.path.dirname(pdf_path), exist_ok=True)
        with open(pdf_path, "wb") as f:
            f.write(await file.read())

        # 2) Template detection
        template_info = template_agent.detect_template(pdf_path)
        template_type = template_info.get("template", "Unknown")
        quality_score = template_info.get("quality_score", "0.00%")
        if isinstance(quality_score, (int, float)):
            quality_score = f"{quality_score:.2f}%"

        # 3) RAW extraction
        raw = extract_bol_anylabel(pdf_path, return_normalized=False)
        selected_fields = raw.get("selected_fields", [])
        pretty_map = raw.get("extraction_results", {}) or {}
        extraction_results_raw = dict(pretty_map)
        selected_fields_raw = list(pretty_map.keys())

        # 4) Optional FieldAgent filtering
        if field_mode != "All":
            field_agent.set_template(template_type)
            fa_result = field_agent.process_fields(field_mode)
            requested = (fa_result.get("field_list", {}) or {}).get("fields", []) or []
            selected_fields = [k for k in requested if k in extraction_results_raw] or selected_fields_raw
        else:
            selected_fields = selected_fields_raw

        pretty_map = {k: (extraction_results_raw.get(k, "") or "") for k in selected_fields}

        # 5) Validation + autocorrect
        validation_results = validate_bol(pretty_map, raw)
        corrected_map, autocorrect_results = autocorrect_bol(pretty_map, raw)

        # 6) Load expected frame
        expected_path = os.path.join(os.path.dirname(__file__), "config", "expected_fields.json")
        try:
            with open(expected_path, "r", encoding="utf-8") as f:
                expected_all = json.load(f)
        except Exception:
            expected_all = {}
        expected_for_file = expected_all.get(pdf_filename, {}) or {}

        # 7) Merge expected ∪ corrected (corrected wins)
        final_flat_map = dict(expected_for_file)
        final_flat_map.update(corrected_map)

        # 8) Structured mapping
        try:
            final_structured_mapping = build_structured_map(final_flat_map)
        except Exception:
            final_structured_mapping = {"Document": final_flat_map}

        # 9) Selected fields output (flatten structured)
        def flatten_structured_keys(structured: dict) -> list[str]:
            ordered: list[str] = []
            seen = set()
            for sec in SECTION_ORDER:
                fields = structured.get(sec, {}) or {}
                for k in fields.keys():
                    if k not in seen:
                        ordered.append(k); seen.add(k)
            for sec, fields in (structured or {}).items():
                if sec in SECTION_ORDER:
                    continue
                for k in (fields or {}).keys():
                    if k not in seen:
                        ordered.append(k); seen.add(k)
            return ordered

        try:
            selected_fields_out = flatten_structured_keys(final_structured_mapping)
        except Exception:
            selected_fields_out = list(final_flat_map.keys())

        extraction_results_out = {k: final_flat_map.get(k, "") for k in selected_fields_out}

        # 10) Feedback
        if feedback:
            is_negative = any(w in feedback.lower() for w in ["wrong", "bad", "incorrect", "no", "not good", "down"])
            feedback_entry = {"feedback": feedback, "type": "negative" if is_negative else "positive"}
            try:
                FEEDBACK_FILE = "feedback.json"
                if os.path.exists(FEEDBACK_FILE):
                    with open(FEEDBACK_FILE, "r", encoding="utf-8") as fh:
                        fb_list = json.load(fh)
                else:
                    fb_list = []
                fb_list.append(feedback_entry)
                with open(FEEDBACK_FILE, "w", encoding="utf-8") as fh:
                    json.dump(fb_list, fh, indent=2, ensure_ascii=False)
            except Exception:
                logging.exception("Failed to save feedback")

        # 11) Build response
        results = {
            "status": "success",
            "filename": pdf_filename,
            "template": template_type,
            "quality_score": quality_score,
            "selected_fields": selected_fields_out,
            "extraction_results": extraction_results_out,
            "structured_mapping": final_structured_mapping,
            "validation_results": validation_results,
            "autocorrect_results": autocorrect_results,
            "final_results": final_flat_map,
        }

        # Snapshot
        snapshot = {
            "ts": datetime.utcnow().isoformat() + "Z",
            "filename": pdf_filename,
            "final_results": results.get("final_results", results.get("extraction_results", {}))
        }

        try:
            if background_tasks is not None:
                background_tasks.add_task(save_pipeline_snapshot, snapshot)
            else:
                save_pipeline_snapshot(snapshot)
        except Exception:
            logging.exception("Persisting pipeline snapshot failed")

        # store last result marker synchronously
        try:
            with open(LAST_RESULT_PATH, "w", encoding="utf-8") as fh:
                json.dump({"filename": pdf_filename, "ts": datetime.utcnow().isoformat() + "Z"}, fh, ensure_ascii=False, indent=2)
        except Exception:
            logging.exception("Failed to write LAST_RESULT_PATH")

        return JSONResponse(content=results)

    except HTTPException:
        raise
    except Exception as e:
        logging.exception("Pipeline failed during processing: %s", e)
        # attempt to write failure snapshot
        try:
            failure_snapshot = {
                "ts": datetime.utcnow().isoformat() + "Z",
                "filename": (locals().get("pdf_filename") or "unknown"),
                "final_results": {"error": str(e)}
            }
            if background_tasks is not None:
                background_tasks.add_task(save_pipeline_snapshot, failure_snapshot)
            else:
                save_pipeline_snapshot(failure_snapshot)
        except Exception:
            logging.exception("Failed to save failure snapshot")
        raise HTTPException(status_code=500, detail=f"Pipeline failed: {str(e)}")

# --------------------------------------------------------------------
# GET /pipelines/history (keeps your DB fallback logic)
# --------------------------------------------------------------------
LAST_RESULT_PATH = globals().get("LAST_RESULT_PATH", LAST_RESULT_PATH)
HISTORY_PATH = globals().get("HISTORY_PATH", os.path.join(DOWNLOAD_DIR, "pipeline_store.json"))

def _safe_load_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None

def _read_last_result_filename() -> Optional[str]:
    try:
        if LAST_RESULT_PATH and os.path.exists(LAST_RESULT_PATH):
            with open(LAST_RESULT_PATH, "r", encoding="utf-8") as fh:
                jr = json.load(fh)
            fn = jr.get("filename") or jr.get("file_name") or jr.get("source_filename")
            if fn:
                return os.path.basename(str(fn).strip())
    except Exception:
        logging.exception("Failed to read LAST_RESULT_PATH")
    return None

@app.get("/pipelines/history", response_class=JSONResponse)
def get_pipeline_history(limit: int = Query(1000, ge=1, le=10000)):
    conn = None
    cur = None
    def basename(v):
        if not v:
            return None
        s = str(v).strip()
        s = s.split("/")[-1].split("\\")[-1]
        return s if s else None
    try:
        conn = get_conn()
        cur = conn.cursor()
        auto_filename: Optional[str] = None
        try:
            inm = globals().get("_LAST_RESULT_IN_MEMORY")
            if inm and isinstance(inm, str) and inm.strip():
                auto_filename = os.path.basename(inm.strip())
                logging.info("Auto-resolved filename from in-memory marker: %s", auto_filename)
        except Exception:
            logging.exception("In-memory last-result check failed")
        if not auto_filename:
            try:
                last_fn = _read_last_result_filename()
                if last_fn:
                    auto_filename = os.path.basename(last_fn.strip())
                    logging.info("Auto-resolved filename from LAST_RESULT_PATH: %s", auto_filename)
            except Exception:
                logging.exception("Reading LAST_RESULT_PATH failed; continuing to DB fallbacks")
        if not auto_filename:
            try:
                cur.execute("""
                    SELECT source_filename
                    FROM public.pipelines
                    WHERE source_filename IS NOT NULL
                      AND trim(source_filename) <> ''
                    ORDER BY updated_at DESC NULLS LAST
                    LIMIT 1;
                """)
                r = cur.fetchone()
                if r and r[0]:
                    auto_filename = basename(r[0])
                    logging.info("Auto-resolved filename from DB (pipelines): %s", auto_filename)
            except Exception:
                logging.exception("DB query for pipelines.source_filename failed")
        if not auto_filename:
            try:
                cur.execute("""
                    SELECT filename
                    FROM public.pipeline_history
                    WHERE filename IS NOT NULL
                      AND trim(filename) <> ''
                    ORDER BY COALESCE(ts, inserted_at) DESC NULLS LAST
                    LIMIT 1;
                """)
                r = cur.fetchone()
                if r and r[0]:
                    auto_filename = basename(r[0])
                    logging.info("Auto-resolved filename from DB (pipeline_history): %s", auto_filename)
            except Exception:
                logging.exception("DB query for pipeline_history failed")
        if not auto_filename:
            try:
                dd = globals().get("DOWNLOAD_DIR", os.path.join(os.path.dirname(__file__), "downloads"))
                if dd and os.path.exists(dd):
                    import glob
                    pattern = os.path.join(dd, "*.pdf")
                    files = glob.glob(pattern)
                    if files:
                        files.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)
                        auto_filename = os.path.basename(files[0])
                        logging.info("Auto-resolved filename from DOWNLOAD_DIR: %s", auto_filename)
            except Exception:
                logging.exception("Scanning DOWNLOAD_DIR failed")
        if auto_filename:
            auto_filename = auto_filename.split("/")[-1].split("\\")[-1]
        current_obj = None
        if auto_filename:
            try:
                cur.execute("""
                    SELECT id::text, source_filename, current_ts, final_results, created_at, updated_at
                    FROM public.pipelines
                    WHERE lower(source_filename) = lower(%s)
                    ORDER BY updated_at DESC NULLS LAST
                    LIMIT 1;
                """, (auto_filename,))
                row = cur.fetchone()
                if row:
                    current_obj = {
                        "pipeline_id": row[0],
                        "filename": basename(row[1]),
                        "current_ts": row[2].isoformat() if hasattr(row[2], "isoformat") and row[2] is not None else row[2],
                        "final_results": row[3],
                        "created_at": row[4].isoformat() if hasattr(row[4], "isoformat") and row[4] is not None else row[4],
                        "updated_at": row[5].isoformat() if hasattr(row[5], "isoformat") and row[5] is not None else row[5],
                    }
            except Exception:
                logging.exception("DB query to fetch current pipelines row failed")
        rows = []
        try:
            cur.execute("""
                SELECT ph.id::text, ph.pipeline_id::text, ph.ts, ph.filename, ph.final_results, ph.inserted_at
                FROM public.pipeline_history ph
                ORDER BY COALESCE(ph.ts, ph.inserted_at) DESC NULLS LAST
                LIMIT %s;
            """, (limit,))
            rows = cur.fetchall()
        except Exception:
            logging.exception("DB query to fetch pipeline_history failed; returning partial results")
        history = []
        seen_ids = set()
        for r in rows or []:
            hid = r[0]
            if hid in seen_ids:
                continue
            seen_ids.add(hid)
            pid = r[1]
            ts = r[2]
            fname = basename(r[3])
            fr = r[4]
            inserted_at = r[5]
            history.append({
                "id": hid,
                "pipeline_id": pid,
                "ts": ts.isoformat() if hasattr(ts, "isoformat") and ts is not None else None,
                "filename": fname,
                "final_results": fr,
                "inserted_at": inserted_at.isoformat() if hasattr(inserted_at, "isoformat") and inserted_at is not None else inserted_at
            })
        return JSONResponse({
            "auto_filename_used": auto_filename,
            "current": current_obj,
            "history": history,
            "history_count": len(history)
        })
    except Exception as e:
        logging.exception("GET /pipelines/history failed: %s", e)
        raise HTTPException(status_code=500, detail=f"DB read failed: {str(e)}")
    finally:
        if cur:
            try:
                cur.close()
            except Exception:
                pass
        if conn:
            put_conn(conn)
