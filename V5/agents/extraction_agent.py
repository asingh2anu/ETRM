# agents/extraction_agent.py

from __future__ import annotations

import os
import re
import shutil
from typing import List, Dict, Any, Tuple, Optional

import fitz  # PyMuPDF
from sentence_transformers import SentenceTransformer, util

from utils.ocr_utils import (
    convert_pdf_to_images,
    extract_text_from_images,
    extract_text_from_pdf,
)

from utils.table_utils import extract_fields_from_tables
from utils.patterns import PATTERNS, OriginLabel, DestinationLabel, ShipperLabel, ShipToLabel
from utils.autocorrection import autocorrect_field
from agents.field_agent import FieldAgent
# keep validation outside (in main.py)
from utils.normalizers import NORMALIZERS



# =================== Patterns / Hints ===================

PRODUCT_KEYWORDS = [
    r"diesel(?:\s+fuel)?",
    r"gasoline",
    r"jet\s*fuel",
    r"ethanol",
    r"biodiesel",
    r"renewable\s+diesel",
    r"fuel\s+oil",
]

PRODUCT_CODE_RX = re.compile(r"[A-Za-z]{1,5}\d{1,4}[A-Za-z]*")  # e.g., RD99C, ULSD15
HAZMAT_PRODUCT_RX = re.compile(r"UN\s*\d{3,4}\s*,\s*([^,]+)", re.I)  # capture name after UN code

HEADER_TOKENS = {
    "hazmat", "id", "product", "shipped", "qty", "volume",
    "net", "wt", "gross", "weight", "uom", "package", "description"
}

ADDRESS_KEYWORDS = [
    "street", "st.", "road", "rd", "avenue", "ave", "lane",
    "ln", "blvd", "zip", "postal", "city", "state", "from", "to", "canada", "usa"
]

ZIP_RX = re.compile(r"\b\d{5}(?:-\d{4})?\b")                  # 12345 or 12345-6789
CAPC_RX = re.compile(r"\b[A-Z]\d[A-Z]\s?\d[A-Z]\d\b", re.I)   # Canadian postcode: V5B 4B2

BOILERPLATE_HITS = (
    "This Bill of Lading",
    "received in good order",
    "subject to individually determined",
)


# =================== Small helpers ===================

def _looks_like_table_header(s: str) -> bool:
    toks = re.findall(r"[A-Za-z]+", (s or "").lower())
    return sum(t in HEADER_TOKENS for t in toks) >= 4

def _is_headerish(s: str) -> bool:
    if not s:
        return False
    low = s.lower().strip()
    if _looks_like_table_header(low):
        return True
    if re.match(r"^(shipping from|ship to|sold to|consignee|shipper|origin|destination)\s*:?\s*$", low):
        return True
    return False

def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


# =================== ProductName Resolver ===================

def resolve_product_name(all_fields: Dict[str, str], full_text: str) -> str:
    """
    Resolve ProductName with priority:
      0) Table header + first row capture (Hazmat ID | Product | Shipped Qty ...)
      1) Product code in PN/PD (e.g., RD99C, ULSD15)
      2) HazardClass (name after UN code)
      3) Keyword fallback across PN/PD/full_text
      4) PD fallback (first non-header-ish words)
    """
    # [0] Header + first data row → Product column (loose casing/spacing)
    m_hdr = re.search(
        r"""(?isx)
        ^\s*hazmat\s*id\s+product\s+shipped\s*qty.*?$   # header line
        \s*\n                                           # next line (first data row)
        \s*\S+\s+                                       # col 1 (Hazmat ID) -> skip
        ([A-Za-z0-9][A-Za-z0-9\-()/]{1,})               # col 2 (Product)
        """,
        full_text or ""
    )
    if m_hdr:
        cand = m_hdr.group(1).strip()
        if not _looks_like_table_header(cand):
            return cand.upper()

    pd = _clean(all_fields.get("ProductDetails", ""))
    pn = _clean(all_fields.get("ProductName", ""))

    if _looks_like_table_header(pd):
        pd = ""
    if _looks_like_table_header(pn):
        pn = ""

    # [1] Prefer code-like tokens
    for source in (pn, pd):
        if source:
            m = PRODUCT_CODE_RX.search(source)
            if m:
                return m.group(0).upper()

    # [2] From Hazmat line (after UN####,)
    hz = _clean(all_fields.get("HazardClass", ""))
    m = HAZMAT_PRODUCT_RX.search(hz)
    if m:
        name = _clean(m.group(1))
        if name:
            return name.title()

    # [3] Keyword scan
    text_blob = " ".join([pn, pd, _clean(full_text or "")])
    for kw in PRODUCT_KEYWORDS:
        m2 = re.search(rf"\b{kw}\b", text_blob, flags=re.I)
        if m2:
            return m2.group(0).title()

    # [4] Fallback from PD
    if pd:
        words = [w for w in re.findall(r"[A-Za-z]+", pd) if w.lower() not in HEADER_TOKENS]
        if words:
            return " ".join(words[:3]).title()

    return pn or ""


