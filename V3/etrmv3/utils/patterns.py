import re

FIELDS = [
    "Product", "Origin", "Destination", "Shipper",
    "BOL Number", "BOL Date", "MOT", "Ship To",
]

# ✅ Stricter compiled patterns (recommended)
PATTERNS = {
    "Product": re.compile(
        r"(?im)^\s*(?:Product|Commodity|Code)\b[:\s-]*((?!Shipped Qty|Volume|Net Wt|Gross Wt)[A-Za-z0-9 /\-\(\)]+)"
    ),
    "Origin": re.compile(r"(?im)^\s*(?:Origin|Shipping From|Ship From)\b[:\s-]*([^\n|]+)"),
    "Destination": re.compile(r"(?im)^\s*(?:Destination|Shipping To|Ship To)\b[:\s-]*([^\n|]+)"),
    "Shipper": re.compile(r"(?im)^\s*(?:Shipper|Consignor|Seller)\b[:\s-]*([^\n|]+)"),
    "BOL Number": re.compile(r"(?i)\bBOL(?: Number| No\.?)\b[:\s]*([A-Z0-9\-_/]{6,})"),
    "BOL Date": re.compile(
        r"(?im)^\s*(?:BOL\s*Date|Bill of Lading Date|Shipment Date|Ship Date|Printed)\b[:\s-]*([0-9]{2}[/-][0-9]{2}[/-][0-9]{2,4})"
    ),
    "MOT": re.compile(r"(?i)\b(?:Mode of Transport|MOT|Equipment Description)\b[:\s-]*([A-Za-z]+)"),
    "Ship To": re.compile(r"(?im)^\s*(?:Ship To|Shipping To|Consignee)\b[:\s-]*([^\n|]+)"),
}

# ✅ Simple string-based map (legacy support)
REGEX_MAP = {field: pattern.pattern for field, pattern in PATTERNS.items()}


def test_patterns(sample_text: str, strict: bool = True):
    """
    Test the patterns against sample text.
    strict=True uses compiled PATTERNS, False uses REGEX_MAP.
    """
    results = {}
    patterns_to_use = PATTERNS if strict else {
        f: re.compile(p) for f, p in REGEX_MAP.items()}

    for field, regex in patterns_to_use.items():
        match = regex.search(sample_text)
        results[field] = match.group(1).strip() if match else "N/A"
    return results


if __name__ == "__main__":
    sample = """
    Product: Crude Oil
    Origin: Houston, TX
    Destination: New York, NY
    Shipper: ExxonMobil
    BOL Number: ABC123456
    BOL Date: 2025-08-06
    Mode of Transport: Rail
    Ship To: ABC Refinery, New Jersey
    """
    from pprint import pprint
    print("🔍 Strict Match:")
    pprint(test_patterns(sample, strict=True))
    print("\n🔍 Legacy Match:")
    pprint(test_patterns(sample, strict=False))
