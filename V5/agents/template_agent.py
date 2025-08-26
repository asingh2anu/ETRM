import os
import fitz  # PyMuPDF
from pdf2image import convert_from_path
import numpy as np
import cv2
from config.fields import TEMPLATE_FIELDS  # Your template field mappings


class TemplateAgent:
    def __init__(self):
        # ✅ Only keep BOL keywords
        self.templates: dict[str, list[str]] = {
            "BOL": ["Bill", "Lading", "Origin", "Destination", "Consignee", "Shipper"]
        }

    def detect_template(self, pdf_path: str) -> dict:
        """Detects the template type (always BOL), quality score, and available fields."""
        if not os.path.exists(pdf_path):
            return {
                "template": None,
                "quality_score": None,
                "low_quality": False,
                "available_fields": {},
                "error": f"PDF not found at {pdf_path}"
            }

        try:
            # Extract text (optional, in case you still need keyword matching later)
            _ = self.extract_text(pdf_path)
        except Exception as e:
            return {
                "template": "BOL",   # ✅ Still force BOL
                "quality_score": None,
                "low_quality": False,
                "available_fields": TEMPLATE_FIELDS.get("BOL", {}),
                "error": f"Failed to extract text: {str(e)}"
            }

        # ✅ Always set template = "BOL"
        try:
            quality_score = self.calculate_quality_score(pdf_path)
        except Exception:
            quality_score = None

        low_quality = quality_score is not None and quality_score < 50

        return {
            "template": "BOL",   # ✅ Fixed
            "quality_score": quality_score,
            "low_quality": low_quality,
            "available_fields": TEMPLATE_FIELDS.get("BOL", {}),
            "error": None
        }

    def extract_text(self, pdf_path: str) -> str:
        """Extracts text from a PDF."""
        doc = fitz.open(pdf_path)
        text = ""
        for page in doc:
            text += page.get_text("text")  # type: ignore
        doc.close()
        return text

    def calculate_quality_score(self, pdf_path: str) -> float:
        """Calculates PDF quality score."""
        try:
            doc = fitz.open(pdf_path)
            text_length = sum(len(page.get_text("text")) for page in doc)  # type: ignore
            doc.close()

            if text_length > 50:
                return 100.0

            POPPLER_PATH = r"C:\poppler-24.07.0\Library\bin"
            images = convert_from_path(pdf_path, poppler_path=POPPLER_PATH)
            scores = []
            for img in images:
                img_gray = cv2.equalizeHist(np.array(img.convert("L")))
                laplacian_var = cv2.Laplacian(img_gray, cv2.CV_64F).var()
                score = min(max(laplacian_var / 100.0, 0), 100)
                scores.append(score)

            return round(float(np.mean(scores)), 2)
        except Exception as e:
            print(f"[ERROR] Quality score calculation failed: {e}")
            return 0.0



# import os
# import fitz  # PyMuPDF
# from pdf2image import convert_from_path
# import numpy as np
# import cv2
# from config.fields import TEMPLATE_FIELDS  # Your template field mappings


# class TemplateAgent:
#     def __init__(self):
#         # Keywords for each template type (with unique identifiers for Terminal)
#         self.templates: dict[str, list[str]] = {
#             "Terminal": ["Terminal", "Batch", "Truck", "Daily Shipping Report", "Net Litres", "Gross Litres"],
#             "BOL": ["Bill", "Lading", "Origin", "Destination", "Consignee", "Shipper"],
#             "ETRM": ["Trade", "Commodity", "Contract", "Counterparty"]
#         }
#         # Template match priority in case of tie
#         self.template_priority = ["Terminal", "BOL", "ETRM"]

#     def detect_template(self, pdf_path: str) -> dict:
#         """Detects the template type, quality score, and whether quality is low."""
#         if not os.path.exists(pdf_path):
#             return {
#                 "template": None,
#                 "quality_score": None,
#                 "low_quality": False,
#                 "available_fields": {},
#                 "error": f"PDF not found at {pdf_path}"
#             }

#         try:
#             text_content = self.extract_text(pdf_path)
#         except Exception as e:
#             return {
#                 "template": None,
#                 "quality_score": None,
#                 "low_quality": False,
#                 "available_fields": {},
#                 "error": f"Failed to extract text: {str(e)}"
#             }

#         text_lower = text_content.lower()

#         # Weighted scoring system
#         scores: dict[str, int] = {}
#         matches: dict[str, list[str]] = {}

#         for template_name, keywords in self.templates.items():
#             matches[template_name] = []
#             score = 0
#             for kw in keywords:
#                 if kw.lower() in text_lower:
#                     matches[template_name].append(kw)
#                     # Boost Terminal matches so it wins over BOL if both present
#                     if template_name == "Terminal":
#                         score += 3
#                     else:
#                         score += 1
#             scores[template_name] = score

#         # Select best template
#         max_score = max(scores.values(), default=0)
#         candidates = [t for t, s in scores.items() if s == max_score and s > 0]

#         detected_template = None
#         if candidates:
#             for priority in self.template_priority:
#                 if priority in candidates:
#                     detected_template = priority
#                     break

#         # Calculate quality score
#         try:
#             quality_score = self.calculate_quality_score(pdf_path)
#         except Exception:
#             quality_score = None

#         low_quality = quality_score is not None and quality_score < 50

#         available_fields = TEMPLATE_FIELDS.get(detected_template, {}) if detected_template else {}

#         return {
#             "template": detected_template,
#             "quality_score": quality_score,
#             "low_quality": low_quality,
#             "available_fields": available_fields,
#             "keyword_matches": matches,
#             "scores": scores,
#             "error": None
#         }

#     def extract_text(self, pdf_path: str) -> str:
#         """Extracts text from a PDF."""
#         doc = fitz.open(pdf_path)
#         text = ""
#         for page in doc:
#             text += page.get_text("text")  # type: ignore
#         doc.close()
#         return text

#     def calculate_quality_score(self, pdf_path: str) -> float:
#         """Calculates PDF quality score."""
#         try:
#             doc = fitz.open(pdf_path)
#             text_length = sum(len(page.get_text("text")) for page in doc)  # type: ignore
#             doc.close()

#             if text_length > 50:
#                 return 100.0

#             POPPLER_PATH = r"C:\poppler-24.07.0\Library\bin"
#             images = convert_from_path(pdf_path, poppler_path=POPPLER_PATH)
#             scores = []
#             for img in images:
#                 img_gray = cv2.equalizeHist(np.array(img.convert("L")))
#                 laplacian_var = cv2.Laplacian(img_gray, cv2.CV_64F).var()
#                 score = min(max(laplacian_var / 100.0, 0), 100)
#                 scores.append(score)

#             return round(float(np.mean(scores)), 2)
#         except Exception as e:
#             print(f"[ERROR] Quality score calculation failed: {e}")
#             return 0.0
