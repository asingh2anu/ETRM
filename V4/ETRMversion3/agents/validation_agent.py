import os
import pandas as pd
import difflib
from typing import Optional, Union
from utils.validators import VALIDATORS, NORMALIZERS


class ValidationAgent:
    def __init__(self, validation_excel: Optional[str] = None):
        self.df: Optional[pd.DataFrame] = None
        self.col_map: dict[str, Union[str, list[str]]] = {}

        if not validation_excel:
            validation_excel = (
                r"C:\Users\RT\OneDrive - RandomTrees\Desktop\ETRMversion3"
                r"\ETRMversion3\data\ETRM VALIDATION.xlsx"
            )

        if not os.path.exists(validation_excel):
            raise FileNotFoundError(f"Validation Excel not found: {validation_excel}")

        self.df = pd.read_excel(validation_excel)

        # 🔹 normalize column names
        normalized_cols = [c.strip().lower().replace(" ", "").replace("_", "") for c in self.df.columns]
        self.df.columns = normalized_cols

        # 🔹 normalize pdfname alias
        if "pdffilename" in self.df.columns:
            self.df.rename(columns={"pdffilename": "pdfname"}, inplace=True)

        # 🔹 normalize pdfname values
        if "pdfname" in self.df.columns:
            self.df["pdfname"] = self.df["pdfname"].astype(str).str.lower().str.strip()

        # 🔹 fuzzy mapping for fields
        for field in VALIDATORS.keys():
            match = difflib.get_close_matches(field.lower(), self.df.columns.tolist(), n=1, cutoff=0.6)
            if match:
                self.col_map[field.lower()] = match[0]

        # 🔹 special handling for Product
        if "matchedproductname" in self.df.columns and "productdetails?product" in self.df.columns:
            self.col_map["product"] = ["matchedproductname", "productdetails?product"]

        # 🔹 normalization map between extraction fields and validation fields
        self.field_normalization = {
            "ShippersBOLNo": "BOL Number",
            "LoadDate": "BOL Date",
            "ProductDetails": "Product",
            "ShipperNameAddress": "Shipper",
            "ConsigneeNameAddress": "Ship To",
        }

    def validate(self, pdf_name: str, extracted: dict) -> dict:
        # 🔹 Flatten extracted data
        extracted_dict: dict[str, str] = {}
        if isinstance(extracted, dict):
            if "extracted_data" in extracted:
                if isinstance(extracted["extracted_data"], dict):
                    extracted_dict = extracted["extracted_data"]
                elif isinstance(extracted["extracted_data"], list):
                    for row in extracted["extracted_data"]:
                        if isinstance(row, dict) and "Field" in row and "Value" in row:
                            extracted_dict[row["Field"]] = row["Value"]
            else:
                extracted_dict = extracted
        elif isinstance(extracted, list):
            for row in extracted:
                if isinstance(row, dict) and "Field" in row and "Value" in row:
                    extracted_dict[row["Field"]] = row["Value"]

        # 🔹 Normalize extracted field names
        normalized_map = {}
        for k, v in extracted_dict.items():
            std_name = self.field_normalization.get(k, k)
            normalized_map[std_name] = v

        # 🔹 Lookup Excel row by pdf_name
        row: Optional[pd.DataFrame] = None
        if self.df is not None and "pdfname" in self.df.columns:
            mask = self.df["pdfname"] == pdf_name.lower().strip()
            matches = self.df[mask]
            if not matches.empty:
                row = matches.iloc[[0]]

        result: dict[str, dict] = {}
        mismatches: list[dict[str, str]] = []

        for field, checker in VALIDATORS.items():
            v_raw = str(normalized_map.get(field, "") or "")
            norm = NORMALIZERS.get(field, lambda x: x)(v_raw)
            value = norm or v_raw
            ok = checker(value)

            expected, status, error = None, "Unknown", ""

            if row is not None:
                mapped_col = self.col_map.get(field.lower())
                if isinstance(mapped_col, list):  # Product special case
                    expected_values = []
                    for col in mapped_col:
                        cell_val = row.iloc[0].get(col)
                        if pd.notna(cell_val):
                            expected_values.append(str(cell_val).strip())
                    if expected_values:
                        if value.strip() in expected_values:
                            expected = value.strip()
                            status, error = "Pass", ""
                        else:
                            expected = " / ".join(expected_values)
                            status, error = "Mismatch", "Extracted vs expected do not match"
                            mismatches.append({
                                "field": str(field),
                                "extracted_value": str(value),
                                "expected_value": str(expected)
                            })
                elif mapped_col:
                    cell_val = row.iloc[0][mapped_col]
                    expected = str(cell_val).strip() if pd.notna(cell_val) else None

            if not v_raw.strip():
                status, error = "Fail", "Missing extraction"
            elif expected is None and status not in ["Pass", "Mismatch"]:
                status, error = ("Pass" if ok else "Fail"), "No expected value"
            elif status not in ["Pass", "Mismatch"]:
                if value.strip() == (expected or "").strip():
                    status, error = "Pass", ""
                else:
                    status, error = "Mismatch", "Extracted vs expected do not match"
                    mismatches.append({
                        "field": str(field),
                        "extracted_value": str(value),
                        "expected_value": str(expected) if expected else ""
                    })

            result[field] = {
                "original": v_raw,
                "cleaned": value,
                "expected": expected,
                "is_valid": (status == "Pass"),
                "status": status,
                "error": error
            }

        return {
            "validation_results": result,
            "mismatches": mismatches
        }
