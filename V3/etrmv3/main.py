from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import os
from typing import List, Union
from fastapi.responses import FileResponse
import json
from typing import Literal
# from agents.template_agent import TemplateAgent
# from agents.field_agent import FieldAgent
# from agents.extraction_agent import ExtractionAgent
from pdf2image import convert_from_path
from typing import Optional
from agents.autocorrection_agent import create_autocorrection_agent
from agents.abbreviation_agent import create_abbreviation_agent
from agents.validation_agent import create_validation_agent
from typing import List, Dict, Any
from models import PDFRequest, ExtractionResponse

from fastapi import FastAPI
import logging

# Init app
app = FastAPI()

try:
    from agents.template_agent import TemplateAgent
    from agents.field_agent import FieldAgent
    from agents.extraction_agent import ExtractionAgent
    from agents.text_agent import create_text_agent
    from agents.table_agent import create_table_agent
    from agents.image_agent import create_image_agent

    # Load agents
    template_agent = TemplateAgent()
    field_agent = FieldAgent()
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
val_agent = create_validation_agent()

# ---------------------------------
# Config
# ---------------------------------
PDF_DIR = r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRM_API\pdf"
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
extraction_agent = ExtractionAgent()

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
        field_agent.set_template(template_type)
        AVAILABLE_FIELDS = field_agent.get_fields("all")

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
        synonyms_filtered[template_type] = {
            field: {
                "final_choice": data["final_choice"],
                "final_score": data["final_score"],
                "technique": data["technique"]
            }
            for field, data in result_json["field_synonyms"].items()
            if data["final_score"] is not None and data["final_score"] >= THRESHOLD_SCORE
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


@app.post("/extraction_agent/process_invoice")
def process_invoice() -> Dict[str, Any]:
    global LAST_SELECTED_FIELDS, LAST_EXTRACTION_RESULTS

    # Step 1: Validate input
    if not LAST_SELECTED_FIELDS:
        raise HTTPException(status_code=400, detail="Run Field Agent first.")

    field_agent_entry = LAST_SELECTED_FIELDS[0] if isinstance(
        LAST_SELECTED_FIELDS[0], dict) else {}
    filename = field_agent_entry.get("filename")
    template_type = field_agent_entry.get("template")
    quality_score = field_agent_entry.get("quality_score")

    selected_fields = (
        field_agent_entry.get("field_data", {})
        .get("field_list", {})
        .get("fields", [])
    )

    if not filename:
        raise HTTPException(
            status_code=400, detail="No filename found in Field Agent output.")
    if not selected_fields:
        raise HTTPException(
            status_code=400, detail="No fields found in Field Agent output.")

    # Step 2: Call the Extraction Agent
    pdf_path = os.path.join(PDF_DIR, filename)
    extraction_results = extraction_agent.process_invoice(
        pdf_path, selected_fields)

    if not extraction_results:
        raise HTTPException(
            status_code=500, detail="Extraction Agent returned no results.")

    # Step 3: Clean up any extra keys if needed
    extraction_results.pop("selected_fields", None)

    # Step 4: Log extracted field names
    originals = list(extraction_results.keys())

    # Step 5: Save to global cache
    LAST_EXTRACTION_RESULTS = {
        "filename": filename,
        "template": template_type,
        "quality_score": quality_score,
        "selected_fields": selected_fields,
        "extraction_results": extraction_results,
        "original_terms": originals
    }

    print(f"[Extraction Result ✅] Fields: {originals}")
    return LAST_EXTRACTION_RESULTS

    # Existing logic stays the same
    abbreviation_results = []
    for term in originals:
        reply = abbr_agent.generate_reply([{"role": "user", "content": term}])
        reply_str = reply["content"] if isinstance(reply, dict) else str(reply)
        try:
            reply_data = json.loads(reply_str)
        except json.JSONDecodeError:
            reply_data = {"error": "Invalid JSON from AbbreviationAgent"}
        abbreviation_results.append(
            {"term": term, "abbreviation_data": reply_data})

    autocorrect_results = []
    for term in originals:
        reply = auto_agent.generate_reply([{"role": "user", "content": term}])
        reply_str = reply["content"] if isinstance(reply, dict) else str(reply)
        try:
            reply_data = json.loads(reply_str)
        except json.JSONDecodeError:
            reply_data = {"corrected": term, "confidence": 0,
                          "note": "Invalid JSON from AutoCorrectionAgent"}
        autocorrect_results.append({"term": term, "correction": reply_data})

    values_dict = {row.get("Field", ""): row.get("Value", "")
                   for row in extraction_results.get("extracted_data", [])}
    validation_reply = val_agent.generate_reply(
        [{"role": "user", "content": json.dumps(values_dict)}])
    validation_str = validation_reply["content"] if isinstance(
        validation_reply, dict) else str(validation_reply)
    try:
        validation_results = json.loads(validation_str)
    except json.JSONDecodeError:
        validation_results = {"error": "Invalid JSON from ValidationAgent"}

    return {
        "status": "success",
        "filename": filename,
        "template": template_type,
        "quality_score": quality_score,
        "selected_fields": selected_fields,
        "extraction_results": extraction_results,
        "abbreviation_results": abbreviation_results,
        "autocorrect_results": autocorrect_results,
        "validation_results": validation_results
    }


# Separate endpoints reusing LAST_EXTRACTION_RESULTS

@app.get("/abbreviation")
def run_abbreviation_only():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(
            status_code=400, detail="Run /extraction_agent/process_invoice first.")
    results = []
    for term in LAST_EXTRACTION_RESULTS["original_terms"]:
        reply = abbr_agent.generate_reply([{"role": "user", "content": term}])
        reply_str = reply["content"] if isinstance(reply, dict) else str(reply)
        try:
            reply_data = json.loads(reply_str)
        except json.JSONDecodeError:
            reply_data = {"error": "Invalid JSON from AbbreviationAgent"}
        results.append({"term": term, "abbreviation_data": reply_data})
    return {"status": "success", "abbreviation_results": results}


@app.get("/autocorrect")
def run_autocorrect_only():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(
            status_code=400, detail="Run /extraction_agent/process_invoice first.")
    results = []
    for term in LAST_EXTRACTION_RESULTS["original_terms"]:
        reply = auto_agent.generate_reply([{"role": "user", "content": term}])
        reply_str = reply["content"] if isinstance(reply, dict) else str(reply)
        try:
            reply_data = json.loads(reply_str)
        except json.JSONDecodeError:
            reply_data = {"corrected": term, "confidence": 0,
                          "note": "Invalid JSON from AutoCorrectionAgent"}
        results.append({"term": term, "correction": reply_data})
    return {"status": "success", "autocorrect_results": results}


@app.get("/validate")
def run_validation_only():
    if not LAST_EXTRACTION_RESULTS:
        raise HTTPException(
            status_code=400, detail="Run /extraction_agent/process_invoice first.")
    values_dict = {row.get("Field", ""): row.get(
        "Value", "") for row in LAST_EXTRACTION_RESULTS["extraction_results"].get("extracted_data", [])}
    validation_reply = val_agent.generate_reply(
        [{"role": "user", "content": json.dumps(values_dict)}])
    validation_str = validation_reply["content"] if isinstance(
        validation_reply, dict) else str(validation_reply)
    try:
        validation_results = json.loads(validation_str)
    except json.JSONDecodeError:
        validation_results = {"error": "Invalid JSON from ValidationAgent"}
    return {"status": "success", "validation_results": validation_results}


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
        if template_type in TEMPLATE_FIELDS:
            field_agent.set_template(template_type)
            field_result = field_agent.process_fields(
                "Top 10", "Direct Header Matching")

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
                "error": f"No field config for template {template_type}"}

        # 3️⃣ Extraction Agent
        try:
            extracted = extraction_agent.process_invoice(
                pdf_path, AVAILABLE_FIELDS) or {}
            extracted.pop("selected_fields", None)
        except Exception as e:
            extracted = {"error": str(e)}

        # Ensure extracted_data is a list of dicts
        extracted_data = extracted.get(
            "extracted_data", []) if isinstance(extracted, dict) else []
        originals = [str(row.get("Field", ""))
                     for row in extracted_data if isinstance(row, dict)]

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
        validation_reply = val_agent.generate_reply(
            [{"role": "user", "content": json.dumps(values_dict)}])
        validation_str = validation_reply["content"] if isinstance(
            validation_reply, dict) else str(validation_reply)
        try:
            validation_results = json.loads(validation_str)
        except json.JSONDecodeError:
            validation_results = {"error": "Invalid JSON from ValidationAgent"}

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
