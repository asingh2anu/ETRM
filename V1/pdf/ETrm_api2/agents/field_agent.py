import os
import json
import nltk
import spacy
from nltk.corpus import wordnet as wn
from sentence_transformers import SentenceTransformer, util

# Download required NLTK data
nltk.download('wordnet', quiet=True)
nltk.download('omw-1.4', quiet=True)


class FieldAgent:
    def __init__(self):
        # Load transport synonyms from JSON
        synonyms_path = os.path.join(
            os.path.dirname(
                __file__), "..", "config", "transportation_fields.json"
        )
        if os.path.exists(synonyms_path):
            with open(synonyms_path, "r", encoding="utf-8") as f:
                self.synonym_map = json.load(f)
        else:
            self.synonym_map = {}

        # Field catalog
        self.FIELD_CATALOG = {
            "BOL": {
                "Top 10": [
                    "ShippersBOLNo", "LoadDate", "Origin", "Destination",
                    "ProductDetails", "UNNumber", "HazardClass",
                    "ConsigneeNameAddress", "ShipperNameAddress", "PurchaseOrderNumber"
                ],
                "Top 30": [
                    "CarrierName", "CarrierSCAC", "SealNumber", "ContainerNumber",
                    "NetGallons", "GrossGallons", "BillTo", "Notes",
                    "DriverName", "DriverLicense", "VehicleNumber", "BatchNumber",
                    "Terminal", "ModeOfTransport", "InvoiceNumber", "ShippingDate",
                    "ArrivalDate", "BillOfLadingDate", "UNHazmatCode", "FreightTerm",
                    "Temperature", "Gravity", "DocumentRefNumber", "State",
                    "DestinationState", "OriginState", "TaxInfo", "Country", "CommodityCode", "HazmatInformation"
                ]
            },
            "Terminal": {
                "Top 10": [
                    "TerminalID", "LoadDate", "ProductName", "NetGallons",
                    "GrossGallons", "Temperature", "Gravity", "CarrierName",
                    "DriverName", "BOLNumber"
                ],
                "Top 30": [
                    "SealNumber", "ContainerNumber", "VehicleNumber", "ShipperNameAddress",
                    "ConsigneeNameAddress", "InvoiceNumber", "State", "ModeOfTransport",
                    "HazmatInformation", "UNNumber", "HazardClass", "ShippingDate",
                    "ArrivalDate", "Country", "TaxInfo", "Notes",
                    "BillTo", "BatchNumber", "DocumentRefNumber", "PurchaseOrderNumber",
                    "TerminalName", "City", "ZipCode", "CommodityCode",
                    "FreightTerm", "Origin", "Destination", "UNHazmatCode",
                    "DriverLicense", "CarrierSCAC"
                ]
            }
        }

        # Hardcoded fallback synonyms
        self.fallback_synonyms = {
            "Origin": ["ShipFrom", "Source"],
            "Destination": ["ShipTo", "Receiver"],
            "ProductDetails": ["ProductName", "Commodity"],
            "ShippersBOLNo": ["BOLNumber", "BOL"],
            "ConsigneeNameAddress": ["Consignee", "ReceiverInfo"],
            "ShipperNameAddress": ["Shipper", "SenderInfo"]
        }

        # Load SBERT model
        self.model = SentenceTransformer("all-mpnet-base-v2")

        # Load spaCy model with preference for word-vector models
        self.spacy_nlp = self._load_spacy_model()

        self.field_embeddings = {}
        self.current_template = None
        self._precompute_embeddings()

    def _load_spacy_model(self):
        """Try loading a larger spaCy model with word vectors, fallback to small."""
        try:
            nlp = spacy.load("en_core_web_md")
            print("[INFO] Loaded spaCy model: en_core_web_md")
            return nlp
        except OSError:
            try:
                nlp = spacy.load("en_core_web_lg")
                print("[INFO] Loaded spaCy model: en_core_web_lg")
                return nlp
            except OSError:
                nlp = spacy.load("en_core_web_sm")
                print(
                    "[WARNING] Loaded spaCy model: en_core_web_sm (no word vectors)")
                return nlp

    def _precompute_embeddings(self):
        """Precompute SBERT embeddings for all known fields."""
        for template, sets in self.FIELD_CATALOG.items():
            for field_group in sets.values():
                for field in field_group:
                    if field not in self.field_embeddings:
                        self.field_embeddings[field] = self.model.encode(
                            field, convert_to_tensor=True
                        )

    def set_template(self, template: str):
        self.current_template = template

    def get_fields(self, mode: str) -> list[str]:
        if not self.current_template:
            return []
        return self.FIELD_CATALOG.get(self.current_template, {}).get(mode, [])

    def get_all_fields(self) -> list[str]:
        if not self.current_template:
            return []
        cat = self.FIELD_CATALOG.get(self.current_template, {})
        return list(set(cat.get("Top 10", []) + cat.get("Top 30", [])))

    def get_manual_synonyms(self, field_name: str):
        if field_name in self.synonym_map:
            return self.synonym_map[field_name]
        return self.fallback_synonyms.get(field_name, [])

    def get_wordnet_synonyms(self, field_name: str):
        wn_syns = set()
        synsets = wn.synsets(field_name.replace(" ", "_"))
        for syn in synsets:
            if syn and hasattr(syn, "lemmas"):
                for lemma in syn.lemmas():
                    wn_syns.add(lemma.name().replace("_", " "))
        return list(wn_syns)

    def get_spacy_similar(self, field_name: str, top_n: int = 3):
        if not self.spacy_nlp.vocab.vectors:
            print("[WARNING] spaCy model has no word vectors — skipping similarity")
            return []

        base_doc = self.spacy_nlp(field_name)
        sims = []
        for candidate in self.get_all_fields():
            if candidate.lower() == field_name.lower():
                continue
            candidate_doc = self.spacy_nlp(candidate)
            if base_doc.vector_norm and candidate_doc.vector_norm:
                score = base_doc.similarity(candidate_doc)
                sims.append((candidate, score))
            else:
                print(f"[WARNING] Empty vector for '{field_name}' or '{candidate}' – skipping similarity")

        sims.sort(key=lambda x: x[1], reverse=True)
        return [term for term, _ in sims[:top_n]]

    def get_synonyms_with_scores(self, field_name: str, use_llm: bool = False):
        results = []
        # JSON/manual
        if self.synonym_map.get(field_name):
            for syn in self.synonym_map[field_name]:
                results.append(
                    {"value": syn, "score": 1.0, "technique": "JSON"})

        # WordNet
        for syn in self.get_wordnet_synonyms(field_name):
            results.append(
                {"value": syn, "score": 0.95, "technique": "WordNet"})

        # spaCy
        for syn in self.get_spacy_similar(field_name):
            results.append({"value": syn, "score": 0.93, "technique": "spaCy"})

        # SBERT
        query_emb = self.model.encode(field_name, convert_to_tensor=True)
        for candidate, emb in self.field_embeddings.items():
            if candidate.lower() != field_name.lower():
                score = util.cos_sim(query_emb, emb)[0][0].item()
                results.append({"value": candidate, "score": round(
                    score, 4), "technique": "SBERT"})

        # LLM (optional)
        if use_llm:
            try:
                import ollama
                prompt = f"Give 5 short synonyms for '{field_name}' in transportation/logistics context."
                resp = ollama.chat(model="mistral", messages=[
                                   {"role": "user", "content": prompt}])
                llm_syns = [s.strip() for s in resp["message"]
                            ["content"].split(",") if s.strip()]
                for syn in llm_syns:
                    results.append(
                        {"value": syn, "score": 0.9, "technique": "LLM"})
            except Exception as e:
                print(f"LLM synonym generation failed: {e}")

        # Deduplicate & sort
        results = list({r["value"]: r for r in results}.values())
        results.sort(key=lambda x: x["score"], reverse=True)

        top_results = results[:3]
        final_choice = top_results[0] if top_results else None

        return {
            "top_3": top_results,
            "final_choice": final_choice["value"] if final_choice else None,
            "final_score": final_choice["score"] if final_choice else None,
            "technique": final_choice["technique"] if final_choice else None
        }

    def process_fields(self, mode: str, match_mode: str = "Direct Header Matching", custom_fields: list = []):
        if mode.lower().strip() == "custom" and custom_fields:
            selected_fields = custom_fields
        else:
            selected_fields = self.get_fields(mode)

        return {
            "status": "success",
            "template": self.current_template,
            "field_list": {"count": len(selected_fields), "fields": selected_fields},
            "field_synonyms": {field: self.get_synonyms_with_scores(field) for field in selected_fields}
        }
