import os
import re
import json
import nltk
import spacy
from typing import Optional, List, Dict, Any, Tuple
from nltk.corpus import wordnet as wn

# Optional heavy deps are lazy-loaded
_sentence_model = None
def _get_sbert():
    global _sentence_model
    if _sentence_model is None:
        from sentence_transformers import SentenceTransformer
        _sentence_model = SentenceTransformer("all-mpnet-base-v2")
    return _sentence_model

from agents.chroma_store import ChromaStore

# NLTK data
nltk.download("wordnet", quiet=True)
nltk.download("omw-1.4", quiet=True)

# --------- simple PDF reader (fitz) ----------
def _read_pdf_text(path: str) -> str:
    try:
        import fitz
        doc = fitz.open(path)
        texts = []
        for p in doc:
            texts.append(p.getText("text") or "") #type: ignore
        doc.close()
        return "\n".join(texts)
    except Exception:
        return ""

# --------- regex cues to auto-detect labels ----------
FIELD_CUES: Dict[str, re.Pattern] = {
    "ShippersBOLNo": re.compile(r"(bill\s*of\s*lading|bol|b/?l).{0,12}(no\.?|number|#)", re.I),
    "LoadDate": re.compile(r"(load|pickup|ship).{0,6}(date|dt)", re.I),
    "Origin": re.compile(r"(origin|ship\s*from|from|pickup\s*location|place\s*of\s*receipt)", re.I),
    "Destination": re.compile(r"(destination|ship\s*to|to|place\s*of\s*delivery)", re.I),
    "Shipper": re.compile(r"(shipper|consignor|from\s*party)", re.I),
    "Consignee": re.compile(r"(consignee|receiver|to\s*party|delivery\s*party)", re.I),
    "Carrier": re.compile(r"(carrier|transporter|motor\s*carrier|logistics\s*provider)", re.I),
    "SCAC": re.compile(r"\bscac\b|\bscac\s*code\b|\bcarrier\s*code\b", re.I),
    "TotalWeight": re.compile(r"(total|gross).{0,8}weight|\bwt\b", re.I),
    "TotalPieces": re.compile(r"(total).{0,8}(pieces|pkgs|packages)|\bpieces\b|\bpkgs?\b", re.I),
    "PONumber": re.compile(r"(po|p/o).{0,5}(#|no|number)|purchase\s*order", re.I),
    "TrailerNumber": re.compile(r"(trailer|trlr|vehicle).{0,8}(#|no|number)", re.I),
    "PRONumber": re.compile(r"\bpro\b.{0,5}(#|no|number)|tracking\s*(#|no|number)|reference\s*(#|no|number)", re.I),
    "SealNumber": re.compile(r"seal.{0,4}(#|no|number|id)", re.I),
    "NMFC": re.compile(r"\bnmfc\b|\bcommodity\s*code\b", re.I),
    "Class": re.compile(r"(freight\s*)?class\b", re.I),
    "FreightTerms": re.compile(r"(freight\s*terms|prepaid|collect|\bFOB\b)", re.I),
    "Incoterms": re.compile(r"\bincoterms?\b|\bINCO\s*terms?\b|\bdelivery\s*terms\b", re.I),
    "ContactPhone": re.compile(r"\b(phone|tel|telephone)\b", re.I),
    "ContactEmail": re.compile(r"\b(e-?mail|email)\b", re.I),
}

def _normalize_label(snippet: str) -> str:
    snippet = re.sub(r"\s+", " ", snippet.strip())
    snippet = re.sub(r"[^A-Za-z0-9#/\-\s]", "", snippet)
    return snippet[:40].strip()