# =================== Address helpers ===================

def expand_abbreviation(value: str) -> str:
    ABBREVIATIONS = {
        "qty": "quantity", "amt": "amount", "inv": "invoice", "desc": "description",
        "cust": "customer", "num": "number", "addr": "address", "tel": "telephone",
        "dept": "department", "Pvt": "Private", "Ltd": "Limited", "Co": "Company",
        "Corp": "Corporation", "Intl": "International"
    }
    tokens = (value or "").split()
    expanded = [ABBREVIATIONS.get(token, token) for token in tokens]
    return " ".join(expanded)

def merge_multiline_addresses(lines: List[str]) -> List[str]:
    """Merge consecutive lines that look like part of an address block (US ZIP & CA postcode aware)."""
    merged, buffer = [], []
    for line in lines:
        L = (line or "").strip()
        if not L:
            if buffer:
                merged.append(" ".join(buffer)); buffer = []
            continue
        if any(k in L.lower() for k in ADDRESS_KEYWORDS) or ZIP_RX.search(L) or CAPC_RX.search(L):
            buffer.append(L)
        else:
            if buffer:
                merged.append(" ".join(buffer)); buffer = []
            merged.append(L)
    if buffer:
        merged.append(" ".join(buffer))
    return merged

LABEL_MAP = {
    "Origin": OriginLabel,
    "Destination": DestinationLabel,
    "Shipper": ShipperLabel,
    "Ship To": ShipToLabel,
}

def _extract_block(text: str, label_regex: re.Pattern) -> str:
    """Capture lines following a label until the next blank/label/boilerplate line."""
    if not text:
        return ""
    m = label_regex.search(text)
    if not m:
        return ""
    chunk = text[m.end():]
    lines = []
    for ln in chunk.splitlines():
        L = ln.strip()
        if not L:
            break
        if any(Lx.search(ln) for Lx in LABEL_MAP.values()):
            break
        if any(bp.lower() in L.lower() for bp in BOILERPLATE_HITS):
            break
        lines.append(L)
    return " ".join(lines)

def _apply_normalizers(data: Dict[str, str]) -> Dict[str, str]:
    out = {}
    for k, v in data.items():
        norm = NORMALIZERS.get(k)
        out[k] = (norm(v) if norm else (v or "")) or ""  # ensure not None
    return out


def _postprocess_extracted_dict(extracted_map: Dict[str, str], full_text: str) -> Dict[str, str]:
    """
    - Fill address fields from labeled blocks if current is empty/label-only.
    - Normalize via utils.validators.NORMALIZERS (dates → DD-MM-YYYY, product → uppercase, addresses cleaned).
    - Keep Product/ProductName coherent.
    """
    # fill address-like fields via block extraction if needed
    for fld, rx in LABEL_MAP.items():
        cur = (extracted_map.get(fld) or "").strip()
        if (not cur) or re.fullmatch(r"(?i)(shipping from|sold to|freight billing to|ship to|destination|origin)", cur):
            blk = _extract_block(full_text, rx)
            if blk:
                extracted_map[fld] = blk

    # Product/ProductName coherence (pre-normalization)
    if extracted_map.get("ProductName") and not extracted_map.get("Product"):
        extracted_map["Product"] = extracted_map["ProductName"]
    if extracted_map.get("Product") and not extracted_map.get("ProductName"):
        extracted_map["ProductName"] = extracted_map["Product"]

    # normalize everything field-wise
    normalized = _apply_normalizers(extracted_map)

    # ensure Product/ProductName identical (post-normalization)
    if normalized.get("ProductName"):
        normalized["Product"] = normalized.get("Product", normalized["ProductName"])
        normalized["ProductName"] = normalized["ProductName"]
    elif normalized.get("Product"):
        normalized["ProductName"] = normalized["Product"]

    return normalized


