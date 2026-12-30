"""Configuration and business rules for SwiftShip Logistics reconciliation."""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = BASE_DIR / "swiftship.db"

# Reference snapshot time so stalled-shipment detection is deterministic.
SNAPSHOT_TIME_ISO = "2026-12-30T10:00:00Z"

# Fixed reconciliation thresholds
STALLED_HOURS_THRESHOLD = 48.0
BILLING_TOLERANCE_USD = 25.0
BILLING_TOLERANCE_PCT = 0.03  # 3% above contracted rate

# SLA penalty rules (calculated strictly in code)
SLA_PENALTY_ENTERPRISE_RATE = 0.15  # 15% of order value
SLA_PENALTY_ENTERPRISE_MIN = 250.0
SLA_PENALTY_STANDARD_RATE = 0.08    # 8% of order value
SLA_PENALTY_STANDARD_MIN = 75.0

# Estimated operational cost per stalled/orphan exception awaiting manual ops triage
STALLED_RISK_ENTERPRISE_USD = 450.0
STALLED_RISK_STANDARD_USD = 180.0
CONFLICT_RISK_BASE_USD = 150.0

# Static FX rates to USD for deterministic invoice normalization
FX_TO_USD = {
    "USD": 1.00,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.74,
    "INR": 0.012,
}

CURRENCY_SYMBOLS = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "₹": "INR",
}

VALID_CARRIERS = ["FedEx Freight", "DHL Express", "BlueDart B2B", "XPO Logistics"]
VALID_TIERS = ["Enterprise", "Standard"]
VALID_ORDER_STATUSES = ["Active", "Delivered", "Cancelled"]
VALID_TRACKING_STATUSES = [
    "PickedUp",
    "InTransit",
    "Delayed",
    "OutForDelivery",
    "Delivered",
]

# Column alias mapping so renamed ERP/invoice columns are normalized safely
ERP_COLUMN_ALIASES = {
    "order_id": "order_id",
    "order_ref": "order_id",
    "shipment_id": "order_id",
    "id": "order_id",
    "customer_name": "customer_name",
    "client": "customer_name",
    "customer_tier": "customer_tier",
    "tier": "customer_tier",
    "carrier": "carrier",
    "carrier_name": "carrier",
    "carrier_code": "carrier",
    "promised_date": "promised_date",
    "promised_delivery": "promised_date",
    "sla_due_date": "promised_date",
    "order_value": "order_value",
    "value_usd": "order_value",
    "contracted_rate": "contracted_rate",
    "contract_amount": "contracted_rate",
    "status": "order_status",
    "order_status": "order_status",
    "currency": "currency",
}

INVOICE_COLUMN_ALIASES = {
    "invoice_id": "invoice_id",
    "inv_id": "invoice_id",
    "bill_id": "invoice_id",
    "order_id": "order_id",
    "order_ref": "order_id",
    "carrier": "carrier",
    "carrier_name": "carrier",
    "invoice_date": "invoice_date",
    "billed_date": "invoice_date",
    "billed_amount": "billed_amount",
    "amount": "billed_amount",
    "charge_amount": "billed_amount",
    "currency": "currency",
    "refund_claim": "refund_claim",
}