class FieldAgent:
    """
    Drop-in upgrade:
    - Loads PDF-driven synonyms (harvested labels) and merges with your JSON/Excel/Chroma/WordNet/spaCy/SBERT.
    - Exposes abbreviations for Auto-Correction agent.
    - Keeps your existing API (set_template, get_fields, process_fields, …).
    """

    def __init__(
        self,
        excel_path: Optional[str] = None,
        json_syn_path: Optional[str] = None,      # legacy JSON (transportation_fields.json)
        persist_dir: Optional[str] = None,
        pdf_dir: Optional[str] = None,            # NEW: learn synonyms from these PDFs
        proposed_config_path: Optional[str] = None # NEW: fields_config_proposed.json (optional)
    ):
        # -------------- Load proposed config (templates+synonyms+abbrev) --------------
        self.templates_from_config: Dict[str, Dict[str, List[str]]] = {}
        self.synonyms_from_config: Dict[str, List[str]] = {}
        self.abbreviations: Dict[str, str] = {}

        if proposed_config_path and os.path.exists(proposed_config_path):
            with open(proposed_config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self.templates_from_config = cfg.get("templates", {})
            self.synonyms_from_config = cfg.get("synonyms", {})
            self.abbreviations = cfg.get("abbreviations", {})

        # -------------- JSON/Excel legacy synonyms --------------
        if json_syn_path and os.path.exists(json_syn_path):
            with open(json_syn_path, "r", encoding="utf-8") as f:
                legacy_map = json.load(f)
        else:
            default_path = os.path.join(os.path.dirname(__file__), "..", "config", "transportation_fields.json")
            if os.path.exists(default_path):
                with open(default_path, "r", encoding="utf-8") as f:
                    legacy_map = json.load(f)
            else:
                legacy_map = {}
        self.synonym_map: Dict[str, List[str]] = legacy_map

        # Excel field definitions (optional)
        self.excel_fields: Dict[str, List[Dict[str, Any]]] = {}
        if excel_path and os.path.exists(excel_path):
            import pandas as pd
            df = pd.read_excel(excel_path)
            for _, row in df.iterrows():
                template = str(row.get("template", "general")).strip()
                field_name = str(row.get("fieldname"))
                synonyms = (
                    str(row.get("synonyms", "")).split(",")
                    if row.get("synonyms")
                    else []
                )
                self.excel_fields.setdefault(template, []).append({
                    "field_name": field_name,
                    "synonyms": [s.strip() for s in synonyms if s.strip()],
                })

        # -------------- Chroma --------------
        self.chroma = ChromaStore(persist_dir)

        # -------------- Field Catalog (YOUR lists locked in) --------------
        self.FIELD_CATALOG: Dict[str, Dict[str, List[str]]] = self.templates_from_config or {
            "BOL": {
                "Top 10": [
                    "ShippersBOLNo","LoadDate","Origin","Destination",
                    "ProductDetails","UNNumber","HazardClass","ConsigneeNameAddress",
                    "ShipperNameAddress","PurchaseOrderNumber",
                ],
                "Top 30": [
                    "CarrierName","CarrierSCAC","SealNumber","ContainerNumber","NetGallons",
                    "GrossGallons","BillTo","Notes","DriverName","DriverLicense","VehicleNumber",
                    "BatchNumber","Terminal","ModeOfTransport","InvoiceNumber","ShippingDate",
                    "ArrivalDate","BillOfLadingDate","UNHazmatCode","FreightTerm","Temperature",
                    "Gravity","DocumentRefNumber","State","DestinationState","OriginState",
                    "TaxInfo","Country","CommodityCode","HazmatInformation",
                ],
            },
            "Terminal": {
                "Top 10": [
                    "TerminalID","LoadDate","ProductName","NetGallons","GrossGallons",
                    "Temperature","Gravity","CarrierName","DriverName","BOLNumber",
                ],
                "Top 30": [
                    "SealNumber","ContainerNumber","VehicleNumber","ShipperNameAddress","ConsigneeNameAddress",
                    "InvoiceNumber","State","ModeOfTransport","HazmatInformation","UNNumber","HazardClass",
                    "ShippingDate","ArrivalDate","Country","TaxInfo","Notes","BillTo","BatchNumber",
                    "DocumentRefNumber","PurchaseOrderNumber","TerminalName","City","ZipCode","CommodityCode",
                    "FreightTerm","Origin","Destination","UNHazmatCode","DriverLicense","CarrierSCAC",
                ],
            },
        }

        # -------------- Equivalence aliases (normalize common variants) --------------
        self.EQUIVALENCE_ALIASES: Dict[str, List[str]] = {
            "ConsigneeNameAddress": ["Consignee", "Consignee Name", "Consignee Address", "To Party", "Receiver"],
            "ShipperNameAddress":   ["Shipper", "Shipper Name", "Shipper Address", "From Party", "Consignor"],
            "PurchaseOrderNumber":  ["PONumber", "PO #", "PO No", "Purchase Order", "Customer PO"],
            "CarrierSCAC":          ["SCAC", "SCAC Code", "Carrier Code"],
            "ShippersBOLNo":        ["BOLNumber", "BOL No", "BOL #", "B/L No", "Bill of Lading No"],
            "FreightTerm":          ["FreightTerms", "FOB", "Prepaid/Collect"],
            "UNHazmatCode":         ["UNNumber", "UN No", "UN Code"],
            "ProductDetails":       ["ProductName", "Commodity", "Material"],
        }

        # -------------- Fallback synonyms --------------
        self.fallback_synonyms: Dict[str, List[str]] = {
            "Origin": ["ShipFrom", "Source"],
            "Destination": ["ShipTo", "Receiver"],
            "ProductDetails": ["ProductName", "Commodity"],
            "ShippersBOLNo": ["BOLNumber", "BOL", "B/L No", "BOL No", "BOL #"],
            "ConsigneeNameAddress": ["Consignee", "ReceiverInfo"],
            "ShipperNameAddress": ["Shipper", "SenderInfo"],
        }

        # -------------- spaCy --------------
        self.spacy_nlp = self._load_spacy_model()

        # -------------- embeddings (lazy) --------------
        self.field_embeddings: Dict[str, Any] = {}
        self._precompute_embeddings()

        # -------------- PDF harvesting --------------
        self.pdf_dir = pdf_dir
        self.harvested_synonyms: Dict[str, List[str]] = self._harvest_from_pdfs(pdf_dir) if pdf_dir else {}

        # -------------- runtime --------------
        self.current_template: Optional[str] = None

    # ---------- spaCy ----------
    def _load_spacy_model(self):
        for model in ["en_core_web_md", "en_core_web_lg", "en_core_web_sm"]:
            try:
                return spacy.load(model)
            except OSError:
                continue
        raise RuntimeError("No spaCy model found! Please install one, e.g.: python -m spacy download en_core_web_sm")

    # ---------- embeddings for SBERT ----------
    def _precompute_embeddings(self):
        all_fields = set()
        for sets in self.FIELD_CATALOG.values():
            for group in sets.values():
                all_fields.update(group)
        model = _get_sbert()
        for field in all_fields:
            if field not in self.field_embeddings:
                self.field_embeddings[field] = model.encode(field, convert_to_tensor=True)

    # ---------- Template / Field access ----------
    def set_template(self, template: str):
        self.current_template = template

    def get_fields(self, mode: str) -> List[str]:
        if not self.current_template:
            return []
        return self.FIELD_CATALOG.get(self.current_template, {}).get(mode, [])

    def get_all_fields(self) -> List[str]:
        if not self.current_template:
            return []
        cat = self.FIELD_CATALOG.get(self.current_template, {})
        return list({*cat.get("Top 10", []), *cat.get("Top 30", [])})

    # ---------- Synonym sources ----------
    def get_manual_synonyms(self, field_name: str) -> List[str]:
        # precedence: proposed_config → legacy JSON → fallback
        if field_name in self.synonyms_from_config:
            base = self.synonyms_from_config[field_name]
        elif field_name in self.synonym_map:
            base = self.synonym_map[field_name]
        else:
            base = self.fallback_synonyms.get(field_name, [])
        # ensure canonical name present
        base = list(dict.fromkeys(list(base) + [field_name]))
        return base

    def get_wordnet_synonyms(self, field_name: str) -> List[str]:
        wn_syns = set()
        synsets = wn.synsets(field_name.replace(" ", "_"))
        for syn in synsets:
            for lemma in getattr(syn, "lemmas", lambda: [])():
                wn_syns.add(lemma.name().replace("_", " "))
        return sorted(wn_syns)

    def get_spacy_similar(self, field_name: str, top_n: int = 3) -> List[str]:
        base_doc = self.spacy_nlp(field_name)
        sims: List[Tuple[str, float]] = []
        for candidate in self.get_all_fields():
            if candidate.lower() == field_name.lower():
                continue
            score = base_doc.similarity(self.spacy_nlp(candidate))
            sims.append((candidate, score))
        sims.sort(key=lambda x: x[1], reverse=True)
        return [term for term, _ in sims[:top_n]]

    def get_sbert_candidates(self, field_name: str) -> List[Tuple[str, float]]:
        model = _get_sbert()
        query_emb = model.encode(field_name, convert_to_tensor=True)
        out: List[Tuple[str, float]] = []
        for candidate, emb in self.field_embeddings.items():
            if candidate.lower() == field_name.lower():
                continue
            # cosine sim via torch matmul; sentence_transformers util also fine
            score = float((query_emb @ emb.T).cpu().item()) if hasattr(query_emb, "cpu") else 0.0
            out.append((candidate, score))
        out.sort(key=lambda x: x[1], reverse=True)
        return out[:5]

    # ---------- PDF harvesting ----------
    def _harvest_from_pdfs(self, pdf_dir: Optional[str]) -> Dict[str, List[str]]:
        """
        Learn label variants directly from PDFs using FIELD_CUES.
        """
        if not pdf_dir or not os.path.isdir(pdf_dir):
            return {}
        harvested: Dict[str, set] = {}
        for root, _, files in os.walk(pdf_dir):
            for f in files:
                if not f.lower().endswith(".pdf"):
                    continue
                text = _read_pdf_text(os.path.join(root, f))
                for field, pat in FIELD_CUES.items():
                    hits = list(pat.finditer(text))
                    labels = set()
                    for m in hits:
                        span = text[max(0, m.start()-25): m.end()+25]
                        labels.add(_normalize_label(span))
                    if labels:
                        harvested.setdefault(field, set()).update(
                            {l for l in labels if 2 <= len(l) <= 40}
                        )
        return {k: sorted(list(v)) for k, v in harvested.items()}

    # ---------- Abbreviations ----------
    def get_abbreviations(self) -> Dict[str, str]:
        if self.abbreviations:
            return self.abbreviations
        return {
            "IL": "Illinois", "IN": "Indiana", "CA": "California", "TX": "Texas", "NY": "New York",
            "lbs": "pounds", "LB": "pounds", "LBs": "pounds", "pcs": "pieces", "PKGS": "pieces"
        }

    # ---------- Synonyms with scores (unchanged interface) ----------
    def get_synonyms_with_scores(self, field_name: str, use_llm: bool = False) -> Dict[str, Any]:
        results: List[Dict[str, Any]] = []

        # Manual / config
        for syn in self.get_manual_synonyms(field_name):
            results.append({"value": syn, "score": 1.0, "technique": "JSON/Config"})

        # PDF harvested
        for syn in self.harvested_synonyms.get(field_name, []):
            results.append({"value": syn, "score": 0.98, "technique": "PDF-Harvest"})

        # WordNet
        for syn in self.get_wordnet_synonyms(field_name):
            results.append({"value": syn, "score": 0.95, "technique": "WordNet"})

        # spaCy similar
        for syn in self.get_spacy_similar(field_name):
            results.append({"value": syn, "score": 0.93, "technique": "spaCy"})

        # SBERT candidates (only catalog terms; robust but safe)
        for cand, sc in self.get_sbert_candidates(field_name):
            results.append({"value": cand, "score": round(sc, 4), "technique": "SBERT"})

        # Optional LLM (off by default)
        if use_llm:
            try:
                import ollama
                prompt = f"Give 5 short synonyms for '{field_name}' in transportation/logistics context."
                resp = ollama.chat(model="mistral", messages=[{"role": "user", "content": prompt}])
                llm_syns = [s.strip() for s in resp["message"]["content"].split(",") if s.strip()]
                for syn in llm_syns:
                    results.append({"value": syn, "score": 0.9, "technique": "LLM"})
            except Exception as e:
                print(f"[WARN] LLM synonym generation failed: {e}")

        # Dedup, prefer higher score
        dedup: Dict[str, Dict[str, Any]] = {}
        for r in results:
            v = r["value"]
            if v not in dedup or r["score"] > dedup[v]["score"]:
                dedup[v] = r
        results = sorted(dedup.values(), key=lambda x: x["score"], reverse=True)

        top3 = results[:3]
        final = top3[0] if top3 else None
        return {
            "top_3": top3,
            "final_choice": final["value"] if final else None,
            "final_score": final["score"] if final else None,
            "technique": final["technique"] if final else None,
        }

    # ---------- Chroma ----------
    def get_field_rules_from_chroma(self, template: str):
        return self.chroma.get_field_rules_by_template(template)

    def upsert_field_rule(self, template: str, field_name: str, aliases: List[str], rules: Dict[str, Any]):
        self.chroma.upsert_field_rule(template, field_name, aliases, rules)

    def search_field_in_chroma(self, query: str, template: Optional[str] = None, n: int = 5):
        return self.chroma.search_fields(query, template, n)

    # ---------- Orchestration ----------
    def process_fields(
        self,
        mode: str,
        match_mode: str = "Direct Header Matching",
        custom_fields: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Returns the merged synonym set per field (manual/config + PDF-harvest + Chroma + WordNet + spaCy + SBERT + equivalence),
        so your ExtractionAgent has the strongest label coverage.
        """
        if mode.lower().strip() == "custom" and custom_fields:
            selected_fields = custom_fields
        else:
            selected_fields = self.get_fields(mode)

        template = self.current_template or ""
        chroma_rules = self.get_field_rules_from_chroma(template)
        chroma_map = {r["field"]: r.get("aliases", []) for r in chroma_rules}

        def merged_for(field: str) -> Dict[str, Any]:
            manual     = self.get_manual_synonyms(field)
            pdfsyn     = self.harvested_synonyms.get(field, [])
            chroma     = chroma_map.get(field, [])
            wn_syn     = self.get_wordnet_synonyms(field)
            spacy_syn  = self.get_spacy_similar(field)
            sbert_pack = self.get_synonyms_with_scores(field)
            equiv      = self.EQUIVALENCE_ALIASES.get(field, [])

            merged = []
            merged.extend(manual)
            merged.extend(pdfsyn)
            merged.extend(chroma)
            merged.extend(wn_syn)
            merged.extend(spacy_syn)
            merged.extend([x["value"] for x in sbert_pack.get("top_3", [])])
            merged.extend(equiv)

            # de-dup while preserving order
            seen, uniq = set(), []
            for m in merged:
                m = (m or "").strip()
                if not m or m.lower() in seen:
                    continue
                seen.add(m.lower())
                uniq.append(m)

            return {"aliases": uniq[:30], "sbert_top": sbert_pack}

        field_synonyms = {field: merged_for(field) for field in selected_fields}

        return {
            "status": "success",
            "template": self.current_template,
            "field_list": {"count": len(selected_fields), "fields": selected_fields},
            "field_synonyms": field_synonyms,
            "abbreviations": self.get_abbreviations(),
            "match_mode": match_mode,
            "source": {
                "config": bool(self.synonyms_from_config),
                "legacy_json": bool(self.synonym_map),
                "excel": bool(self.excel_fields),
                "pdf_harvested": bool(self.harvested_synonyms),
                "chroma": bool(chroma_rules),
            },
        }