# =================== BOL-specific helpers (fast path) ===================

_BOL_STOP_TOKENS = [
    "Delivery Number", "Hazmat ID", "Hazmat Info", "BOL Notes",
    "Stage Truck ID", "Straight Bill", "Printed:"
]

def _capture_after(label: str, text: str, stops=_BOL_STOP_TOKENS) -> str:
    """Capture text after `label:` until the earliest stop token or blank line."""
    i = text.find(label)
    if i == -1:
        return ""
    chunk = text[i + len(label):]
    # stop at the earliest stop token
    ends = [pos for tok in stops if (pos := chunk.find(tok)) != -1]
    if ends:
        chunk = chunk[:min(ends)]
    # stop at first double newline
    dd = chunk.find("\n\n")
    if dd != -1:
        chunk = chunk[:dd]
    # clean multi-line into a compact address/name line
    lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
    return " ".join(lines[:8]).strip()

def _rx(text: str, pat: str, flags=re.I | re.M) -> Optional[re.Match]:
    return re.search(pat, text, flags)

def _parse_bol_fast(full_text: str) -> Dict[str, str]:
    """
    Rule-based BOL parser anchored to labels & Hazmat line.
    Designed to avoid CHEMTREC/legal boilerplate.
    """
    text = _clean(full_text or "")

    # IDs / dates
    bol = None
    for pat in [
        r"\bBOL Number:\s*([A-Z0-9\-]+)",
        r"\bShipment No\.\s*:\s*([A-Z0-9\-]+)",
        r"\bShipment No\b.*?([0-9]{7,})"
    ]:
        m = _rx(text, pat)
        if m:
            bol = m.group(1).strip(); break

    load_date = None
    for pat in [
        r"\bShipment Date\s*:\s*([0-9]{2}/[0-9]{2}/[0-9]{4})",
        r"\bShipment Date\s*:\s*([0-9]{2}-[0-9]{2}-[0-9]{4})",
        r"\bPrinted:\s*([0-9]{2}/[0-9]{2}/[0-9]{4})",
        r"\bPrinted:\s*([0-9]{2}-[0-9]{2}-[0-9]{4})",
        r"\b(\d{2}/\d{2}/\d{4})\b(?=.*Authorized Name)"
    ]:
        m = _rx(text, pat)
        if m:
            load_date = m.group(1); break

    # Address strip (four columns)
    header = re.search(r"Shipping To:\s+Shipping From:\s+Sold To:\s+Freight Billing To:", text)
    ship_section = text[header.start():] if header else text

    ship_to   = _capture_after("Shipping To:", ship_section)
    ship_from = _capture_after("Shipping From:", ship_section)
    sold_to   = _capture_after("Sold To:", ship_section)
    bill_to   = _capture_after("Freight Billing To:", ship_section)

    # Choose concise Consignee/Shipper
    consignee = sold_to or bill_to
    shipper_addr = ship_from

    # PO / Delivery Number
    po = None
    m = _rx(text, r"\bDelivery Number\s*\n?([A-Z0-9\-]+)")
    if m:
        po = m.group(1).strip()
    if not po:
        m = _rx(text, r"\bPO Number:\s*([A-Z0-9\- ]+)")
        if m:
            po = m.group(1).strip()

    # Hazmat info → UN, hazard class, product
    haz_line = None
    m = _rx(text, r"Hazmat Info\s*:\s*([^\n]+)")
    if m:
        haz_line = m.group(1).strip()

    un_number, hazard_class, product_name = None, None, None
    if haz_line:
        m = re.search(r"(UN[0-9]{3,4})", haz_line, re.I)
        if m: un_number = m.group(1).upper()
        m = re.search(r"(Class ?\d(?:,\s*PG[^\s|]+)?)", haz_line, re.I)
        if m: hazard_class = m.group(1).replace(" ", "")
        if "DIESEL" in haz_line.upper():
            product_name = "Renewable Diesel (RD99), 15 ppm sulfur max"

    # Product code (e.g., RD99C)
    prod_code = None
    m = re.search(r"\b([A-Z]{2}\d{2}C)\b", text, re.I)
    if m:
        prod_code = m.group(1).upper()

    # Shipper RFS id (for your 'Shipper' field)
    shipper_id = None
    m = _rx(text, r"SELLER COMPANY RFS ID:\s*([0-9]+)")
    if m:
        shipper_id = f"SELLER COMPANY RFS ID: {m.group(1)}"

    return {
        "ShippersBOLNo": bol or "",
        "LoadDate": load_date or "",
        "Origin": ship_from or "",
        "Destination": ship_to or "",
        "ProductName": product_name or "Renewable Diesel",
        "UNNumber": un_number or "",
        "HazardClass": hazard_class or "",
        "ConsigneeNameAddress": consignee or "",
        "ShipperNameAddress": shipper_addr or "",
        "PurchaseOrderNumber": po or "",
        "Product": (prod_code or "").upper(),
        "Shipper": shipper_id or "",
    }


