import fitz  # PyMuPDF
import os
import tempfile
from typing import List
from PIL import Image


def extract_text_from_pdf(pdf_path: str) -> str:
    """Extract all text from a PDF file using PyMuPDF (fitz)."""
    doc = fitz.open(pdf_path)
    text = ""
    for page in doc:
        text += page.get_text()  # type: ignore[attr-defined]
    doc.close()
    return text


def save_uploaded_pdf(file) -> str:
    """Save the uploaded file to a temporary location and return the path."""
    temp_dir = tempfile.mkdtemp()
    file_path = os.path.join(temp_dir, file.name)
    with open(file_path, "wb") as f:
        f.write(file.getbuffer())
    return file_path


def pdf_to_images(pdf_path: str) -> List[Image.Image]:
    """Convert each page of the PDF to a PIL Image."""
    from pdf2image import convert_from_path
    images = convert_from_path(pdf_path)
    return images


def has_table(pdf_path: str) -> bool:
    """Naive check to see if tables exist (based on words like 'Table', lines, etc)."""
    with fitz.open(pdf_path) as doc:
        for page in doc:
            text = page.get_text()  # type: ignore[attr-defined]
            if "Table" in text or "+" in text or "|" in text:
                return True
    return False


def has_images(pdf_path: str) -> bool:
    """Check if any image exists in the PDF."""
    with fitz.open(pdf_path) as doc:
        for page in doc:
            if page.get_images():  # type: ignore[attr-defined]
                return True
    return False
