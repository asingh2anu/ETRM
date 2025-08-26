from fastapi import FastAPI, UploadFile, File
from pydantic import BaseModel
import os, shutil, json
from typing import List
import psycopg2
from psycopg2.extras import Json

from agents.template_agent import TemplateAgent
from agents.field_agent import FieldAgent
from agents.extraction_agent import ExtractionAgent

# ------------------ DB CONFIG ------------------
DB_CONFIG = {
    "dbname": "etrm_db",
    "user": "postgres",
    "password": "your_password",
    "host": "localhost",
    "port": "5432"
}

def save_to_db(filename, template_type, quality_score, selected_fields, matched_fields, extraction_results):
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO pdf_extraction_results
        (filename, template_type, quality_score, selected_fields, matched_fields, extraction_results)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (
        filename,
        template_type,
        quality_score,
        Json(selected_fields),
        Json(matched_fields),
        Json(extraction_results)
    ))
    conn.commit()
    cur.close()
    conn.close()

# ------------------ FASTAPI APP ------------------
app = FastAPI(
    title="ETRM AI PDF Extraction API",
    description="Processes PDFs using TemplateAgent, FieldAgent, and ExtractionAgent",
    version="2.0"
)

template_agent = TemplateAgent()
field_agent = FieldAgent()
extraction_agent = ExtractionAgent()

UPLOAD_DIR = "uploaded_pdfs"
os.makedirs(UPLOAD_DIR, exist_ok=True)

class PDFRequest(BaseModel):
    pdf_path: str
    field_mode: str = "Top 10"
    match_mode: str = "Direct Header Matching"

@app.post("/process_pdf")
def process_pdf(req: PDFRequest):
    template_info = template_agent.detect_template(req.pdf_path)
    template_type = template_info.get("template")
    quality_score = template_info.get("quality_score")

    if not template_type:
        return {"status": "error", "message": "No template detected"}

    selected_fields = field_agent.get_fields(template_type, req.field_mode)
    matched_fields = field_agent.match_fields(selected_fields, req.match_mode)
    extraction_results = extraction_agent.process_extraction(req.pdf_path, selected_fields)

    save_to_db(
        os.path.basename(req.pdf_path),
        template_type,
        quality_score,
        selected_fields,
        matched_fields,
        extraction_results["extracted_values"]
    )

    return {
        "status": "success",
        "template_detected": template_type,
        "quality_score": quality_score,
        "selected_fields": selected_fields,
        "matched_fields": matched_fields,
        "extraction_results": extraction_results["extracted_values"]
    }

@app.post("/upload_pdf")
async def upload_pdf(file: UploadFile = File(...), field_mode: str = "Top 10", match_mode: str = "Direct Header Matching"):
    filename = file.filename or "uploaded.pdf"
    file_path = os.path.join(UPLOAD_DIR, filename)
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    template_info = template_agent.detect_template(file_path)
    template_type = template_info.get("template")
    quality_score = template_info.get("quality_score")

    if not template_type:
        return {"status": "error", "message": "No template detected"}

    selected_fields = field_agent.get_fields(template_type, field_mode)
    matched_fields = field_agent.match_fields(selected_fields, match_mode)
    extraction_results = extraction_agent.process_extraction(file_path, selected_fields)

    save_to_db(
        filename,
        template_type,
        quality_score,
        selected_fields,
        matched_fields,
        extraction_results["extracted_values"]
    )

    return {
        "status": "success",
        "template_detected": template_type,
        "quality_score": quality_score,
        "selected_fields": selected_fields,
        "matched_fields": matched_fields,
        "extraction_results": extraction_results["extracted_values"]
    }

@app.post("/process_multiple_pdfs")
async def process_multiple_pdfs(files: List[UploadFile] = File(...), field_mode: str = "Top 10", match_mode: str = "Direct Header Matching"):
    results = []
    for file in files:
        filename = file.filename or "uploaded.pdf"
        file_path = os.path.join(UPLOAD_DIR, filename)
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        template_info = template_agent.detect_template(file_path)
        template_type = template_info.get("template")
        quality_score = template_info.get("quality_score")

        if not template_type:
            results.append({
                "filename": filename,
                "status": "error",
                "message": "No template detected"
            })
            continue

        selected_fields = field_agent.get_fields(template_type, field_mode)
        matched_fields = field_agent.match_fields(selected_fields, match_mode)
        extraction_results = extraction_agent.process_extraction(file_path, selected_fields)

        save_to_db(
            filename,
            template_type,
            quality_score,
            selected_fields,
            matched_fields,
            extraction_results["extracted_values"]
        )

        results.append({
            "filename": filename,
            "status": "success",
            "template_detected": template_type,
            "quality_score": quality_score,
            "selected_fields": selected_fields,
            "matched_fields": matched_fields,
            "extraction_results": extraction_results["extracted_values"]
        })

    return {"processed_files": results}