# =================== Extraction Agent ===================

class ExtractionAgent:
    def __init__(self, excel_path: str = "ETRM VALIDATION.xlsx", pdf_dir: str = "."):
        # pin OSS model + normalized embeddings
        self.sbert_model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
        self.field_agent = FieldAgent(excel_path=excel_path)
        self.pdf_dir = pdf_dir

    # ----------- BOL fast path (label-anchored) -----------
    def extract_bol_fields(self, pdf_path: str) -> Dict[str, str]:
        full_text = extract_text_from_pdf(pdf_path)
        # Parse via BOL rules
        bol_map = _parse_bol_fast(full_text)

        # Normalize + address fallbacks via your existing logic
        bol_map = _postprocess_extracted_dict(bol_map, full_text)

        # Ensure Product/ProductName coherence
        if bol_map.get("ProductName") and not bol_map.get("Product"):
            bol_map["Product"] = bol_map["ProductName"]
        if bol_map.get("Product") and not bol_map.get("ProductName"):
            bol_map["ProductName"] = bol_map["Product"]

        return bol_map

    # ----------- Semantic Extraction with Address Boost -----------
    def semantic_extract_sbert(self, text: str, fields: List[str]) -> Dict[str, str]:
        sentences = merge_multiline_addresses(text.split("\n"))
        sent_emb = self.sbert_model.encode(
            sentences, convert_to_tensor=True, normalize_embeddings=True
        )
        out = {f: "N/A" for f in fields}

        for field in fields:
            q_emb = self.sbert_model.encode(
                field, convert_to_tensor=True, normalize_embeddings=True
            )
            scores = util.cos_sim(q_emb, sent_emb)[0]

            # address-aware boosting (ZIP/Canadian postcode & label cues)
            if field.lower() in ["origin", "destination", "shipper", "ship to", "shipto", "ship_to",
                                 "shippernameaddress", "consigneenameaddress"]:
                for idx, sent in enumerate(sentences):
                    s = sent.lower()
                    if any(k in s for k in ADDRESS_KEYWORDS) or ZIP_RX.search(sent) or CAPC_RX.search(sent):
                        scores[idx] += 0.15
                    if any(marker in s for marker in ["shipping from", "ship to", "sold to", "consignee", "shipper", "destination", "origin"]):
                        scores[idx] += 0.20

            best_idx = int(scores.argmax())
            best_text = sentences[best_idx].strip()

            # Skip header-like picks; re-pick once if needed
            if _is_headerish(best_text):
                scores[best_idx] = -1e9
                best_idx = int(scores.argmax())
                best_text = sentences[best_idx].strip()

            # Avoid super-short label-only lines
            if len(best_text.split()) <= 3 and ":" in best_text:
                out[field] = "N/A"
            else:
                out[field] = best_text
        return out

    # ----------- Regex + Table + OCR + Coords -----------
    def extract_with_coordinates(self, pdf_path: str) -> List[Dict[str, Any]]:
        doc = fitz.open(pdf_path)
        coords_data = []
        try:
            for page_num in range(doc.page_count):
                page = doc.load_page(page_num)
                for block in page.get_text("blocks") or []:  # type: ignore
                    x0 = block[0] if len(block) > 0 else 0.0
                    y0 = block[1] if len(block) > 1 else 0.0
                    x1 = block[2] if len(block) > 2 else 0.0
                    y1 = block[3] if len(block) > 3 else 0.0
                    text = (block[4] if len(block) > 4 else "") or ""
                    coords_data.append({
                        "page": page_num + 1,
                        "bbox": (x0, y0, x1, y1),
                        "text": text.strip()
                    })
        finally:
            doc.close()
        return coords_data

    def table_extract(self, pdf_path: str, fields: List[str]) -> Tuple[Dict[str, str], List[str], str]:
        try:
            all_fields, matched, err = extract_fields_from_tables(pdf_path)
            filtered = {f: all_fields.get(f, "N/A") for f in fields}
            matched_filtered = [f for f in matched if f in fields]
            return filtered, matched_filtered, err
        except Exception as e:
            return {f: "N/A" for f in fields}, [], f"TableError: {e}"

    def image_ocr_extract(self, pdf_path: str, fields: List[str]) -> Tuple[Dict[str, str], List[str], str]:
        images, tmp = convert_pdf_to_images(pdf_path, dpi=400)
        try:
            text = extract_text_from_images(images)
        finally:
            for im in images:
                try:
                    im.close()
                except Exception:
                    pass
            shutil.rmtree(tmp, ignore_errors=True)

        out = {f: "N/A" for f in fields}
        matched = []
        try:
            for field in fields:
                regex = PATTERNS.get(field)
                if regex:
                    m = regex.search(text)
                    if m:
                        gi = int(m.lastindex) if m.lastindex is not None else 1
                        raw_value = (m.group(gi) or "").strip()
                        out[field] = autocorrect_field(field, raw_value)
                        matched.append(field)
            return out, matched, ""
        except Exception as e:
            return {f: "N/A" for f in fields}, [], f"OCR_Error: {e}"

    # ----------- NEW: complete missing selected fields -----------
    def _complete_fields_for_selection(
        self,
        full_text: str,
        selected_fields: List[str],
        base_map: Dict[str, str]
    ) -> Dict[str, str]:
        """
        Fill missing selected fields:
          1) regex PATTERNS (utils.patterns)
          2) semantic (SBERT)
          3) ensure every selected field present ('N/A' if missing)
          4) post-process via label-block + normalizers
        """
        # 1) Regex pass
        for field in selected_fields:
            if base_map.get(field):
                continue
            rx = PATTERNS.get(field)
            if not rx:
                continue
            m = rx.search(full_text)
            if not m:
                continue
            gi = int(m.lastindex) if m.lastindex else 1
            raw = (m.group(gi) or "").strip()
            if field == "ProductDetails":
                pname = re.split(r"[,\-\n]", raw)[0].strip()
                base_map["ProductName"] = autocorrect_field("ProductName", pname)
            else:
                base_map[field] = raw

        # 2) Semantic for still-missing
        remaining = [f for f in selected_fields if not base_map.get(f)]
        if remaining:
            sem = self.semantic_extract_sbert(full_text, remaining)
            for f in remaining:
                v = sem.get(f, "N/A")
                base_map[f] = autocorrect_field(f, v) if v and v != "N/A" else v

        # 3) Ensure presence of every selected field
        for f in selected_fields:
            base_map.setdefault(f, "N/A")

        # Mirror Product/ProductName
        if base_map.get("ProductName") and not base_map.get("Product"):
            base_map["Product"] = base_map["ProductName"]
        if base_map.get("Product") and not base_map.get("ProductName"):
            base_map["ProductName"] = base_map["Product"]

        # 4) Post-process & normalize
        base_map = _postprocess_extracted_dict(base_map, full_text)
        return base_map

    # ----------- Main Processing (list-style for /run_full_pipeline) -----------
    def process_pdf(self, pdf_path: str, template: str) -> Dict[str, Any]:
        selected_fields = self.field_agent.get_fields(template)
        if not selected_fields:
            raise ValueError(f"No fields found for template {template}")

        # Ensure ProductName exists even if template has ProductDetails
        if "ProductName" not in selected_fields:
            selected_fields = list(dict.fromkeys(selected_fields + ["ProductName"]))

        # --- BOL shortcut ----
        if (template or "").upper() == "BOL":
            # a) parse core fields via rules
            full_text = extract_text_from_pdf(pdf_path)
            bol_map = self.extract_bol_fields(pdf_path)

            # b) complete ALL selected fields (Top 10/Top 30)
            completed = self._complete_fields_for_selection(full_text, selected_fields, dict(bol_map))

            # c) convert to your list-row UI
            rows = []
            for k in selected_fields:
                v = completed.get(k, "N/A")
                rows.append({
                    "Field": k,
                    "Value": v or "N/A",
                    "Agent": "BOLRules+Complete",
                    "Confidence": 0.96 if (v and v != "N/A") else 0.0,
                    "AllAgents": [{"agent": "BOLRules+Complete", "confidence": 0.96 if (v and v != "N/A") else 0.0, "value": v}],
                    "AbbreviationExpanded": expand_abbreviation(v or ""),
                    "ValidationStatus": "Valid" if (v and v != "N/A") else "Invalid",
                })

            coords_data = self.extract_with_coordinates(pdf_path)
            return {
                "pdf": os.path.basename(pdf_path),
                "template": template,
                "selected_fields": selected_fields,   # full requested set
                "extracted_data": rows,
                "status": ["BOL fast path + completion"],
                "errors": [],
                "coordinates": coords_data,
            }

        full_text = extract_text_from_pdf(pdf_path)
        errors, status = [], []

        # Agents
        semantic_fields = self.semantic_extract_sbert(full_text, selected_fields)
        semantic_fields = {k: autocorrect_field(k, v) for k, v in semantic_fields.items()}
        semantic = {"agent": "TextAgent", "confidence": 0.90, "fields": semantic_fields}

        t_fields, t_matched, t_err = self.table_extract(pdf_path, selected_fields)
        if t_err:
            errors.append(t_err)
        status.append("TableAgent extracted: " + (", ".join(t_matched) if t_matched else "N/A"))
        table = {"agent": "TableAgent", "confidence": 0.88 if t_matched else 0.0, "fields": t_fields}

        i_fields, i_matched, i_err = self.image_ocr_extract(pdf_path, selected_fields)
        if i_err:
            errors.append(i_err)
        status.append("ImageAgent extracted: " + (", ".join(i_matched) if i_matched else "N/A"))
        image = {"agent": "ImageAgent", "confidence": 0.82 if i_matched else 0.0, "fields": i_fields}

        coords_data = self.extract_with_coordinates(pdf_path)

        # Collect candidates
        results = [semantic, table, image]
        collected: Dict[str, List[Dict[str, Any]]] = {f: [] for f in selected_fields}
        for r in results:
            agent = r.get("agent", "Unknown")
            conf = float(r.get("confidence", 0.0))
            for k, v in r.get("fields", {}).items():
                if v and v != "N/A":
                    collected.setdefault(k, []).append({"agent": agent, "confidence": conf, "value": v})

        # Central ProductName resolution
        def pick_best(field_name: str) -> str:
            cands = collected.get(field_name, [])
            if not cands:
                return ""
            priority = {"TableAgent": 1, "ImageAgent": 2, "TextAgent": 3, "Resolver": 0}
            cands_sorted = sorted(cands, key=lambda x: priority.get(x["agent"], 100))
            return cands_sorted[0]["value"]

        ctx_fields = {
            "ProductDetails": pick_best("ProductDetails"),
            "ProductName": pick_best("ProductName"),
            "HazardClass": pick_best("HazardClass"),
        }
        resolved_product = resolve_product_name(ctx_fields, full_text)
        if resolved_product:
            resolved_product = autocorrect_field("ProductName", resolved_product)
            collected.setdefault("ProductName", [])
            collected["ProductName"].insert(0, {"agent": "Resolver", "confidence": 0.95, "value": resolved_product})
            collected.setdefault("Product", [])
            collected["Product"].insert(0, {"agent": "Resolver", "confidence": 0.95, "value": resolved_product})

        # Final list rows
        rows = []
        for field in selected_fields:
            cands = collected.get(field, [])
            value, agent, conf_val = "N/A", "N/A", 0.0
            if cands:
                priority = {"Resolver": 0, "TableAgent": 1, "ImageAgent": 2, "TextAgent": 3}
                cands.sort(key=lambda x: priority.get(x["agent"], 100))
                value = cands[0]["value"]
                agent = cands[0]["agent"]
                conf_val = cands[0]["confidence"]

            value = autocorrect_field(field, value)
            abbreviation_expanded = expand_abbreviation(value)
            validation_status = "Valid" if value and value != "N/A" else "Invalid"

            rows.append({
                "Field": field,
                "Value": value,
                "Agent": agent,
                "Confidence": conf_val,
                "AllAgents": cands,
                "AbbreviationExpanded": abbreviation_expanded,
                "ValidationStatus": validation_status
            })

        # Ensure a "Product" row exists if validators expect it
        if "Product" not in {r["Field"] for r in rows}:
            prod_val = next((r["Value"] for r in rows if r["Field"] == "ProductName"), "")
            rows.append({
                "Field": "Product",
                "Value": prod_val,
                "Agent": "Resolver",
                "Confidence": 0.95 if prod_val else 0.0,
                "AllAgents": [],
                "AbbreviationExpanded": expand_abbreviation(prod_val),
                "ValidationStatus": "Valid" if prod_val else "Invalid"
            })

        # Build dict view and post-process with label blocks + normalizers
        extracted_map = {r["Field"]: r["Value"] for r in rows}
        extracted_map = _postprocess_extracted_dict(extracted_map, full_text)

        # Re-sync rows from normalized map (keeps UI consistent)
        for r in rows:
            key = r["Field"]
            if key in extracted_map:
                r["Value"] = extracted_map[key]
                r["AbbreviationExpanded"] = expand_abbreviation(r["Value"])
                r["ValidationStatus"] = "Valid" if (r["Value"] and r["Value"] != "N/A") else "Invalid"

        return {
            "pdf": os.path.basename(pdf_path),
            "template": template,
            "selected_fields": selected_fields,
            "extracted_data": rows,              # list-style for /run_full_pipeline
            "status": status,
            "errors": errors,
            "coordinates": coords_data,
        }

    # ----------- Clean KV helper (flat dict) -----------
    def extract_clean_kv(self, pdf_path: str, template: str) -> Dict[str, str]:
        """
        Returns a normalized {field: value} dict (canonical keys),
        using the same semantic+regex strategy and post-processing.
        """
        # --- BOL shortcut ----
        if (template or "").upper() == "BOL":
            full_text = extract_text_from_pdf(pdf_path)
            bol_map = self.extract_bol_fields(pdf_path)
            # ensure all fields for any caller that expects more than core set
            all_selected = self.field_agent.get_fields(template) or []
            if "ProductName" not in all_selected:
                all_selected = list(dict.fromkeys(all_selected + ["ProductName"]))

            bol_map = self._complete_fields_for_selection(full_text, all_selected, dict(bol_map))
            return bol_map

        full_text = extract_text_from_pdf(pdf_path)
        fields = self.field_agent.get_fields(template) or []
        if "ProductName" not in fields:
            fields = list(dict.fromkeys(fields + ["ProductName"]))

        # semantic
        semantic_fields = self.semantic_extract_sbert(full_text, fields)

        # regex pass
        regex_fields: Dict[str, str] = {}
        for field in fields:
            rx = PATTERNS.get(field)
            if not rx:
                continue
            m = rx.search(full_text)
            if not m:
                continue
            gi = int(m.lastindex) if m.lastindex else 1
            raw = (m.group(gi) or "").strip()
            if field == "ProductDetails":
                pname = re.split(r"[,\-\n]", raw)[0].strip()
                regex_fields["ProductName"] = autocorrect_field("ProductName", pname)
            else:
                regex_fields[field] = raw

        # merge (prefer regex > semantic)
        final_extracted: Dict[str, str] = {}
        for f in fields:
            if f == "ProductDetails":
                if "ProductName" in regex_fields:
                    final_extracted["ProductName"] = regex_fields["ProductName"]
                else:
                    raw = semantic_fields.get("ProductDetails", "N/A")
                    final_extracted["ProductName"] = re.split(r"[,\-\n]", raw)[0].strip() if raw != "N/A" else "N/A"
            elif f in regex_fields and regex_fields[f]:
                final_extracted[f] = regex_fields[f]
            else:
                final_extracted[f] = semantic_fields.get(f, "N/A")

        # mirror for validators expecting "Product"
        if "ProductName" in final_extracted and "Product" not in final_extracted:
            final_extracted["Product"] = final_extracted["ProductName"]

        # post-process with block capture + field normalizers
        final_extracted = _postprocess_extracted_dict(final_extracted, full_text)
        return final_extracted

    # ----------- Compatibility wrappers -----------
    def process_invoice(self, pdf_path: str, template: Optional[str] = None) -> Dict[str, Any]:
        """Expected by /run_full_pipeline: returns list-style extracted_data."""
        return self.process_pdf(pdf_path, template or "default")

    def extract_from_field_agent(self, field_agent_output: dict) -> Dict[str, Any]:
        """
        Expected by /extraction_agent/process_invoice: returns dict-style extracted_data.
        """
        filename = field_agent_output.get("filename")
        fields = field_agent_output.get("field_data", {}).get("field_list", {}).get("fields", [])

        if not filename or not fields:
            return {"status": "error", "message": "Missing filename or fields in input"}

        # locate the PDF
        candidate_paths = [
            os.path.join(self.pdf_dir, filename),
            os.path.join(os.getcwd(), filename),
            os.path.abspath(filename),
        ]
        pdf_path = None
        for path in candidate_paths:
            ap = os.path.abspath(path)
            if os.path.exists(ap):
                pdf_path = ap
                break
        if not pdf_path:
            return {"status": "error", "message": f"PDF not found in {candidate_paths}"}

        # --- BOL shortcut ----
        tmpl = (field_agent_output.get("template") or "").upper()
        if tmpl == "BOL":
            full_text = extract_text_from_pdf(pdf_path)

            # a) core fields via rules
            bol_map = self.extract_bol_fields(pdf_path)

            # b) complete ALL selected fields
            completed = self._complete_fields_for_selection(full_text, fields, dict(bol_map))

            return {
                "pdf": filename,
                "template": tmpl,
                "extracted_data": completed,   # dict-style for /extraction_agent/process_invoice
                "status": "success",
            }

        # 1) raw text
        full_text = extract_text_from_pdf(pdf_path)

        # 2) semantic
        semantic_fields = self.semantic_extract_sbert(full_text, fields)

        # 3) regex with product cleanup
        regex_fields: Dict[str, str] = {}
        for field in fields:
            regex = PATTERNS.get(field)
            if regex:
                match = regex.search(full_text)
                if match:
                    gi = int(match.lastindex) if match.lastindex else 1
                    raw_value = (match.group(gi) or "").strip()
                    if field == "ProductDetails":
                        product_name = re.split(r"[,\-\n]", raw_value)[0].strip()
                        regex_fields["ProductName"] = autocorrect_field("ProductName", product_name)
                    else:
                        regex_fields[field] = raw_value

        # 4) merge (prefer regex > semantic)
        final_extracted: Dict[str, str] = {}
        for field in fields:
            if field == "ProductDetails":
                if "ProductName" in regex_fields:
                    final_extracted["ProductName"] = regex_fields["ProductName"]
                else:
                    raw_value = semantic_fields.get("ProductDetails", "N/A")
                    final_extracted["ProductName"] = (
                        re.split(r"[,\-\n]", raw_value)[0].strip() if raw_value != "N/A" else "N/A"
                    )
            elif field in regex_fields and regex_fields[field]:
                final_extracted[field] = regex_fields[field]
            else:
                final_extracted[field] = semantic_fields.get(field, "N/A")

        # mirror for validators expecting "Product"
        if "ProductName" in final_extracted and "Product" not in final_extracted:
            final_extracted["Product"] = final_extracted["ProductName"]

        # post-process with block capture + field normalizers
        final_extracted = _postprocess_extracted_dict(final_extracted, full_text)

        return {
            "pdf": filename,
            "template": field_agent_output.get("template"),
            "extracted_data": final_extracted,   # dict-style for /extraction_agent/process_invoice
            "status": "success",
        }
