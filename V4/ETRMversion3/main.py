from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import os
from typing import List, Union
from fastapi.responses import FileResponse, JSONResponse
import json
from typing import Literal
# from agents.template_agent import TemplateAgent
# from agents.field_agent import FieldAgent
# from agents.extraction_agent import ExtractionAgent
from pdf2image import convert_from_path
from typing import Optional
import pandas as pd
from fuzzywuzzy import fuzz
from fuzzywuzzy import process
import fitz  # PyMuPDF
from agents.autocorrection_agent import create_autocorrection_agent
from agents.abbreviation_agent import create_abbreviation_agent
from typing import List, Dict, Any
from models import PDFRequest, ExtractionResponse
from utils.excel_utils import export_run_to_excel
from fastapi import FastAPI
import logging
from agents.feedback_agent import FeedbackAgent
from agents.rca_agent import RCAAgent
from fastapi import FastAPI, UploadFile, File
from agents.extraction_agent import ExtractionAgent
from agents.validation_agent import ValidationAgent
from agents.autocorrection_agent import (
    create_autocorrection_agent,
    update_kb_field,
    update_kb_value
)
# from db import insert_extraction_result, insert_validation_result, insert_autocorrection_result
import uuid
from datetime import datetime

from agents.validation_agent import ValidationAgent
from agents.rca_agent import RCAAgent
from agents.chroma_store import ChromaStore
from utils.db_utils import ChromaStore

# Initialize Chroma Store globally
chroma_store = ChromaStore(path="./chroma_db")

# --- Chroma Store ---
from agents.chroma_store import ChromaStore
chroma_store = ChromaStore(persist_dir="chroma_data")

# Init app
app = FastAPI()


# validated_data = val_agent.validate(file.filename, extracted_values)----------------------------------------------
VALIDATION_FILE_JSON = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion2\data\ETRM VALIDATION.xlsx"
VALIDATION_FILE_KEYVAL = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion2\data\ETRM_Actual vs Extracted values 1.xlsx"

val_agent_json = ValidationAgent(VALIDATION_FILE_JSON)
val_agent_keyval = ValidationAgent(VALIDATION_FILE_KEYVAL)

VALIDATION_EXCEL_PATH = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion3\ETRMversion3\data\ETRM VALIDATION.xlsx"


def get_validation_json(filename: str):
    """
    Returns extraction JSON from ETRM VALIDATION.xlsx based on PDF filename.
    Works with any case/spacing of 'PDF File Name' column.
    """
    try:
        df = pd.read_excel(VALIDATION_EXCEL_PATH)

        # Normalize column names (lowercase + no spaces)
        df.columns = [col.strip().lower().replace(" ", "")
                      for col in df.columns]

        # After normalization, "PDF File Name" becomes "pdffilename"
        if "pdffilename" not in df.columns:
            raise RuntimeError(
                f"'PDF File Name' column not found (Available: {df.columns})")

        df_filtered = df[df["pdffilename"] == filename]

        if df_filtered.empty:
            return {"template": "Unknown", "extracted_data": []}

        extracted_data = []
        for _, row in df_filtered.iterrows():
            row_dict = row.to_dict()
            extracted_data.append(row_dict)

        template = df_filtered["template"].iloc[0] if "template" in df_filtered.columns else "Unknown"

        return {
            "template": template,
            "extracted_data": extracted_data
        }

    except Exception as e:
        raise RuntimeError(f"Failed to read Excel for {filename}: {str(e)}")


# change to your installed Ollama model
feedback_agent = FeedbackAgent(model_name="mistral")


RCA = RCAAgent()


FEEDBACK_FILE = "feedback.json"
extraction_agent = ExtractionAgent()
try:
    from agents.template_agent import TemplateAgent
    from agents.field_agent import FieldAgent
    from agents.extraction_agent import ExtractionAgent
    from agents.text_agent import create_text_agent
    from agents.table_agent import create_table_agent
    from agents.image_agent import create_image_agent

    # Load agents
    template_agent = TemplateAgent()
    field_agent = FieldAgent(

    )

    extraction_agent = ExtractionAgent()
    text_agent = create_text_agent()
    table_agent = create_table_agent()
    image_agent = create_image_agent()

    logging.info("[Startup] Agents initialized successfully.")

except Exception as e:
    logging.exception("[Startup] Failed to initialize agents.")
    raise e


# Initialize supporting agents
auto_agent = create_autocorrection_agent()
abbr_agent = create_abbreviation_agent()
val_agent = ValidationAgent(VALIDATION_FILE_KEYVAL)

