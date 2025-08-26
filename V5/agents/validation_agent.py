# agents/validation_agent.py

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union, Dict, Any, List

import pandas as pd
from rapidfuzz import process, fuzz

from utils.validators import VALIDATORS, NORMALIZERS  # Ensure these are defined in utils/validators.py


def normalize_space(s: str) -> str:
    """Trim and collapse whitespace in a string."""
    return " ".join(str(s).split())


# ---- small helpers ---------------------------------------------------------

def _norm_key(s: str) -> str:
    """
    Normalize a header/key to a compact, comparable token.
    Lowercase, collapse spaces, and remove ALL non-alphanumeric chars.
    Example: 'Product Details/Product' -> 'productdetailsproduct'
    """
    base = normalize_space(s).lower()
    return re.sub(r"[^a-z0-9]+", "", base)

def _ensure_list(x):
    return x if isinstance(x, list) else [x]


# Default fuzzy thresholds (tune if needed)
DEFAULT_THRESH = 92
FIELD_THRESHOLDS = {
    "Product": 92,
    "ProductName": 92,
    "ShippersBOLNo": 95,
    "LoadDate": 98,      # dates should usually match exactly after normalization
    "Shipper": 90,
    "Ship To": 90,
    "Origin": 88,
    "Destination": 88,
    "MOT": 90,
}

# Canonical field name mapping (incoming -> canonical)
FIELD_NORMALIZATION = {
    "ShippersBOLNo": "ShippersBOLNo",
    "BOL Number": "ShippersBOLNo",
    "LoadDate": "LoadDate",
    "BOL Date": "LoadDate",
    "ProductDetails": "Product",
    "ProductName": "Product",
    "Product": "Product",
    "ShipperNameAddress": "Shipper",
    "ConsigneeNameAddress": "Ship To",
    "Shipper": "Shipper",
    "Ship To": "Ship To",
    "Origin": "Origin",
    "Destination": "Destination",
    "MOT": "MOT",
}

# Friendly labels for report consistency
CANON_TO_LABEL = {
    "ShippersBOLNo": "ShippersBOLNo",
    "LoadDate": "LoadDate",
    "Product": "Product",
    "Shipper": "Shipper",
    "Ship To": "Ship To",
    "Origin": "Origin",
    "Destination": "Destination",
    "MOT": "MOT",
}


@dataclass
class ValidationConfig:
    # map canonical field -> list of column names (normalized) in the excel sheet
    col_map: Dict[str, List[str]]
    # name of the pdf-name column (normalized)
    pdf_col: str = "pdfname"


