import os
import json
import nltk
import spacy
from typing import Optional, List, Dict, Any
from nltk.corpus import wordnet as wn
from sentence_transformers import SentenceTransformer, util

# Import Chroma wrapper
from agents.chroma_store import ChromaStore


# Download required NLTK data
nltk.download("wordnet", quiet=True)
nltk.download("omw-1.4", quiet=True)


class FieldAgent:
    def __init__(
        self,
        excel_path: Optional[str] = None,
        json_syn_path: Optional[str] = None,
        persist_dir: Optional[str] = None,
    ):
        # ---------------- JSON/Excel Synonyms ----------------
        # Load transport synonyms from JSON
        if json_syn_path and os.path.exists(json_syn_path):
            with open(json_syn_path, "r", encoding="utf-8") as f:
                self.synonym_map: Dict[str, List[str]] = json.load(f)
        else:
            synonyms_path = os.path.join(
                os.path.dirname(__file__), "..", "config", "transportation_fields.json"
            )
            if os.path.exists(synonyms_path):
                with open(synonyms_path, "r", encoding="utf-8") as f:
                    self.synonym_map: Dict[str, List[str]] = json.load(f)
            else:
                self.synonym_map = {}

        # Load Excel field definitions if path is provided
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
                if template not in self.excel_fields:
                    self.excel_fields[template] = []
                self.excel_fields[template].append(
                    {
                        "field_name": field_name,
                        "synonyms": [s.strip() for s in synonyms if s.strip()],
                    }
                )

        # ---------------- ChromaDB ----------------
        self.chroma = ChromaStore(persist_dir)

        # ---------------- Field Catalog ----------------
        self.FIELD_CATALOG: Dict[str, Dict[str, List[str]]] = {
            "BOL": {
                "Top 10": [
                    "ShippersBOLNo",
                    "LoadDate",
                    "Origin",
                    "Destination",
                    "ProductDetails",
                    "UNNumber",
                    "HazardClass",
                    "ConsigneeNameAddress",
                    "ShipperNameAddress",
                    "PurchaseOrderNumber",
                ],
                "Top 30": [
                    "CarrierName",
                    "CarrierSCAC",
                    "SealNumber",
                    "ContainerNumber",
                    "NetGallons",
                    "GrossGallons",
                    "BillTo",
                    "Notes",
                    "DriverName",
                    "DriverLicense",
                    "VehicleNumber",
                    "BatchNumber",
                    "Terminal",
                    "ModeOfTransport",
                    "InvoiceNumber",
                    "ShippingDate",
                    "ArrivalDate",
                    "BillOfLadingDate",
                    "UNHazmatCode",
                    "FreightTerm",
                    "Temperature",
                    "Gravity",
                    "DocumentRefNumber",
                    "State",
                    "DestinationState",
                    "OriginState",
                    "TaxInfo",
                    "Country",
                    "CommodityCode",
                    "HazmatInformation",
                ],
            },
            "Terminal": {
                "Top 10": [
                    "TerminalID",
                    "LoadDate",
                    "ProductName",
                    "NetGallons",
                    "GrossGallons",
                    "Temperature",
                    "Gravity",
                    "CarrierName",
                    "DriverName",
                    "BOLNumber",
                ],
                "Top 30": [
                    "SealNumber",
                    "ContainerNumber",
                    "VehicleNumber",
                    "ShipperNameAddress",
                    "ConsigneeNameAddress",
                    "InvoiceNumber",
                    "State",
                    "ModeOfTransport",
                    "HazmatInformation",
                    "UNNumber",
                    "HazardClass",
                    "ShippingDate",
                    "ArrivalDate",
                    "Country",
                    "TaxInfo",
                    "Notes",
                    "BillTo",
                    "BatchNumber",
                    "DocumentRefNumber",
                    "PurchaseOrderNumber",
                    "TerminalName",
                    "City",
                    "ZipCode",
                    "CommodityCode",
                    "FreightTerm",
                    "Origin",
                    "Destination",
                    "UNHazmatCode",
                    "DriverLicense",
                    "CarrierSCAC",
                ],
            },
        }

        # ---------------- Hardcoded Fallback Synonyms ----------------
        self.fallback_synonyms: Dict[str, List[str]] = {
            "Origin": ["ShipFrom", "Source"],
            "Destination": ["ShipTo", "Receiver"],
            "ProductDetails": ["ProductName", "Commodity"],
            "ShippersBOLNo": ["BOLNumber", "BOL"],
            "ConsigneeNameAddress": ["Consignee", "ReceiverInfo"],
            "ShipperNameAddress": ["Shipper", "SenderInfo"],
        }

        # ---------------- NLP Models ----------------
        self.model = SentenceTransformer("all-mpnet-base-v2")
        self.spacy_nlp = self._load_spacy_model()

        self.field_embeddings: Dict[str, Any] = {}
        self.current_template: Optional[str] = None
        self._precompute_embeddings()

    # ---------------- spaCy + Embeddings ----------------
    def _load_spacy_model(self):
        for model in ["en_core_web_md", "en_core_web_lg", "en_core_web_sm"]:
            try:
                nlp = spacy.load(model)
                print(f"[INFO] Loaded spaCy model: {model}")
                return nlp
            except OSError:
                continue
        raise RuntimeError("No spaCy model found!")

    def _precompute_embeddings(self):
        for template, sets in self.FIELD_CATALOG.items():
            for field_group in sets.values():
                for field in field_group:
                    if field not in self.field_embeddings:
                        self.field_embeddings[field] = self.model.encode(
                            field, convert_to_tensor=True
                        )

    # ---------------- Template / Field Access ----------------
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
        return list(set(cat.get("Top 10", []) + cat.get("Top 30", [])))

    # ---------------- Synonym Sources ----------------
    def get_manual_synonyms(self, field_name: str) -> List[str]:
        if field_name in self.synonym_map:
            return self.synonym_map[field_name]
        return self.fallback_synonyms.get(field_name, [])

    def get_wordnet_synonyms(self, field_name: str) -> List[str]:
        wn_syns = set()
        synsets = wn.synsets(field_name.replace(" ", "_"))
        for syn in synsets:
            if syn and hasattr(syn, "lemmas"):
                for lemma in syn.lemmas():
                    wn_syns.add(lemma.name().replace("_", " "))
        return list(wn_syns)

    def get_spacy_similar(self, field_name: str, top_n: int = 3) -> List[str]:
        base_doc = self.spacy_nlp(field_name)
        sims = []
        for candidate in self.get_all_fields():
            if candidate.lower() == field_name.lower():
                continue
            score = base_doc.similarity(self.spacy_nlp(candidate))
            sims.append((candidate, score))
        sims.sort(key=lambda x: x[1], reverse=True)
        return [term for term, _ in sims[:top_n]]

    def get_synonyms_with_scores(
        self, field_name: str, use_llm: bool = False
    ) -> Dict[str, Any]:
        results: List[Dict[str, Any]] = []

        # JSON/manual
        for syn in self.get_manual_synonyms(field_name):
            results.append({"value": syn, "score": 1.0, "technique": "JSON"})

        # WordNet
        for syn in self.get_wordnet_synonyms(field_name):
            results.append({"value": syn, "score": 0.95, "technique": "WordNet"})

        # spaCy
        for syn in self.get_spacy_similar(field_name):
            results.append({"value": syn, "score": 0.93, "technique": "spaCy"})

        # SBERT
        query_emb = self.model.encode(field_name, convert_to_tensor=True)
        for candidate, emb in self.field_embeddings.items():
            if candidate.lower() != field_name.lower():
                score = util.cos_sim(query_emb, emb)[0][0].item()
                results.append(
                    {
                        "value": candidate,
                        "score": round(score, 4),
                        "technique": "SBERT",
                    }
                )

        # LLM (optional)
        if use_llm:
            try:
                import ollama

                prompt = f"Give 5 short synonyms for '{field_name}' in transportation/logistics context."
                resp = ollama.chat(
                    model="mistral",
                    messages=[{"role": "user", "content": prompt}],
                )
                llm_syns = [
                    s.strip()
                    for s in resp["message"]["content"].split(",")
                    if s.strip()
                ]
                for syn in llm_syns:
                    results.append({"value": syn, "score": 0.9, "technique": "LLM"})
            except Exception as e:
                print(f"LLM synonym generation failed: {e}")

        # Deduplicate & sort
        results_dict = {r["value"]: r for r in results}
        results = list(results_dict.values())
        results.sort(key=lambda x: x["score"], reverse=True)

        top_results = results[:3]
        final_choice = top_results[0] if top_results else None

        return {
            "top_3": top_results,
            "final_choice": final_choice["value"] if final_choice else None,
            "final_score": final_choice["score"] if final_choice else None,
            "technique": final_choice["technique"] if final_choice else None,
        }

    # ---------------- ChromaDB Methods ----------------
    def get_field_rules_from_chroma(self, template: str):
        return self.chroma.get_field_rules_by_template(template)

    def upsert_field_rule(
        self, template: str, field_name: str, aliases: List[str], rules: Dict[str, Any]
    ):
        self.chroma.upsert_field_rule(template, field_name, aliases, rules)

    def search_field_in_chroma(
        self, query: str, template: Optional[str] = None, n: int = 5
    ):
        return self.chroma.search_fields(query, template, n)

    # ---------------- Orchestration ----------------
    def process_fields(
        self,
        mode: str,
        match_mode: str = "Direct Header Matching",
        custom_fields: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        if mode.lower().strip() == "custom" and custom_fields:
            selected_fields = custom_fields
        else:
            selected_fields = self.get_fields(mode)

        # Pull synonyms from Chroma (if any)
        template = self.current_template if self.current_template is not None else ""
        chroma_rules = self.get_field_rules_from_chroma(template)
        chroma_map = {r["field"]: r.get("aliases", []) for r in chroma_rules}

        return {
            "status": "success",
            "template": self.current_template,
            "field_list": {"count": len(selected_fields), "fields": selected_fields},
            "field_synonyms": {
                field: {
                    "manual": self.get_manual_synonyms(field),
                    "chroma": chroma_map.get(field, []),
                    "wordnet": self.get_wordnet_synonyms(field),
                    "spacy": self.get_spacy_similar(field),
                    "sbert_top": self.get_synonyms_with_scores(field),
                }
                for field in selected_fields
            },
        }
