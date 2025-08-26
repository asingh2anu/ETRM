# utils/patterns.py
import re

FIELDS = [
    "Product", "Origin", "Destination", "Shipper",
    "BOL Number", "BOL Date", "MOT", "Ship To",
]

# Stricter patterns
PATTERNS = {
    # Require something meaningful (letters/digits) after Product
    # and ignore common header words using a negative lookahead
    "Product": re.compile(
        r"(?im)^\s*(?:Product|Commodity|Code)\b[:\s-]*((?!Shipped Qty|Volume|Net Wt|Gross Wt)[A-Za-z0-9 /\-\(\)]+)"
    ),
    "Origin": re.compile(r"(?im)^\s*(?:Origin|Shipping From|Ship From)\b[:\s-]*([^\n|]+)"),
    "Destination": re.compile(r"(?im)^\s*(?:Destination|Shipping To|Ship To)\b[:\s-]*([^\n|]+)"),
    "Shipper": re.compile(r"(?im)^\s*(?:Shipper|Consignor|Seller)\b[:\s-]*([^\n|]+)"),
    "BOL Number": re.compile(r"(?i)\bBOL(?: Number| No\.?)\b[:\s]*([A-Z0-9\-_/]{6,})"),
    "BOL Date": re.compile(r"(?im)^\s*(?:BOL\s*Date|Bill of Lading Date|Shipment Date|Ship Date|Printed)\b[:\s-]*([0-9]{2}[/-][0-9]{2}[/-][0-9]{2,4})"),
    "MOT": re.compile(r"(?i)\b(?:Mode of Transport|MOT|Equipment Description)\b[:\s-]*([A-Za-z]+)"),
    "Ship To": re.compile(r"(?im)^\s*(?:Ship To|Shipping To|Consignee)\b[:\s-]*([^\n|]+)"),
}
