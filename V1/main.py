from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import os
from typing import List, Union
from fastapi.responses import FileResponse
import json
from typing import Literal
from agents.template_agent import TemplateAgent
from agents.field_agent import FieldAgent
from agents.extraction_agent import ExtractionAgent
from pdf2image import convert_from_path
from typing import Optional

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
        quality_score = template_entry.get("quality_score")  # ✅ Get from Template Agent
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
@app.post("/extraction_agent/process_invoice")
def process_invoice():
    if not LAST_SELECTED_FIELDS:
        raise HTTPException(status_code=400, detail="Run Field Agent first.")

    # Take from Field Agent results
    field_agent_entry = LAST_SELECTED_FIELDS[0]
    filename = field_agent_entry["filename"]
    template_type = field_agent_entry["template"]
    quality_score = field_agent_entry.get("quality_score")  # ✅ Added
    selected_fields = field_agent_entry["field_data"]["field_list"]["fields"]

    if not selected_fields:
        raise HTTPException(status_code=400, detail="No fields found in Field Agent output.")

    pdf_path = os.path.join(PDF_DIR, filename)

    # Run Extraction
    extraction_results = extraction_agent.process_invoice(pdf_path, selected_fields)

    # Remove duplicate 'selected_fields' from extraction_results
    if "selected_fields" in extraction_results:
        del extraction_results["selected_fields"]

    return {
        "status": "success",
        "filename": filename,
        "template": template_type,
        "quality_score": quality_score,  # ✅ Added
        "selected_fields": selected_fields,
        "extraction_results": extraction_results
    }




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
        if template_type in TEMPLATE_FIELDS:
            field_agent.set_template(template_type)
            field_result = field_agent.process_fields("Top 10", "Direct Header Matching")
            field_data = {
                "fields": field_result.get("field_list"),
                "synonyms": field_result.get("field_synonyms"),
            }
            AVAILABLE_FIELDS = field_result.get("field_list", [])
        else:
            field_data = {"error": f"No field config for template {template_type}"}

        # 3️⃣ Extraction Agent
        try:
            extracted = extraction_agent.process_invoice(pdf_path, AVAILABLE_FIELDS)
        except Exception as e:
            extracted = {"error": str(e)}

        full_results.append({
            "filename": filename,
            "template_info": template_info,
            "field_agent": field_data,
            "extraction_result": extracted
        })

    # Save result
    result_path = os.path.join(DOWNLOAD_DIR, "full_result.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(full_results, f, indent=2)

    return {
        "status": "success",
        "results": full_results,
        "download_link": "/download_full_result"
    }