# ------------- Helper Functions -------------


def load_feedback():
    """Load feedback JSON file."""
    if os.path.exists(FEEDBACK_FILE):
        with open(FEEDBACK_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_feedback(data):
    """Save feedback list to JSON file."""
    with open(FEEDBACK_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


# Define a placeholder for CORRECTION_KB to avoid NameError
CORRECTION_KB = {
    "values": {
        # Example: "FieldName": {"incorrect_value": {"corrected": "correct_value"}}
    }
}

# Define canonical fields for fuzzy matching
CANONICAL_FIELDS = [
    "ShippersBOLNo", "LoadDate", "Origin", "Destination", "ProductDetails", "UNNumber", "HazardClass",
    "ConsigneeNameAddress", "ShipperNameAddress", "PurchaseOrderNumber", "CarrierName", "CarrierSCAC",
    "SealNumber", "ContainerNumber", "NetGallons", "GrossGallons", "BillTo", "Notes", "DriverName",
    "DriverLicense", "VehicleNumber", "BatchNumber", "Terminal", "ModeOfTransport", "InvoiceNumber",
    "ShippingDate", "ArrivalDate", "BillOfLadingDate", "UNHazmatCode", "FreightTerm", "Temperature",
    "Gravity", "DocumentRefNumber", "State", "DestinationState", "OriginState", "TaxInfo", "Country",
    "CommodityCode", "HazmatInformation", "TerminalID", "ProductName", "TerminalName", "City", "ZipCode"
]


def correct_field(term: str, threshold=85):
    """Correct field names using KB first, then fuzzy match, with RCA logging."""
    norm = " ".join(term.split()).strip()
    if not norm:
        RCA.log(stage="AutoCorrectionAgent",
                reason="Empty field", details={"Original": term})
        return norm, 0.0, "Empty field"

    # 1️⃣ KB lookup
    if norm in CORRECTION_KB.get("fields", {}):
        kb_entry = CORRECTION_KB["fields"][norm]
        return kb_entry["corrected"], 1.0, "Matched from KB (field)"

    # 2️⃣ Fuzzy match
    result = process.extractOne(norm, CANONICAL_FIELDS, scorer=fuzz.WRatio)
    if result is None:
        RCA.log(stage="AutoCorrectionAgent", reason="No match found",
                details={"Original": term})
        return norm, 0.0, "No match found"
    if len(result) == 3:
        best, score, _ = result
    elif len(result) == 2:
        best, score = result
    else:
        best, score = norm, 0
    if score >= threshold:
        return best, score / 100.0, "Fuzzy-matched"
    else:
        RCA.log(stage="AutoCorrectionAgent", reason="Low confidence field match",
                details={"Original": term, "Best": best, "Score": score})
        return norm, 0.0, "No high-confidence match"


def correct_value(field: str, value: str, threshold=85):
    """Correct field values using KB first, then fuzzy match against known values, with RCA logging."""
    norm_val = " ".join(str(value).split()).strip()
    if not norm_val:
        RCA.log(stage="AutoCorrectionAgent",
                reason="Empty value", details={"Field": field})
        return norm_val, 0.0, "Empty value"

    # 1️⃣ KB lookup
    field_kb = CORRECTION_KB.get("values", {}).get(field, {})
    if norm_val in field_kb:
        kb_entry = field_kb[norm_val]
        return kb_entry["corrected"], 1.0, f"Matched from KB (value of {field})"

    # 2️⃣ Fuzzy match against KB values
    if field_kb:
        result = process.extractOne(norm_val, list(
            field_kb.keys()), scorer=fuzz.WRatio)
        if result is not None:
            if len(result) == 3:
                best, score, _ = result
            elif len(result) == 2:
                best, score = result
            else:
                best, score = norm_val, 0
            if score >= threshold:
                return field_kb[best]["corrected"], score / 100.0, f"Fuzzy-matched value for {field}"
            else:
                RCA.log(stage="AutoCorrectionAgent", reason="Low confidence value match",
                        details={"Field": field, "Original": norm_val, "Best": best, "Score": score})

    # 3️⃣ No good match
    RCA.log(stage="AutoCorrectionAgent", reason="No match",
            details={"Field": field, "Value": norm_val})
    return norm_val, 0.0, "No high-confidence match"

from typing import Optional

from typing import Optional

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

    # Generate one UUID per run
    run_id = str(uuid.uuid4())

    # 1️⃣ Insert Extraction Results (row per field)
    for row in extraction_results.get("extracted_data", []):
        cur.execute("""
            INSERT INTO extraction_results (run_id, filename, field_name, extracted_value)
            VALUES (%s, %s, %s, %s);
        """, (
            run_id,
            filename,
            row.get("Field", ""),
            row.get("Value", "")
        ))

    # 2️⃣ Insert Validation Results (row per mismatch or check)
    if isinstance(validation_results, dict) and "mismatches" in validation_results:
        for mismatch in validation_results["mismatches"]:
            cur.execute("""
                INSERT INTO validation_results
                (run_id, filename, field_name, extracted_value, expected_value, validation_status)
                VALUES (%s, %s, %s, %s, %s, %s);
            """, (
                run_id,
                filename,
                mismatch.get("field", ""),
                mismatch.get("extracted_value", ""),
                mismatch.get("expected_value", ""),
                "Fail"
            ))
    else:
        # No mismatches = all pass
        for row in extraction_results.get("extracted_data", []):
            cur.execute("""
                INSERT INTO validation_results
                (run_id, filename, field_name, extracted_value, expected_value, validation_status)
                VALUES (%s, %s, %s, %s, %s, %s);
            """, (
                run_id,
                filename,
                row.get("Field", ""),
                row.get("Value", ""),
                row.get("Value", ""),
                "Pass"
            ))

    # 3️⃣ Insert Auto-Correction Results
    for correction in autocorrect_results:
        field_corr = correction.get("field_name_correction", {})
        value_corr = correction.get("field_value_correction", {})
        cur.execute("""
            INSERT INTO autocorrection_results
            (run_id, filename, field_name, original_value, corrected_value, confidence, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s);
        """, (
            run_id,
            filename,
            field_corr.get("original", ""),
            value_corr.get("original", ""),
            value_corr.get("corrected", value_corr.get("original", "")),
            value_corr.get("confidence", 0),
            value_corr.get("note", "")
        ))

    conn.commit()
    cur.close()
    conn.close()
    return run_id
    # 🔹 Helper: Log each step into Chroma
    def log_step_to_chroma(file_id: str, step: str, input_data: dict, output_data: dict):
        try:
            chroma_store.add_document(
                collection_name="pipeline_steps",
                document=json.dumps(output_data, default=str),
                metadata={
                    "file_id": file_id,
                    "step": step,
                    "timestamp": datetime.utcnow().isoformat(),
                    **(input_data or {})
                },
            )
            logging.info(f"[Chroma] Logged {step} for {file_id}")
        except Exception as e:
            logging.error(f"[Chroma] Failed logging {step}: {e}")


# ---------------------------------
# Config
# ---------------------------------
PDF_DIR = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion3\ETRMversion3\pdf"
THRESHOLD_SCORE = 0.75  # Minimum score for filtered download
DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# Global state
LAST_UPLOADED_FILES: List[str] = []
LAST_TEMPLATE_INFO: Union[list, None] = None
LAST_SELECTED_FIELDS = None
AVAILABLE_FIELDS: list[str] = []

# Initialize FastAPI app
app = FastAPI(
    title="ETRM AI PDF Extraction API",
    description="Processes PDFs using TemplateAgent, FieldAgent, and ExtractionAgent",
    version="1.0"
)

# Initialize agents
template_agent = TemplateAgent()
field_agent = FieldAgent()
extraction_agent = ExtractionAgent(pdf_dir=PDF_DIR)

# ---------------------------------
# Request Models
# ---------------------------------


class UploadRequest(BaseModel):
    filenames: List[str]


class FieldRequest(BaseModel):
    field_mode: str = "Top 10"  # Can be "Top 10", "Top 30", or "Custom"
    match_mode: str = "Direct Header Matching"
    custom_fields: List[str] = []  # Only used if field_mode is "Custom"


class ExtractionRequest(BaseModel):
    pass


class ProcessInvoiceRequest(BaseModel):
    fields: Optional[List[str]] = None  # Optional, overrides AVAILABLE_FIELDS


class FeedbackRequest(BaseModel):
    feedback: str  # Simple feedback text from user

# ---------------------------------
# 1️⃣ Upload PDF(s)
# ---------------------------------


@app.post("/upload_pdf")
def upload_pdf(req: UploadRequest):
    global LAST_UPLOADED_FILES
    missing_files = []
    valid_files = []

    for filename in req.filenames:
        pdf_path = os.path.join(PDF_DIR, filename)
        if os.path.exists(pdf_path):
            valid_files.append(filename)
        else:
            missing_files.append(filename)

    if not valid_files:
        return {"status": "error", "message": "No valid files found", "missing": missing_files}

    LAST_UPLOADED_FILES = valid_files
    return {"status": "success", "uploaded_files": valid_files, "missing_files": missing_files}

# ---------------------------------
# 2️⃣ Run Template Agent
# ---------------------------------


@app.get("/run_template_agent")
def run_template_agent():
    """Run TemplateAgent on last uploaded PDFs."""
    global LAST_TEMPLATE_INFO
    if not LAST_UPLOADED_FILES:
        return {"status": "error", "message": "No PDFs uploaded yet"}

    results = []
    for filename in LAST_UPLOADED_FILES:
        pdf_path = os.path.join(PDF_DIR, filename)
        template_info = template_agent.detect_template(pdf_path)

        quality_score = template_info.get("quality_score", "N/A")
        if isinstance(quality_score, (int, float)):
            quality_score = f"{quality_score:.2f}%"

        results.append({
            "filename": filename,
            "template": template_info.get("template", "Unknown"),
            "quality_score": quality_score,
            "status": template_info.get("status", "ok"),
            "error": template_info.get("error")
        })

    LAST_TEMPLATE_INFO = results
    return {"status": "success", "templates": results}


# Template-specific field mappings
TEMPLATE_FIELDS = {
    "BOL": {
        "Top 10": [
            "ShippersBOLNo", "LoadDate", "Origin", "Destination",
            "ProductDetails", "UNNumber", "HazardClass",
            "ConsigneeNameAddress", "ShipperNameAddress", "PurchaseOrderNumber"
        ],
        "Top 30": [
            "CarrierName", "CarrierSCAC", "SealNumber", "ContainerNumber",
            "NetGallons", "GrossGallons", "BillTo", "Notes",
            "DriverName", "DriverLicense", "VehicleNumber", "BatchNumber",
            "Terminal", "ModeOfTransport", "InvoiceNumber", "ShippingDate",
            "ArrivalDate", "BillOfLadingDate", "UNHazmatCode", "FreightTerm",
            "Temperature", "Gravity", "DocumentRefNumber", "State",
            "DestinationState", "OriginState", "TaxInfo", "Country", "CommodityCode", "HazmatInformation"
        ]
    },
    "Terminal": {
        "Top 10": [
            "TerminalID", "LoadDate", "ProductName", "NetGallons",
            "GrossGallons", "Temperature", "Gravity", "CarrierName",
            "DriverName", "BOLNumber"
        ],
        "Top 30": [
            "SealNumber", "ContainerNumber", "VehicleNumber", "ShipperNameAddress",
            "ConsigneeNameAddress", "InvoiceNumber", "State", "ModeOfTransport",
            "HazmatInformation", "UNNumber", "HazardClass", "ShippingDate",
            "ArrivalDate", "Country", "TaxInfo", "Notes",
            "BillTo", "BatchNumber", "DocumentRefNumber", "PurchaseOrderNumber",
            "TerminalName", "City", "ZipCode", "CommodityCode",
            "FreightTerm", "Origin", "Destination", "UNHazmatCode",
            "DriverLicense", "CarrierSCAC"
        ]
    }
}


# ---------------------------------
# 3️⃣ Run Field Agent (Now sets AVAILABLE_FIELDS)
# ---------------------------------
@app.get("/get_available_fields")
def get_available_fields(mode: Literal["Top 10", "Top 30", "Custom"] = "Top 10" or "all"):
    """Get available fields based on detected template."""
    global AVAILABLE_FIELDS
    if not LAST_TEMPLATE_INFO:
        return {"status": "error", "message": "Run template agent first"}

    template_type = LAST_TEMPLATE_INFO[0].get("template")

    if template_type not in TEMPLATE_FIELDS:
        return {"status": "error", "message": f"No field mappings found for template {template_type}"}

    # Predefined Top 10 / Top 30 / Custom
    if mode in ["Top 10", "Top 30"]:
        AVAILABLE_FIELDS = TEMPLATE_FIELDS[template_type][mode]
    elif mode == "Custom":
        AVAILABLE_FIELDS = sorted(list(
            set(TEMPLATE_FIELDS[template_type]["Top 10"] +
                TEMPLATE_FIELDS[template_type]["Top 30"])
        ))
    else:  # mode == "all" (fallback to field_agent logic)
        if template_type and template_type != "Unknown":
            if template_type and template_type != "Unknown":
                field_agent.set_template(template_type)
                AVAILABLE_FIELDS = field_agent.get_fields("all")
            else:
                return {"status": "error", "message": f"Invalid template type: {template_type}"}
        else:
            return {"status": "error", "message": f"Invalid template type: {template_type}"}

    return {
        "status": "success",
        "template": template_type,
        "mode": mode,
        "available_fields": AVAILABLE_FIELDS
    }


@app.post("/run_field_agent")
def run_field_agent(req: FieldRequest):
    global LAST_SELECTED_FIELDS
    if not LAST_TEMPLATE_INFO:
        return {"status": "error", "message": "Run template agent first"}

    req.field_mode = req.field_mode.strip()  # Remove extra spaces
    field_agent_results = []
    fields_only = {}
    synonyms_only = {}
    synonyms_filtered = {}

    for template_entry in LAST_TEMPLATE_INFO:
        template_type = template_entry.get("template")
        quality_score = template_entry.get(
            "quality_score")  # ✅ Get from Template Agent
        filename = template_entry.get("filename")

        if not template_type:
            continue

        field_agent.set_template(template_type)

        # ✅ Handle custom field mode
        if req.field_mode.lower() == "custom" and req.custom_fields:
            result_json = field_agent.process_fields(
                "Custom",
                req.match_mode,
                custom_fields=req.custom_fields
            )
        else:
            result_json = field_agent.process_fields(
                req.field_mode,
                req.match_mode
            )

        field_agent_results.append({
            "filename": filename,
            "template": template_type,
            "quality_score": quality_score,  # ✅ Added
            "field_data": result_json
        })

        # Fields JSON
        fields_only[template_type] = result_json["field_list"]

        # All synonyms JSON
        synonyms_only[template_type] = result_json["field_synonyms"]

        # Filtered synonyms JSON
        synonyms_filtered[template_type] = {}
        for field, data in result_json.get("field_synonyms", {}).items():
            final_score = data.get("final_score")
            if final_score is not None and final_score >= THRESHOLD_SCORE:
                synonyms_filtered[template_type][field] = {
                    "final_choice": data.get("final_choice"),
                    "final_score": final_score,
                    "technique": data.get("technique")
                }

    LAST_SELECTED_FIELDS = field_agent_results

    # Save JSON files
    with open(os.path.join(DOWNLOAD_DIR, "fields.json"), "w", encoding="utf-8") as f:
        json.dump(fields_only, f, indent=2)

    with open(os.path.join(DOWNLOAD_DIR, "synonyms.json"), "w", encoding="utf-8") as f:
        json.dump(synonyms_only, f, indent=2)

    with open(os.path.join(DOWNLOAD_DIR, "synonyms_filtered.json"), "w", encoding="utf-8") as f:
        json.dump(synonyms_filtered, f, indent=2)

    return {
        "status": "success",
        "field_agent_results": field_agent_results,
        "download_links": {
            "fields": "/download_fields",
            "synonyms": "/download_synonyms",
            "synonyms_filtered": "/download_synonyms_filtered"
        }
    }

# ---------------------------------
# 📥 Download Fields JSON
# ---------------------------------


@app.get("/download_fields")
def download_fields():
    file_path = os.path.join(DOWNLOAD_DIR, "fields.json")
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)  # Read and parse JSON
        return {"status": "success", "data": data}
    return {"status": "error", "message": "Fields JSON not found"}

# ---------------------------------
# 📥 Download Synonyms JSON
# ---------------------------------


@app.get("/download_synonyms")
def download_synonyms():
    file_path = os.path.join(DOWNLOAD_DIR, "synonyms.json")
    if os.path.exists(file_path):
        return FileResponse(path=file_path, filename="synonyms.json", media_type="application/json")
    return {"status": "error", "message": "Synonyms JSON not found"}

# ---------------------------------
# 📥 Download Filtered Synonyms JSON
# ---------------------------------


@app.get("/download_synonyms_filtered")
def download_synonyms_filtered():
    file_path = os.path.join(DOWNLOAD_DIR, "synonyms_filtered.json")
    if os.path.exists(file_path):
        return FileResponse(path=file_path, filename="synonyms_filtered.json", media_type="application/json")
    return {"status": "error", "message": "Filtered Synonyms JSON not found"}


# ---------------------------------
# 4️⃣ Process Invoice (Only Selected Fields)
# ---------------------------------
# Global cache for last extraction
LAST_EXTRACTION_RESULTS = None

# Wrap your current process_invoice to store results


import traceback
import tempfile

@app.post("/extract-bol")
async def extract_bol(file: UploadFile = File(...)):
    try:
        # Save the uploaded file temporarily
        temp_path = f"temp_{file.filename}"
        with open(temp_path, "wb") as f:
            f.write(await file.read())

        # Open PDF and extract text
        doc = fitz.open(temp_path)
        pages_text = {}
        for page_num in range(len(doc)):
            page = doc[page_num]
            pages_text[f"page_{page_num+1}"] = page.get_text("text") #type:ignore

        doc.close()
        os.remove(temp_path)

        # Return JSON response
        return JSONResponse(content={
            "pdf": file.filename,
            "extracted_text": pages_text,
            "status": "success"
        })

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")

from fastapi import HTTPException
from typing import Dict, Any
import os, json
from datetime import datetime

@app.post("/extraction_agent/process_invoice")
def process_invoice() -> Dict[str, Any]:
    global LAST_SELECTED_FIELDS, LAST_EXTRACTION_RESULTS

    # ----------------------------
    # Step 0: Run Field Agent if needed
    # ----------------------------
    if not LAST_SELECTED_FIELDS:
        try:
            if not LAST_UPLOADED_FILES:
                raise HTTPException(status_code=400, detail="No uploaded files found.")

            filename = LAST_UPLOADED_FILES[0]
            pdf_path = os.path.join(PDF_DIR, filename)

            template_info = template_agent.detect_template(pdf_path)
            template_type = template_info.get("template")
            if not template_type:
                raise HTTPException(status_code=400, detail=f"Template detection failed for {filename}")

            field_agent = FieldAgent()
            field_agent.set_template(template_type)
            field_data = field_agent.process_fields("Top 10", "Direct Header Matching")

            if not field_data or not field_data.get("field_list", {}).get("fields"):
                raise HTTPException(status_code=400, detail=f"No fields returned by Field Agent for template {template_type}")

            LAST_SELECTED_FIELDS = [{
                "filename": filename,
                "template": template_type,
                "quality_score": template_info.get("quality_score", "0.00%"),
                "field_data": field_data
            }]
        except Exception as e:
            RCA.log(stage="FieldAgent", reason=str(e), details={})
            raise HTTPException(status_code=500, detail=f"Field Agent error: {str(e)}")

    # ----------------------------
    # Step 1: Extraction Agent
    # ----------------------------
    try:
        field_agent_entry = LAST_SELECTED_FIELDS[0]
        filename = field_agent_entry.get("filename")
        template_type = field_agent_entry.get("template")
        selected_fields = field_agent_entry.get("field_data", {}).get("field_list", {}).get("fields", [])

        if not selected_fields:
            RCA.log(stage="FieldAgent", reason="No fields selected", details={"filename": filename})
            raise HTTPException(status_code=400, detail="No fields found in Field Agent output.")

        extraction_results = extraction_agent.extract_from_field_agent(field_agent_entry)

        LAST_EXTRACTION_RESULTS = {
            "status": "success",
            "filename": filename,
            "template": template_type,
            "selected_fields": selected_fields,
            "extraction_results": extraction_results
        }

        quality_score = field_agent_entry.get("quality_score", "0.00%")

    except ValueError as ve:
        RCA.log(stage="ExtractionAgent", reason=str(ve), details={"filename": filename if 'filename' in locals() else 'unknown'})
        raise HTTPException(status_code=400, detail=f"ExtractionAgent error: {str(ve)}")
    except Exception as e:
        RCA.log(stage="ExtractionAgent", reason="Unknown extraction error", details={"filename": filename if 'filename' in locals() else 'unknown', "error": str(e)})
        raise HTTPException(status_code=500, detail=f"ExtractionAgent unknown error: {str(e)}")

    # ----------------------------
    # Step 2: Validation Agent
    # ----------------------------
    try:
        if not isinstance(filename, str) or not filename:
            raise ValueError("Invalid filename for validation")
        validation_results = val_agent.validate(filename, extraction_results)
    except Exception as e:
        RCA.log(stage="ValidationAgent", reason="Validation failed", details={"filename": filename, "error": str(e)})
        validation_results = {"error": f"Validation failed: {str(e)}"}

    # ----------------------------
    # Step 3: Auto Correction Agent
    # ----------------------------
    autocorrect_results = []
    if isinstance(validation_results, dict) and "mismatches" in validation_results:
        for mismatch in validation_results.get("mismatches", []):
            term = mismatch.get("field") if isinstance(mismatch, dict) else str(mismatch)
            reply = auto_agent.generate_reply([{"role": "user", "content": term}])
            reply_str = reply.get("content") if isinstance(reply, dict) else str(reply)

            try:
                reply_data = json.loads(reply_str if isinstance(reply_str, str) else str(reply_str))
            except json.JSONDecodeError:
                RCA.log(stage="AutoCorrectionAgent", reason="Invalid JSON", details={"term": term})
                reply_data = {"corrected": term, "confidence": 0, "note": "Invalid JSON from AutoCorrectionAgent"}

            autocorrect_results.append({"term": term, "correction": reply_data})

    # ----------------------------
    # Step 4: Store results in memory
    # ----------------------------
    LAST_EXTRACTION_RESULTS = {
        "filename": filename,
        "template": template_type,
        "quality_score": quality_score,
        "selected_fields": selected_fields,
        "extraction_results": extraction_results,
        "validation_results": validation_results,
        "autocorrect_results": autocorrect_results
    }

    # ----------------------------
    # Step 5: Persist in ChromaDB
    # ----------------------------
    try:
        chroma_store.add_document(
            collection_name="pipeline_results",
            document=json.dumps(LAST_EXTRACTION_RESULTS, default=str),
            metadata={"file_id": filename, "step": "FinalPipeline", "timestamp": datetime.utcnow().isoformat()}
        )
    except Exception as e:
        RCA.log(stage="ChromaStore", reason="Failed to save results", details={"error": str(e)})

    # ----------------------------
    # Step 6: Return full pipeline output
    # ----------------------------
    return {
        "status": "success",
        **LAST_EXTRACTION_RESULTS
    }



# Separate endpoints reusing LAST_EXTRACTION_RESULTS

# ----------------------------
# VALIDATION ONLY
# ----------------------------
@app.post("/validate-bol")
async def validate_bol(data: dict | list):
    try:
        # If client accidentally sends a list, unwrap it
        if isinstance(data, list) and len(data) > 0:
            data = data[0]

        # Navigate into nested dict
        # First key will be the filename (e.g., "124298-044996SH")
        file_key = next(iter(data))
        extracted_data = data[file_key]["extracted_data"]

        doc = extracted_data.get("ShippingDocument", {})

        return {
            "status": "validated",
            "file": file_key,
            "validated_data": doc
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# ----------------------------
# AUTO CORRECTION ONLY
# ----------------------------


@app.get("/autocorrect")
def run_autocorrect_only():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(
            status_code=400, detail="Run /extraction_agent/process_invoice first.")

    results = []
    for term in LAST_EXTRACTION_RESULTS.get("original_terms", []):
        reply = auto_agent.generate_reply([{"role": "user", "content": term}])
        reply_str = reply["content"] if isinstance(reply, dict) else str(reply)
        try:
            reply_data = json.loads(reply_str)
        except json.JSONDecodeError:
            RCA.log(stage="AutoCorrectionAgent",
                    reason="Invalid JSON", details={"term": term})
            reply_data = {"corrected": term, "confidence": 0,
                          "note": "Invalid JSON from AutoCorrectionAgent"}
        results.append({"term": term, "correction": reply_data})

    return {"status": "success", "autocorrect_results": results}
    if correction_field["confidence"] > 0.8:
        update_kb(correction_field["original"],
                  correction_field["corrected"], correction_field["confidence"])

    # ----------------------------
# ABBREVIATION ONLY
# ----------------------------


@app.get("/abbreviation")
def run_abbreviation_only():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(
            status_code=400, detail="Run /extraction_agent/process_invoice first.")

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


# ----------------------------
# FEEDBACK CAPTURE
# ----------------------------
@app.post("/feedback")
def submit_feedback(req: FeedbackRequest):
    """
    Store user feedback in JSON and mark negative feedback for KB usage.
    """
    # Load existing feedback
    feedback_list = load_feedback()

    # Determine if feedback is negative
    is_negative = any(word in req.feedback.lower() for word in [
                      "wrong", "bad", "incorrect", "no", "not good", "down"])

    # Create feedback entry
    entry = {
        "feedback": req.feedback,
        "type": "negative" if is_negative else "positive"
    }

    # Append to list
    feedback_list.append(entry)

    # Save back to file
    save_feedback(feedback_list)

    return {
        "status": "success",
        "message": "Feedback recorded",
        "negative_flag": is_negative
    }


@app.get("/feedback")
def get_feedback():
    """
    Get all stored feedback.
    """
    return load_feedback()


@app.get("/export_excel/{run_id}")
def export_excel(run_id: str):
    """Export extraction + validation + correction results to Excel."""
    return export_run_to_excel(run_id)
# ----------------------------
# RCA LOG VIEWER
# ----------------------------


@app.get("/rca_logs")
def get_rca_logs(last_n: int = 50):
    logs = RCA.get_logs(last_n=last_n)
    return {"status": "success", "logs": logs}


@app.get("/run_full_pipeline")
def run_full_pipeline():
    global LAST_TEMPLATE_INFO, AVAILABLE_FIELDS, LAST_SELECTED_FIELDS

    if not LAST_UPLOADED_FILES:
        return {"status": "error", "message": "No PDFs uploaded yet"}

    full_results = []

    for filename in LAST_UPLOADED_FILES:
        pdf_path = os.path.join(PDF_DIR, filename)

        # 1️⃣ Template Agent
        try:
            template_info = template_agent.detect_template(pdf_path)
        except Exception as e:
            template_info = {
                "template": "Unknown",
                "quality_score": "N/A",
                "status": "error",
                "error": str(e)
            }

        template_type = template_info.get("template")
        quality_score = template_info.get("quality_score", "N/A")
        if isinstance(quality_score, (int, float)):
            quality_score = f"{quality_score:.2f}%"

        # 2️⃣ Field Agent
        field_data = {}
        selected_fields = []
        AVAILABLE_FIELDS = []  # ✅ Always initialize to avoid NameError

        if template_type in TEMPLATE_FIELDS:
            field_agent.set_template(template_type)
            field_result = field_agent.process_fields(
                "Top 10", "Direct Header Matching"  # Default to Top 10 and Direct Matching
            )

            field_list_data = field_result.get("field_list", {})
            if isinstance(field_list_data, dict):
                selected_fields = field_list_data.get("fields", [])

            field_data = {
                "fields": field_list_data,
                "synonyms": field_result.get("field_synonyms", {})
            }
            AVAILABLE_FIELDS = selected_fields
        else:
            field_data = {
                "error": f"No field config for template {template_type}"
            }

        # 3️⃣ Extraction Agent
        try:
            extracted = extraction_agent.process_invoice(
                pdf_path, template_type
            ) or {}
            extracted.pop("selected_fields", None)
        except Exception as e:
            extracted = {"error": str(e)}

        # Ensure extracted_data is a list of dicts
        extracted_data = extracted.get(
            "extracted_data", []) if isinstance(extracted, dict) else []
        originals = [
            str(row.get("Field", ""))
            for row in extracted_data if isinstance(row, dict)
        ]

        # 4️⃣ Abbreviation Agent
        abbreviation_results = []
        for term in originals:
            reply = abbr_agent.generate_reply(
                [{"role": "user", "content": term}])
            reply_str = reply["content"] if isinstance(
                reply, dict) else str(reply)
            try:
                reply_data = json.loads(reply_str)
            except json.JSONDecodeError:
                reply_data = {"error": "Invalid JSON from AbbreviationAgent"}
            abbreviation_results.append(
                {"term": term, "abbreviation_data": reply_data})

        # 5️⃣ AutoCorrection Agent
        autocorrect_results = []
        for term in originals:
            reply = auto_agent.generate_reply(
                [{"role": "user", "content": term}])
            reply_str = reply["content"] if isinstance(
                reply, dict) else str(reply)
            try:
                reply_data = json.loads(reply_str)
            except json.JSONDecodeError:
                reply_data = {"corrected": term, "confidence": 0,
                              "note": "Invalid JSON from AutoCorrectionAgent"}
            autocorrect_results.append(
                {"term": term, "correction": reply_data})

        # 6️⃣ Validation Agent
        values_dict = {str(row.get("Field", "")): str(row.get("Value", ""))
                       for row in extracted_data if isinstance(row, dict)}
        try:
            validation_results = val_agent.validate(filename, extracted)
        except Exception as e:
            validation_results = {"error": f"Validation failed: {str(e)}"}

        # Append results for this file
        full_results.append({
            "filename": filename,
            "template_info": template_info,
            "field_agent": field_data,
            "extraction_result": extracted,
            "abbreviation_results": abbreviation_results,
            "autocorrect_results": autocorrect_results,
            "validation_results": validation_results
        })

    # Save final result
    result_path = os.path.join(DOWNLOAD_DIR, "full_result.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(full_results, f, indent=2)

    return {
        "status": "success",
        "results": full_results,
        "download_link": "/download_full_result"
    }
