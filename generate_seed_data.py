"""Deterministic messy seed dataset generator for SwiftShip Logistics.

Generates:
- data/erp_orders.csv (60+ unique orders + duplicates + mixed date formats + bad rows)
- data/carrier_tracking.json (200+ events + duplicate event_ids + out-of-order + orphans + stalls + conflicts)
- data/billing_invoices.csv (60+ invoices + mixed currencies + overcharges + duplicates + cancelled bills + orphans)
"""
import csv
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import DATA_DIR, VALID_CARRIERS

CUSTOMERS_ENTERPRISE = [
    "Apex Industrial Corp",
    "Meridian MedTech",
    "Vanguard Auto Parts",
    "Northstar Retail Group",
    "Helios Electronics",
]

CUSTOMERS_STANDARD = [
    "Cedar Office Supplies",
    "Harborview Hardware",
    "Kestrel Packaging",
    "Oakridge Textiles",
    "Brightline Tools",
    "Redwood Beverage Co",
]

CITIES = [
    "Chicago, IL",
    "Dallas, TX",
    "Atlanta, GA",
    "Newark, NJ",
    "Seattle, WA",
    "Denver, CO",
    "Phoenix, AZ",
    "Columbus, OH",
]


def _format_mixed_date(dt: datetime, idx: int) -> str:
    fmt_choice = idx % 4
    if fmt_choice == 0:
        return dt.strftime("%Y-%m-%d")
    if fmt_choice == 1:
        return dt.strftime("%m/%d/%Y")
    if fmt_choice == 2:
        return dt.strftime("%d-%b-%Y")
    return dt.strftime("%Y/%m/%d")