class ValidationAgent:
    """
    Robust validator that:
      - loads the validation Excel (or takes a DataFrame),
      - normalizes columns & field names,
      - maps expected values per field (supports multi-col Product),
      - validates & (optionally) autocorrects field values.
    """

    # ---------- friendly constructors ---------------------------------------

    @classmethod
    def from_env(
        cls,
        env_var: str = "VALIDATION_EXCEL_PATH",
        default_relative: str = "data/ETRM_Actual vs Extracted values 1.xlsx",
        pdf_col_candidates: Optional[List[str]] = None,
    ) -> "ValidationAgent":
        """
        Create from an env var, or fallback to a well-known relative path.
        Example:
            validation_agent = ValidationAgent.from_env()
        """
        p = os.getenv(env_var)
        if p and Path(p).exists():
            return cls(p, pdf_col_candidates=pdf_col_candidates)

        # Fallback: ./data/ETRM_Actual vs Extracted values 1.xlsx
        candidate = Path(__file__).resolve().parents[1] / default_relative
        if candidate.exists():
            return cls(str(candidate), pdf_col_candidates=pdf_col_candidates)

        raise FileNotFoundError(
            f"Validation Excel not found. Set {env_var} to a valid file, "
            f"or place '{default_relative}' under the project root."
        )

    # ---------- core init ----------------------------------------------------

    def __init__(
        self,
        validation_source: Optional[Union[str, pd.DataFrame]] = None,
        pdf_col_candidates: Optional[List[str]] = None,
    ):
        """
        validation_source:
          - path to Excel, OR
          - pandas DataFrame with ground truth.
        """
        if validation_source is None:
            raise FileNotFoundError(
                "Validation source not provided. Pass a path to the Excel file or a pandas DataFrame. "
                "Tip: use ValidationAgent.from_env() for convenient loading."
            )

        if isinstance(validation_source, str):
            if not os.path.exists(validation_source):
                raise FileNotFoundError(f"Validation Excel not found: {validation_source}")
            # Let pandas pick engine; ensure openpyxl is installed for .xlsx
            df = pd.read_excel(validation_source)
        elif isinstance(validation_source, pd.DataFrame):
            df = validation_source.copy()
        else:
            raise TypeError("validation_source must be a file path or a pandas DataFrame")

        # Normalize columns
        df.columns = [_norm_key(c) for c in df.columns]

        # Detect pdf-name column
        pdf_candidates = pdf_col_candidates or ["pdfname", "pdffilename", "file", "filename"]
        pdf_candidates = [_norm_key(c) for c in pdf_candidates]

        pdf_col = None
        for c in pdf_candidates:
            if c in df.columns:
                pdf_col = c
                break
        if pdf_col is None:
            # Try fuzzy match on normalized names
            match = process.extractOne("pdfname", df.columns, scorer=fuzz.WRatio)
            if match and match[1] >= 80:
                pdf_col = match[0]
        if pdf_col is None:
            raise KeyError(
                "Could not find a 'pdfname' column in the validation data "
                "(looked for pdfname/pdffilename/file/filename)."
            )

        # Lowercase the pdf-name values for stable matching
        df[pdf_col] = df[pdf_col].astype(str).str.strip().str.lower()

        # Build a fuzzy column map for our canonical fields
        col_map: Dict[str, List[str]] = {}
        for canon_field in CANON_TO_LABEL.keys():
            target = _norm_key(CANON_TO_LABEL[canon_field])
            matches = process.extract(target, df.columns, scorer=fuzz.WRatio, limit=5)
            good = [m[0] for m in matches if m[1] >= 80]
            if good:
                col_map[canon_field] = list(dict.fromkeys(good))  # unique, preserve order

        # Special handling for Product: accept multiple possible columns
        # (Work on the *normalized* forms since df.columns are normalized.)
        product_aliases = [
            "matchedproductname",
            "productdetailsproduct",
            "productdetails",
            "product",
            "productname",
        ]
        for alias in product_aliases:
            if alias in df.columns:
                col_map.setdefault("Product", []).append(alias)

        # Deduplicate
        for k in col_map:
            col_map[k] = list(dict.fromkeys(col_map[k]))

        self.df = df
        self.config = ValidationConfig(col_map=col_map, pdf_col=pdf_col)

    # ----------- core API ----------------------------------------------------

    def validate(
        self,
        pdf_name: str,
        extracted: Union[dict, list],
        autocorrect: bool = True,
    ) -> dict:
        """
        pdf_name: the filename used in the Excel ground truth (case-insensitive).
        extracted: either:
          - {"extracted_data": {field: value, ...}} OR
          - {field: value, ...} OR
          - [{"Field": "...", "Value": "..."}, ...]
        autocorrect: if True, mismatched fields with expected values will be replaced (status="AutoCorrected").

        Returns:
          {
            "validation_results": {
               field: { original, cleaned, expected, is_valid, status, error }
            },
            "mismatches": [ { field, extracted_value, expected_value } ]
          }
        """
        extracted_map = self._flatten_extracted(extracted)
        # Normalize incoming field names to our canonical names
        canon_extracted = self._canonicalize_fields(extracted_map)

        # Lookup expected row
        row = self._lookup_row(pdf_name)
        result: Dict[str, Dict[str, Any]] = {}
        mismatches: List[Dict[str, str]] = []

        for canon_field, checker in VALIDATORS.items():
            label = CANON_TO_LABEL.get(canon_field, canon_field)
            raw_val = str(canon_extracted.get(canon_field, "") or "")
            clean_val = NORMALIZERS.get(canon_field, lambda x: x)(raw_val)
            clean_val = normalize_space(str(clean_val))

            # Expected values (list) from all mapped columns
            expected_values = self._expected_values(row, canon_field)

            # Boolean validator (format-level)
            ok_format = checker(clean_val)

            # Compare against expected list if present
            status = "Unknown"
            error = ""
            expected_repr = None

            if not raw_val.strip():
                status, error = "Fail", "Missing extraction"
            elif expected_values:
                expected_repr = " / ".join(ev for ev in expected_values if ev)
                # exact match first
                if any(self._exact_eq(clean_val, ev) for ev in expected_values if ev):
                    status = "Pass"
                else:
                    # fuzzy compare using threshold per field
                    thr = FIELD_THRESHOLDS.get(canon_field, DEFAULT_THRESH)
                    best = process.extractOne(clean_val, expected_values, scorer=fuzz.WRatio)
                    if best and best[1] >= thr:
                        status = "Pass"
                    else:
                        status = "Mismatch"
                        error = "Extracted vs expected do not match"
                        mismatches.append({
                            "field": label,
                            "extracted_value": clean_val,
                            "expected_value": expected_repr or "",
                        })
                        # Autocorrect if allowed and we have an expected value
                        if autocorrect and expected_values:
                            # Product-specific guard could apply custom logic; for now we prefer first expected
                            clean_val = expected_values[0]
                            status, error = "AutoCorrected", "Replaced with validation Excel value"
            else:
                # No expected value provided; rely on format-level validation
                status = "Pass" if ok_format else "Fail"
                error = "" if ok_format else "Format validation failed"

            result[label] = {
                "original": raw_val,
                "cleaned": clean_val,
                "expected": expected_repr,
                "is_valid": (status == "Pass"),
                "status": status,
                "error": error,
            }

        return {
            "validation_results": result,
            "mismatches": mismatches,
        }

    # ----------- internals ---------------------------------------------------

    def _lookup_row(self, pdf_name: str) -> Optional[pd.Series]:
        pdf_key = normalize_space(str(pdf_name)).lower()
        mask = self.df[self.config.pdf_col] == pdf_key
        matches = self.df.loc[mask]
        if matches.empty:
            return None
        return matches.iloc[0]

    def _expected_values(self, row: Optional[pd.Series], canon_field: str) -> List[str]:
        if row is None:
            return []
        cols = self.config.col_map.get(canon_field, [])
        vals: List[str] = []
        for c in cols:
            if c in row.index and pd.notna(row[c]):
                vals.append(normalize_space(str(row[c])))
        # Dedup while keeping order
        dedup: List[str] = []
        for v in vals:
            if v and v not in dedup:
                dedup.append(v)
        return dedup

    @staticmethod
    def _exact_eq(a: str, b: str) -> bool:
        return normalize_space(a).lower() == normalize_space(b).lower()

    @staticmethod
    def _flatten_extracted(extracted: Union[dict, list]) -> Dict[str, str]:
        """
        Accepts:
          - {"extracted_data": {...}}
          - {...}
          - [{"Field": "...", "Value": "..."}, ...]
        Returns a flat {field: value} dict.
        """
        if isinstance(extracted, dict):
            if "extracted_data" in extracted and isinstance(extracted["extracted_data"], dict):
                return {k: str(v) for k, v in extracted["extracted_data"].items()}
            return {k: str(v) for k, v in extracted.items()}
        out: Dict[str, str] = {}
        if isinstance(extracted, list):
            for row in extracted:
                if isinstance(row, dict) and "Field" in row and "Value" in row:
                    out[str(row["Field"])] = str(row["Value"])
        return out

    @staticmethod
    def _canonicalize_fields(flat: Dict[str, str]) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for k, v in flat.items():
            # map incoming -> canonical if present
            canon = FIELD_NORMALIZATION.get(k, FIELD_NORMALIZATION.get(k.strip(), k))
            out[canon] = v
        # ensure both Product and ProductName are coherent if one exists
        if "Product" in out and "ProductName" not in out:
            out["ProductName"] = out["Product"]
        if "ProductName" in out and "Product" not in out:
            out["Product"] = out["ProductName"]
        return out
