import os
import sys
import shutil
import tempfile
import textwrap
from typing import List, Tuple, Optional

from pdf2image import convert_from_path
from PIL import Image
import pytesseract
import pdfplumber

# ------------------------------------------------------------------ #
# Configuration: Paths to Poppler and Tesseract for Windows          #
# ------------------------------------------------------------------ #
DEFAULT_POPPLER_PATH = r"C:\Users\RT\Downloads\Release-24.08.0-0\poppler-24.08.0\Library\bin"
DEFAULT_TESSERACT_PATH = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

if os.path.exists(DEFAULT_TESSERACT_PATH):
    pytesseract.pytesseract.tesseract_cmd = DEFAULT_TESSERACT_PATH
else:
    print(f"[WARN] Tesseract not found at {DEFAULT_TESSERACT_PATH}, using system PATH.")

def _get_poppler_path() -> str:
    """Return the Poppler path if it exists, else empty string."""
    return DEFAULT_POPPLER_PATH if os.path.exists(DEFAULT_POPPLER_PATH) else ""

# ------------------------------------------------------------------ #
# 1. Convert PDF pages to Pillow Images                              #
# ------------------------------------------------------------------ #
def convert_pdf_to_images(
    pdf_path: str,
    dpi: int = 300,
    poppler_path: Optional[str] = None
) -> Tuple[List[Image.Image], str]:
    """Convert PDF pages to images. Returns (images, temp_dir)."""
    tmpdir = tempfile.mkdtemp(prefix="pdf_images_")
    poppler_arg = poppler_path or _get_poppler_path()
    images = convert_from_path(
        pdf_path,
        dpi=dpi,
        output_folder=tmpdir,
        fmt="png",
        poppler_path=poppler_arg
    )
    return images, tmpdir

# ------------------------------------------------------------------ #
# 2. OCR each image and concatenate text                             #
# ------------------------------------------------------------------ #
def extract_text_from_images(images: List[Image.Image]) -> str:
    """Extract text from images using Tesseract OCR."""
    texts = []
    for img in images:
        if img.mode != "RGB":
            img = img.convert("RGB")
        texts.append(pytesseract.image_to_string(img))
    return "\n".join(texts)

# ------------------------------------------------------------------ #
# 3. Quick PDF text extractor (no OCR)                               #
# ------------------------------------------------------------------ #
def extract_text_from_pdf(pdf_path: str) -> str:
    """Extract raw text from PDF using pdfplumber."""
    all_text = []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                all_text.append(page.extract_text() or "")
    except Exception as e:
        print(f"[ERROR] Failed to read PDF with pdfplumber: {e}")
    return "\n".join(all_text)

# ------------------------------------------------------------------ #
# 4. Auto PDF text extractor with OCR fallback                       #
# ------------------------------------------------------------------ #
def extract_text_with_fallback(pdf_path: str, min_text_length: int = 50) -> str:
    """Try extracting text with pdfplumber; fallback to OCR if too short."""
    text = extract_text_from_pdf(pdf_path)
    if len(text.strip()) < min_text_length:
        print("[INFO] Direct text extraction too short, using OCR fallback...")
        images, tmpdir = convert_pdf_to_images(pdf_path)
        text = extract_text_from_images(images)
        shutil.rmtree(tmpdir, ignore_errors=True)
    return text

# ------------------------------------------------------------------ #
# Debugging helper: CLI usage                                        #
# ------------------------------------------------------------------ #
if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python ocr_utils.py <pdf_path>")
        sys.exit(1)
    pdf_file = sys.argv[1]
    txt = extract_text_with_fallback(pdf_file)
    print(textwrap.shorten(txt, 500))
