import os
import tempfile
import fitz  # PyMuPDF
from pdf2image import convert_from_path
import pytesseract
from PIL import Image


def extract_text_from_pdf(pdf_path):
    """
    Extracts all text from a PDF file using PyMuPDF.
    """
    text = ""
    try:
        with fitz.open(pdf_path) as pdf:
            for page in pdf:
                text += page.get_text() #type: ignore
    except Exception as e:
        print(f"[ERROR] Failed to read PDF {pdf_path}: {e}")
    return text


def convert_pdf_to_images(pdf_path, dpi=300, poppler_path=None):
    """
    Converts PDF pages to images using pdf2image.
    Returns: (images_list, temp_dir)
    """
    if poppler_path is None:
        # Default to Windows Poppler path - change if needed
        poppler_path = r"C:\Users\RT\Downloads\poppler-windows-24.08.0-0\Library\bin"

    tmp_dir = tempfile.mkdtemp()
    try:
        images = convert_from_path(
            pdf_path,
            dpi=dpi,
            output_folder=tmp_dir,
            fmt="ppm",
            poppler_path=poppler_path
        )
        return images, tmp_dir
    except Exception as e:
        print(f"[ERROR] Failed to convert PDF to images: {e}")
        return [], tmp_dir


def extract_text_from_images(images):
    """
    Extracts text from a list of images using pytesseract OCR.
    """
    text = ""
    try:
        for img in images:
            img_text = pytesseract.image_to_string(img)
            text += img_text + "\n"
    except Exception as e:
        print(f"[ERROR] Failed to OCR images: {e}")
    return text
