import re

# ----------------- Fields for BOL Extraction -----------------
FIELDS = [
    "Product", "Origin", "Destination", "Shipper",
    "ShippersBOLNo", "LoadDate", "MOT", "Ship To",
    "Seal No", "Car No", "HS Code", "Contract Number",
    "Gross Weight", "Net Weight"
]

# ----------------- Regex Patterns -----------------
PATTERNS = {
    "Product": re.compile(
        r"(?im)^\s*(?:Product|Commodity|Code)\b[:\s-]*((?!Shipped Qty|Volume|Net Wt|Gross Wt)[A-Za-z0-9 /\-\(\)]+)"
    ),
    "Origin": re.compile(r"(?im)^\s*(?:Origin|Shipping From|Ship From)\b[:\s-]*([^\n|]+)"),
    "Destination": re.compile(r"(?im)^\s*(?:Destination|Shipping To|Ship To)\b[:\s-]*([^\n|]+)"),
    "Shipper": re.compile(r"(?im)^\s*(?:Shipper|Consignor|Seller)\b[:\s-]*([^\n|]+)"),

    # ✅ Standardized BOL field names to match your validation agent
    "ShippersBOLNo": re.compile(r"(?i)\b(?:BOL|Shippers BOL)\s*(?:Number|No\.?)\b[:\s-]*([A-Z0-9\-_/]{4,})"),
    "LoadDate": re.compile(
        r"(?im)^\s*(?:BOL\s*Date|Bill of Lading Date|Shipment Date|Ship Date|Printed)\b[:\s-]*([0-9]{2}[/-][0-9]{2}[/-][0-9]{2,4})"
    ),

    "MOT": re.compile(r"(?i)\b(?:Mode of Transport|MOT|Equipment Description)\b[:\s-]*([A-Za-z]+)"),
    "Ship To": re.compile(r"(?im)^\s*(?:Ship To|Shipping To|Consignee)\b[:\s-]*([^\n|]+)"),

    # Extended Fields
    "Seal No": re.compile(r"(?i)Seal\s*No[’'s]*[:\s-]*([A-Za-z0-9\-]+)"),
    "Car No": re.compile(r"(?i)Car\s*No\.?[:\s-]*([A-Za-z0-9\- ]+)"),
    "HS Code": re.compile(r"(?i)(?:Harmonized\s*Code|HS\s*Code)\s*[-:]*\s*([0-9\.]+)"),
    "Contract Number": re.compile(r"(?i)(?:Contract\s*Number|Sales\s*Contract\s*No\.?)[:\s-]*([A-Za-z0-9\-]+)"),
    "Gross Weight": re.compile(r"(?i)(?:Gross\s*Weight|Total\s*Weight)[^0-9]*([0-9,\.]+\s*(?:KG|LBS))"),
    "Net Weight": re.compile(r"(?i)(?:Net\s*Weight)[^0-9]*([0-9,\.]+\s*(?:KG|LBS))"),
}

# ✅ Compatibility Map
REGEX_MAP = {field: pattern.pattern for field, pattern in PATTERNS.items()}

# ----------------- Quick Tester -----------------
def test_patterns(sample_text: str, strict: bool = True):
    results = {}
    patterns_to_use = PATTERNS if strict else {
        f: re.compile(p) for f, p in REGEX_MAP.items()}
    for field, regex in patterns_to_use.items():
        match = regex.search(sample_text)
        results[field] = match.group(1).strip() if match else "N/A"
    return results


if __name__ == "__main__":
    sample = """
    Shippers BOL No. 044996SH
    ORDER NO - SH20250620003
    Harmonized Code - 2901.10.1000
    Sales Contract Number - IMP00063PS
    Importers Business Number - 75-28-5
    Car No: SHQX 051719
    Ship Date: 06/15/2025
    Destination: NANTICOKE, ON
    Origin: SARNIA, ON
    Seal No's: C812336
    Gross Weight: 65,587.647 KG
    Net Weight: 144,596 LBS
    """
    from pprint import pprint
    print("🔍 Strict Match:")
    pprint(test_patterns(sample, strict=True))