def generate_seed_data(seed: int = 42, output_dir: Path = DATA_DIR) -> dict:
    rng = random.Random(seed)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Base timeline: December 2026 leading up to snapshot 2026-12-30T10:00:00Z
    base_date = datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc)

    erp_rows = []
    tracking_events = []
    invoice_rows = []

    order_meta = []
    total_orders = 60

    for i in range(1, total_orders + 1):
        order_id = f"ORD-2026-{i:04d}"
        is_enterprise = i <= 24
        tier = "Enterprise" if is_enterprise else "Standard"
        customer = rng.choice(CUSTOMERS_ENTERPRISE if is_enterprise else CUSTOMERS_STANDARD)
        carrier = VALID_CARRIERS[i % len(VALID_CARRIERS)]

        # Weight more orders toward DHL Express & XPO Logistics for realistic carrier skew
        if i in {3, 7, 11, 15, 19, 23, 27, 31}:
            carrier = "DHL Express"
        elif i in {4, 8, 12, 16, 20}:
            carrier = "XPO Logistics"

        pickup_dt = base_date + timedelta(days=rng.randint(0, 14), hours=rng.randint(0, 8))
        promised_dt = pickup_dt + timedelta(days=rng.randint(3, 5))
        order_value = round(rng.uniform(2400, 9800), 2) if is_enterprise else round(rng.uniform(600, 2600), 2)
        contracted_rate = round(order_value * rng.uniform(0.08, 0.14), 2)
        order_status = "Active"

        # Assign intentional scenarios
        scenario = "on_time"
        if i in {1, 2, 3, 4, 5, 7, 8, 11, 15, 19, 25, 29, 33}:
            scenario = "sla_breach_delivered"
        elif i in {6, 12, 22}:
            scenario = "sla_breach_open"
        elif i in {9, 13, 17, 26, 30}:
            scenario = "stalled"
        elif i in {10, 14, 18}:
            scenario = "cancelled_but_billed"
            order_status = "Cancelled"
        elif i in {20, 21}:
            scenario = "status_conflict"

        erp_rows.append(
            {
                "order_id": order_id,
                "customer_name": customer,
                "customer_tier": tier,
                "carrier": carrier,
                "promised_date": _format_mixed_date(promised_dt, i),
                "order_value": f"{order_value:.2f}",
                "contracted_rate": f"{contracted_rate:.2f}",
                "order_status": order_status,
                "currency": "USD",
            }
        )
        order_meta.append(
            {
                "order_id": order_id,
                "tier": tier,
                "carrier": carrier,
                "pickup_dt": pickup_dt,
                "promised_dt": promised_dt,
                "order_value": order_value,
                "contracted_rate": contracted_rate,
                "order_status": order_status,
                "scenario": scenario,
            }
        )

    # Inject duplicate ERP rows (idempotency test)
    erp_rows.append(dict(erp_rows[0]))
    erp_rows.append(dict(erp_rows[4]))
    erp_rows.append(dict(erp_rows[11]))

    # Inject corrupt ERP rows (quarantine test)
    erp_rows.append(
        {
            "order_id": "ORD-2026-BAD1",
            "customer_name": "Broken Logistics Co",
            "customer_tier": "Enterprise",
            "carrier": "",  # Missing carrier code
            "promised_date": "2026-12-22",
            "order_value": "4200.00",
            "contracted_rate": "410.00",
            "order_status": "Active",
            "currency": "USD",
        }
    )
    erp_rows.append(
        {
            "order_id": "ORD-2026-BAD2",
            "customer_name": "Date Fault LLC",
            "customer_tier": "Standard",
            "carrier": "FedEx Freight",
            "promised_date": "NOT_A_DATE",  # Unparseable date
            "order_value": "1150.00",
            "contracted_rate": "125.00",
            "order_status": "Active",
            "currency": "USD",
        }
    )
    erp_rows.append(
        {
            "order_id": "",  # Missing order_id
            "customer_name": "Ghost Order Inc",
            "customer_tier": "Standard",
            "carrier": "BlueDart B2B",
            "promised_date": "2026-12-20",
            "order_value": "980.00",
            "contracted_rate": "110.00",
            "order_status": "Active",
            "currency": "USD",
        }
    )

    # Build tracking events
    ev_seq = 1

    def make_event(oid, carrier, status, dt, city, idx_fmt=0):
        nonlocal ev_seq
        eid = f"EVT-{ev_seq:05d}"
        ev_seq += 1
        if idx_fmt % 3 == 0:
            ts_str = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        elif idx_fmt % 3 == 1:
            ts_str = dt.strftime("%m/%d/%Y %H:%M:%S")
        else:
            ts_str = dt.strftime("%Y-%m-%d %H:%M")
        return {
            "event_id": eid,
            "order_id": oid,
            "carrier": carrier,
            "status": status,
            "event_time": ts_str,
            "location": city,
        }

    for idx, m in enumerate(order_meta):
        oid = m["order_id"]
        c = m["carrier"]
        pdt = m["pickup_dt"]
        prom = m["promised_dt"]
        scen = m["scenario"]
        c1, c2, c3 = rng.sample(CITIES, 3)

        if scen == "on_time":
            deliv_dt = prom - timedelta(hours=rng.randint(4, 20))
            tracking_events.append(make_event(oid, c, "PickedUp", pdt, c1, idx))
            tracking_events.append(make_event(oid, c, "InTransit", pdt + timedelta(hours=18), c2, idx + 1))
            tracking_events.append(make_event(oid, c, "OutForDelivery", deliv_dt - timedelta(hours=5), c3, idx + 2))
            tracking_events.append(make_event(oid, c, "Delivered", deliv_dt, c3, idx))

        elif scen == "sla_breach_delivered":
            late_hours = rng.randint(28, 76)
            deliv_dt = prom + timedelta(hours=late_hours)
            # Keep within snapshot time 2026-12-30T10:00Z
            cap_dt = datetime(2026, 12, 29, 20, 0, tzinfo=timezone.utc)
            if deliv_dt > cap_dt:
                deliv_dt = cap_dt
                prom_fix = deliv_dt - timedelta(hours=36)
                erp_rows[idx]["promised_date"] = _format_mixed_date(prom_fix, idx + 1)
            tracking_events.append(make_event(oid, c, "PickedUp", pdt, c1, idx))
            tracking_events.append(make_event(oid, c, "InTransit", pdt + timedelta(hours=20), c2, idx + 1))
            tracking_events.append(make_event(oid, c, "Delayed", prom - timedelta(hours=2), c2, idx + 2))
            tracking_events.append(make_event(oid, c, "Delivered", deliv_dt, c3, idx))

        elif scen == "sla_breach_open":
            # Past promised date and still not delivered
            old_prom = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)
            erp_rows[idx]["promised_date"] = _format_mixed_date(old_prom, idx + 1)
            tracking_events.append(make_event(oid, c, "PickedUp", old_prom - timedelta(days=4), c1, idx))
            tracking_events.append(make_event(oid, c, "InTransit", old_prom - timedelta(days=2), c2, idx + 1))
            tracking_events.append(make_event(oid, c, "Delayed", datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc), c2, idx + 2))

        elif scen == "stalled":
            # Last tracking update >48h before snapshot 2026-12-30T10:00Z
            last_dt = datetime(2026, 12, 26, rng.randint(6, 18), 0, tzinfo=timezone.utc)
            future_prom = datetime(2027, 1, 2, 18, 0, tzinfo=timezone.utc)
            erp_rows[idx]["promised_date"] = _format_mixed_date(future_prom, idx + 1)
            tracking_events.append(make_event(oid, c, "PickedUp", last_dt - timedelta(hours=20), c1, idx))
            tracking_events.append(make_event(oid, c, "InTransit", last_dt, c2, idx))

        elif scen == "cancelled_but_billed":
            tracking_events.append(make_event(oid, c, "PickedUp", pdt, c1, idx))
            # Order was cancelled in ERP, yet carrier still reports OutForDelivery on one of them
            if idx == 9:
                tracking_events.append(make_event(oid, c, "OutForDelivery", pdt + timedelta(hours=24), c3, idx + 1))

        elif scen == "status_conflict":
            deliv_dt = prom - timedelta(hours=6)
            tracking_events.append(make_event(oid, c, "PickedUp", pdt, c1, idx))
            tracking_events.append(make_event(oid, c, "InTransit", pdt + timedelta(hours=16), c2, idx + 1))
            tracking_events.append(make_event(oid, c, "Delivered", deliv_dt, c3, idx))
            # Contradictory event AFTER Delivered
            tracking_events.append(make_event(oid, c, "Delayed", deliv_dt + timedelta(hours=14), c2, idx + 2))

    # Add duplicate webhook events (same event_id)
    for dup_i in [0, 5, 12, 21, 35, 48]:
        tracking_events.append(dict(tracking_events[dup_i]))

    # Add orphan tracking events (unknown order_id)
    tracking_events.append(
        make_event("ORD-9999-GHOST", "DHL Express", "InTransit", datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc), "Memphis, TN", 0)
    )
    tracking_events.append(
        make_event("ORD-9998-ORPHAN", "XPO Logistics", "Delivered", datetime(2026, 12, 29, 8, 30, tzinfo=timezone.utc), "Miami, FL", 1)
    )

    # Add corrupt tracking events (quarantine test)
    tracking_events.append(
        {
            "event_id": "EVT-BAD01",
            "order_id": "ORD-2026-0001",
            "carrier": "FedEx Freight",
            "status": "InTransit",
            "event_time": "INVALID_TIMESTAMP",
            "location": "Chicago, IL",
        }
    )
    tracking_events.append(
        {
            "event_id": "",
            "order_id": "ORD-2026-0002",
            "carrier": "DHL Express",
            "status": "Delivered",
            "event_time": "2026-12-20T10:00:00Z",
            "location": "Dallas, TX",
        }
    )
    tracking_events.append(
        {
            "event_id": "EVT-BAD02",
            "order_id": "ORD-2026-0003",
            "carrier": "DHL Express",
            "status": "TelePorted",  # Unknown status
            "event_time": "2026-12-21T10:00:00Z",
            "location": "Atlanta, GA",
        }
    )

    # Shuffle tracking events to simulate out-of-order webhook delivery
    rng.shuffle(tracking_events)

    # Build billing invoices
    inv_seq = 1
    overcharge_indices = {2, 3, 7, 11, 16, 19, 23, 28, 34, 41}
    dup_invoice_indices = {5, 15, 24}

    for idx, m in enumerate(order_meta):
        oid = m["order_id"]
        c = m["carrier"]
        contracted = m["contracted_rate"]
        inv_date = m["promised_dt"] + timedelta(days=1)
        iid = f"INV-2026-{inv_seq:04d}"
        inv_seq += 1

        # Decide currency format mix
        if idx % 7 == 0:
            currency = "EUR"
            billed_usd = contracted + rng.uniform(-3.0, 5.0)
            billed_raw = f"€{billed_usd / 1.08:.2f}"
        elif idx % 9 == 0:
            currency = "GBP"
            billed_usd = contracted + rng.uniform(-2.0, 4.0)
            billed_raw = f"£{billed_usd / 1.27:.2f}"
        elif idx % 11 == 0:
            currency = "CAD"
            billed_usd = contracted + rng.uniform(-2.0, 4.0)
            billed_raw = f"CAD {billed_usd / 0.74:.2f}"
        else:
            currency = "USD"
            billed_usd = contracted + rng.uniform(-2.0, 6.0)
            billed_raw = f"${billed_usd:.2f}"

        refund_claim = 0.0

        # Intentional overcharges beyond tolerance
        if idx in overcharge_indices:
            over_amt = rng.uniform(180.0, 680.0)
            billed_usd = round(contracted + over_amt, 2)
            currency = "USD"
            billed_raw = f"${billed_usd:.2f}"
            refund_claim = round(over_amt, 2)

        # Cancelled order billed anyway
        if m["scenario"] == "cancelled_but_billed":
            billed_usd = round(contracted + rng.uniform(40.0, 140.0), 2)
            currency = "USD"
            billed_raw = f"${billed_usd:.2f}"

        invoice_rows.append(
            {
                "invoice_id": iid,
                "order_id": oid,
                "carrier": c,
                "invoice_date": _format_mixed_date(inv_date, idx + 2),
                "billed_amount": billed_raw,
                "currency": currency,
                "refund_claim": f"{refund_claim:.2f}",
            }
        )

        # Duplicate billing for same order (different invoice_id!)
        if idx in dup_invoice_indices:
            dup_iid = f"INV-2026-{inv_seq:04d}"
            inv_seq += 1
            invoice_rows.append(
                {
                    "invoice_id": dup_iid,
                    "order_id": oid,
                    "carrier": c,
                    "invoice_date": _format_mixed_date(inv_date + timedelta(days=2), idx),
                    "billed_amount": f"${contracted:.2f}",
                    "currency": "USD",
                    "refund_claim": f"{contracted:.2f}",
                }
            )

    # Exact duplicate invoice row (same invoice_id -> idempotency test)
    invoice_rows.append(dict(invoice_rows[1]))
    invoice_rows.append(dict(invoice_rows[8]))

    # Orphan invoices (no matching ERP order)
    invoice_rows.append(
        {
            "invoice_id": "INV-2026-9001",
            "order_id": "ORD-9997-UNKNOWN",
            "carrier": "DHL Express",
            "invoice_date": "2026-12-27",
            "billed_amount": "$640.00",
            "currency": "USD",
            "refund_claim": "0.00",
        }
    )
    invoice_rows.append(
        {
            "invoice_id": "INV-2026-9002",
            "order_id": "ORD-9996-UNKNOWN",
            "carrier": "XPO Logistics",
            "invoice_date": "12/28/2026",
            "billed_amount": "€480.00",
            "currency": "EUR",
            "refund_claim": "0.00",
        }
    )

    # Corrupt invoice rows (quarantine test)
    invoice_rows.append(
        {
            "invoice_id": "INV-2026-BAD1",
            "order_id": "ORD-2026-0010",
            "carrier": "FedEx Freight",
            "invoice_date": "2026-12-22",
            "billed_amount": "$TBD_ERROR",
            "currency": "USD",
            "refund_claim": "0.00",
        }
    )
    invoice_rows.append(
        {
            "invoice_id": "INV-2026-BAD2",
            "order_id": "ORD-2026-0012",
            "carrier": "DHL Express",
            "invoice_date": "2026-12-25",
            "billed_amount": "-150.00",  # Negative invoice amount
            "currency": "USD",
            "refund_claim": "0.00",
        }
    )

    # Write files
    erp_path = output_dir / "erp_orders.csv"
    with open(erp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "order_id",
                "customer_name",
                "customer_tier",
                "carrier",
                "promised_date",
                "order_value",
                "contracted_rate",
                "order_status",
                "currency",
            ],
        )
        writer.writeheader()
        writer.writerows(erp_rows)

    tracking_path = output_dir / "carrier_tracking.json"
    with open(tracking_path, "w", encoding="utf-8") as f:
        json.dump(tracking_events, f, indent=2)

    invoice_path = output_dir / "billing_invoices.csv"
    with open(invoice_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "invoice_id",
                "order_id",
                "carrier",
                "invoice_date",
                "billed_amount",
                "currency",
                "refund_claim",
            ],
        )
        writer.writeheader()
        writer.writerows(invoice_rows)

    return {
        "erp_rows_written": len(erp_rows),
        "tracking_events_written": len(tracking_events),
        "invoice_rows_written": len(invoice_rows),
        "erp_path": str(erp_path),
        "tracking_path": str(tracking_path),
        "invoice_path": str(invoice_path),
    }


if __name__ == "__main__":
    summary = generate_seed_data()
    print(json.dumps(summary, indent=2))
