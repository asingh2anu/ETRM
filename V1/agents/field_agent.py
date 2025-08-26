import os
import json
import nltk
import spacy
from nltk.corpus import wordnet as wn
from sentence_transformers import SentenceTransformer, util

# Download required NLTK data (only first time)
nltk.download('wordnet', quiet=True)
nltk.download('omw-1.4', quiet=True)

class FieldAgent:
    def __init__(self):
        # Load transport synonyms from JSON
        synonyms_path = os.path.join(
            os.path.dirname(__file__), "..", "config", "transportation_fields.json"
        )
        if os.path.exists(synonyms_path):
            with open(synonyms_path, "r", encoding="utf-8") as f:
                self.synonym_map = json.load(f)
        else:
            self.synonym_map = {}

        # Your field catalog (unchanged)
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

        # Load NLP models
        self.model = SentenceTransformer("all-MiniLM-L6-v2")
        self.spacy_nlp = spacy.load("en_core_web_sm")

        self.field_embeddings = {}
        self.current_template = None
        self._precompute_embeddings()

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
        """Set the current detected template."""
        self.current_template = template

    def get_fields(self, mode: str) -> list[str]:
        """Get fields from catalog based on current template and mode."""
        if not self.current_template:
            return []
        return self.FIELD_CATALOG.get(self.current_template, {}).get(mode, [])

    def get_all_fields(self) -> list[str]:
        """Get all fields for the current template."""
        if not self.current_template:
            return []
        cat = self.FIELD_CATALOG.get(self.current_template, {})
        return list(set(cat.get("Top 10", []) + cat.get("Top 30", [])))

    def get_manual_synonyms(self, field_name: str):
        """Return synonyms from JSON or fallback dictionary."""
        if field_name in self.synonym_map:
            return self.synonym_map[field_name]
        return self.fallback_synonyms.get(field_name, [])

    def get_wordnet_synonyms(self, field_name: str):
        """Generate synonyms from WordNet."""
        wn_syns = set()
        synsets = wn.synsets(field_name.replace(" ", "_"))
        for syn in synsets:
            if syn and hasattr(syn, "lemmas"):
                for lemma in syn.lemmas():
                    wn_syns.add(lemma.name().replace("_", " "))
        return list(wn_syns)


    def get_spacy_similar(self, field_name: str, top_n: int = 3):
        """Find similar terms using spaCy similarity."""
        base_doc = self.spacy_nlp(field_name)
        sims = []
        for candidate in self.get_all_fields():
            if candidate.lower() == field_name.lower():
                continue
            score = base_doc.similarity(self.spacy_nlp(candidate))
            sims.append((candidate, score))
        sims.sort(key=lambda x: x[1], reverse=True)
        return [term for term, _ in sims[:top_n]]

    def get_synonyms_with_scores(self, field_name: str):
        """Combine Manual + WordNet + spaCy + SBERT synonyms with scores."""
        if not field_name or not isinstance(field_name, str):
            return {"top_3": [], "final_choice": None, "final_score": None, "technique": None}

        results = []

        # Manual
        for syn in self.get_manual_synonyms(field_name):
            results.append({"value": syn, "score": 1.0, "technique": "Manual"})

        # WordNet
        for syn in self.get_wordnet_synonyms(field_name):
            if syn.lower() != field_name.lower():
                results.append({"value": syn, "score": 0.9, "technique": "WordNet"})

        # spaCy
        for syn in self.get_spacy_similar(field_name):
            results.append({"value": syn, "score": 0.85, "technique": "spaCy"})

        # SBERT
        query_emb = self.model.encode(field_name, convert_to_tensor=True)
        for candidate, emb in self.field_embeddings.items():
            if candidate.lower() == field_name.lower():
                continue
            score = util.cos_sim(query_emb, emb)[0][0].item()
            results.append({"value": candidate, "score": round(score, 4), "technique": "SBERT"})

        # Sort and pick top results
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
        """Process fields and return synonyms info."""
        if mode.lower().strip() == "custom" and custom_fields:
            selected_fields = custom_fields
        else:
            selected_fields = self.get_fields(mode)

        field_list_json = {"count": len(selected_fields), "fields": selected_fields}
        field_synonyms_json = {field: self.get_synonyms_with_scores(field) for field in selected_fields}

        return {
            "status": "success",
            "template": self.current_template,
            "field_list": field_list_json,
            "field_synonyms": field_synonyms_json
        }
