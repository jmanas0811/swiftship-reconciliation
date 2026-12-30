# """Grounded diagnosis generator, ready-to-send emails, and automated DB verification check."""
# import json
# import re
# from pathlib import Path
# from typing import Any, Dict, List, Optional, Tuple

# from db import get_connection


# def generate_top_3_diagnoses(db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
#     """Produce plain-English root-cause diagnoses for the top 3 dollar-impact exceptions."""
#     conn = get_connection(db_path)
#     rows = conn.execute(
#         """
#         SELECT e.*, o.customer_name, o.promised_date, o.order_value_usd,
#                o.contracted_rate_usd, o.order_status
#         FROM exceptions e
#         LEFT JOIN orders o ON e.order_id = o.order_id
#         ORDER BY e.dollar_impact_usd DESC
#         LIMIT 3
#         """
#     ).fetchall()

#     diagnoses = []
#     for r in rows:
#         details = json.loads(r["details_json"])
#         oid = r["order_id"]
#         inv_id = r["invoice_id"] or "N/A"
#         carrier = r["carrier"]
#         impact = float(r["dollar_impact_usd"])
#         contracted = r["contracted_rate_usd"]
#         inv_row = (
#             conn.execute("SELECT * FROM invoices WHERE invoice_id = ?", (r["invoice_id"],)).fetchone()
#             if r["invoice_id"]
#             else None
#         )
#         invoiced_amt = float(inv_row["billed_amount_usd"]) if inv_row else None

#         ev_rows = conn.execute(
#             "SELECT * FROM tracking_events WHERE order_id = ? ORDER BY event_time ASC",
#             (oid,),
#         ).fetchall()
#         first_ts = ev_rows[0]["event_time"] if ev_rows else "No tracking scan"
#         last_ts = ev_rows[-1]["event_time"] if ev_rows else "No tracking scan"

#         inv_text = (
#             f"invoiced ${invoiced_amt:,.2f} vs. contracted ${contracted:,.2f}"
#             if (invoiced_amt is not None and contracted is not None)
#             else f"invoiced amount ${invoiced_amt:,.2f}"
#             if invoiced_amt is not None
#             else "no linked invoice yet"
#         )

#         if r["exception_type"] == "SLA breach":
#             promised = r["promised_date"]
#             deliv = details.get("delivered_time", "still undelivered")
#             root_cause = (
#                 f"Order {oid} ({r['customer_tier']} customer {r['customer_name']}) handled by {carrier} "
#                 f"missed its promised delivery window of {promised} "
#                 f"(first scan: {first_ts}, actual/last scan: {deliv}). "
#                 f"Billing check: {inv_text}. Exposure calculated in code: ${impact:,.2f}."
#             )
#         elif r["exception_type"] == "Billing overcharge":
#             rule = details.get("rule", "billing_overcharge")
#             root_cause = (
#                 f"Invoice {inv_id} on order {oid} from {carrier} triggered '{rule}' "
#                 f"({inv_text}; tracking span: {first_ts} to {last_ts}). "
#                 f"Overcharge recoverable: ${impact:,.2f}."
#             )
#         else:
#             root_cause = (
#                 f"Exception {r['exception_id']} on order {oid} ({carrier}): {r['summary']} "
#                 f"({inv_text}; tracking span: {first_ts} to {last_ts}). "
#                 f"Estimated risk: ${impact:,.2f}."
#             )

#         diagnoses.append(
#             {
#                 "exception_id": r["exception_id"],
#                 "order_id": oid,
#                 "invoice_id": inv_id,
#                 "carrier": carrier,
#                 "exception_type": r["exception_type"],
#                 "dollar_impact_usd": impact,
#                 "invoiced_amount_usd": invoiced_amt,
#                 "contracted_rate_usd": contracted,
#                 "first_timestamp": first_ts,
#                 "last_timestamp": last_ts,
#                 "root_cause": root_cause,
#             }
#         )

#     conn.close()
#     return diagnoses


# def generate_emails(db_path: Optional[Path] = None) -> Dict[str, Any]:
#     """Generate 2 ready-to-send emails grounded directly in SQLite records."""
#     conn = get_connection(db_path)

#     # 1. Carrier dispute notice: top carrier by billing overcharges
#     top_carrier_row = conn.execute(
#         """
#         SELECT carrier, ROUND(SUM(dollar_impact_usd), 2) AS total_overcharge
#         FROM exceptions
#         WHERE exception_type = 'Billing overcharge'
#         GROUP BY carrier
#         ORDER BY total_overcharge DESC
#         LIMIT 1
#         """
#     ).fetchone()

#     carrier_email = {"subject": "", "to": "", "body": "", "carrier": "", "total_usd": 0.0}
#     if top_carrier_row:
#         carrier = top_carrier_row["carrier"]
#         total_ovc = float(top_carrier_row["total_overcharge"])
#         ovc_rows = conn.execute(
#             """
#             SELECT e.invoice_id, e.order_id, e.dollar_impact_usd,
#                    i.billed_amount_usd, o.contracted_rate_usd, e.summary
#             FROM exceptions e
#             JOIN invoices i ON e.invoice_id = i.invoice_id
#             LEFT JOIN orders o ON e.order_id = o.order_id
#             WHERE e.exception_type = 'Billing overcharge' AND e.carrier = ?
#             ORDER BY e.dollar_impact_usd DESC
#             """,
#             (carrier,),
#         ).fetchall()

#         lines = []
#         for row in ovc_rows:
#             contracted_str = (
#                 f"${row['contracted_rate_usd']:,.2f}"
#                 if row["contracted_rate_usd"] is not None
#                 else "$0.00"
#             )
#             lines.append(
#                 f"- {row['invoice_id']} ({row['order_id']}): billed ${row['billed_amount_usd']:,.2f} "
#                 f"vs. contracted {contracted_str} — dispute ${row['dollar_impact_usd']:,.2f}"
#             )

#         carrier_slug = carrier.lower().replace(" ", "")
#         carrier_email = {
#             "carrier": carrier,
#             "total_usd": total_ovc,
#             "to": f"billing-disputes@{carrier_slug}.com",
#             "subject": f"Billing Dispute Notice — {len(ovc_rows)} Invoices Totaling ${total_ovc:,.2f}",
#             "body": (
#                 f"Hi {carrier} Billing Team,\n\n"
#                 f"During our December reconciliation across our ERP order records and invoice ledger, "
#                 f"we flagged {len(ovc_rows)} invoices totaling ${total_ovc:,.2f} above our contracted rates "
#                 f"(or billed against cancelled/duplicate shipments):\n\n"
#                 + "\n".join(lines)
#                 + f"\n\nPlease review these records and issue a credit memo of ${total_ovc:,.2f} or share "
#                 f"rate-card justification within 5 business days.\n\n"
#                 f"Best regards,\n"
#                 f"Operations Finance, SwiftShip Logistics"
#             ),
#         }

#     # 2. Customer update email: highest-impact Enterprise SLA breach
#     top_sla = conn.execute(
#         """
#         SELECT e.*, o.customer_name, o.promised_date, o.order_value_usd
#         FROM exceptions e
#         JOIN orders o ON e.order_id = o.order_id
#         WHERE e.exception_type = 'SLA breach'
#         ORDER BY CASE WHEN e.customer_tier = 'Enterprise' THEN 0 ELSE 1 END,
#                  e.dollar_impact_usd DESC
#         LIMIT 1
#         """
#     ).fetchone()

#     customer_email = {"subject": "", "to": "", "body": "", "order_id": "", "credit_usd": 0.0}
#     if top_sla:
#         details = json.loads(top_sla["details_json"])
#         oid = top_sla["order_id"]
#         cust = top_sla["customer_name"]
#         carrier = top_sla["carrier"]
#         promised = top_sla["promised_date"]
#         credit = float(top_sla["dollar_impact_usd"])
#         deliv_ts = details.get("delivered_time") or f"still in transit as of {details.get('last_event_time', 'today')}"
#         cust_slug = cust.lower().replace(" ", "").replace(",", "")

#         customer_email = {
#             "order_id": oid,
#             "customer_name": cust,
#             "credit_usd": credit,
#             "to": f"logistics@{cust_slug}.com",
#             "subject": f"Delivery Update & SLA Credit for Order {oid}",
#             "body": (
#                 f"Hi {cust} Team,\n\n"
#                 f"We are reaching out proactively about shipment {oid} (carried by {carrier}). "
#                 f"The promised delivery window was {promised}, and our tracking logs show it reached "
#                 f"final status at {deliv_ts}.\n\n"
#                 f"We know late deliveries disrupt your schedule, so we have already applied an SLA "
#                 f"service credit of ${credit:,.2f} to your account. We have also escalated this lane "
#                 f"with {carrier} to prevent repeat delays.\n\n"
#                 f"Please reply to this email if you need proof of delivery or updated scheduling support.\n\n"
#                 f"Best regards,\n"
#                 f"Customer Operations, SwiftShip Logistics"
#             ),
#         }

#     conn.close()
#     return {
#         "carrier_dispute_email": carrier_email,
#         "customer_update_email": customer_email,
#     }


# def verify_grounding(text: str, db_path: Optional[Path] = None) -> Tuple[bool, List[str]]:
#     """Automated code check verifying every order ID, invoice ID, and $ figure matches SQLite DB."""
#     conn = get_connection(db_path)

#     valid_orders = {r[0] for r in conn.execute("SELECT order_id FROM orders").fetchall()}
#     valid_orders |= {r[0] for r in conn.execute("SELECT order_id FROM exceptions").fetchall()}

#     valid_invoices = {r[0] for r in conn.execute("SELECT invoice_id FROM invoices").fetchall()}

#     valid_amounts = set()
#     for table, col in [
#         ("exceptions", "dollar_impact_usd"),
#         ("orders", "order_value_usd"),
#         ("orders", "contracted_rate_usd"),
#         ("invoices", "billed_amount_usd"),
#     ]:
#         for r in conn.execute(f"SELECT {col} FROM {table}").fetchall():
#             if r[0] is not None:
#                 valid_amounts.add(round(float(r[0]), 2))

#     # Also allow SQL-computed carrier/type aggregate totals
#     for r in conn.execute(
#         "SELECT SUM(dollar_impact_usd) FROM exceptions WHERE exception_type = 'Billing overcharge' GROUP BY carrier"
#     ).fetchall():
#         valid_amounts.add(round(float(r[0]), 2))
#     for r in conn.execute(
#         "SELECT SUM(dollar_impact_usd) FROM exceptions GROUP BY exception_type"
#     ).fetchall():
#         valid_amounts.add(round(float(r[0]), 2))
#     valid_amounts.add(0.0)
#     conn.close()

#     mismatches = []

#     for oid in set(re.findall(r"ORD-[A-Z0-9-]+", text)):
#         if oid not in valid_orders:
#             mismatches.append(f"Order ID not found in DB: {oid}")

#     for iid in set(re.findall(r"INV-[A-Z0-9-]+", text)):
#         if iid not in valid_invoices:
#             mismatches.append(f"Invoice ID not found in DB: {iid}")

#     for raw_amt in set(re.findall(r"\$([0-9,]+(?:\.[0-9]{1,2})?)", text)):
#         val = round(float(raw_amt.replace(",", "")), 2)
#         if val not in valid_amounts:
#             mismatches.append(f"Dollar figure not grounded in DB: ${raw_amt}")

#     return len(mismatches) == 0, mismatches


# if __name__ == "__main__":
#     diags = generate_top_3_diagnoses()
#     emails = generate_emails()
#     full_text = json.dumps(diags) + "\n" + emails["carrier_dispute_email"]["body"] + "\n" + emails["customer_update_email"]["body"]
#     ok, issues = verify_grounding(full_text)
#     print(json.dumps({"grounding_ok": ok, "issues": issues, "top_3": diags, "emails": emails}, indent=2))

"""Grounded diagnosis generator with optional LLM synthesis, DB grounding check, and template fallback.

Works with zero API keys:
- If GEMINI_API_KEY is set in the environment, requests a concise plain-English diagnosis from Gemini.
- Runs verify_grounding() to verify every Order ID, Invoice ID, and dollar figure matches SQLite.
- If the API key is missing, the request fails, or verify_grounding() detects ANY mismatch,
  it automatically falls back to the deterministic DB-grounded template.
"""
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from db import get_connection


def _call_llm_if_configured(prompt: str, timeout_sec: int = 8) -> Optional[str]:
    """Optional Gemini REST call using stdlib only (no extra dependencies required)."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.0-flash:generateContent?key={api_key}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 180},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return body["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (urllib.error.URLError, urllib.error.HTTPError, KeyError, IndexError, TimeoutError, ValueError):
        return None


def generate_top_3_diagnoses(
    db_path: Optional[Path] = None,
    use_llm: bool = True,
) -> List[Dict[str, Any]]:
    """Produce plain-English root-cause diagnoses for the top 3 dollar-impact exceptions."""
    conn = get_connection(db_path)
    rows = conn.execute(
        """
        SELECT e.*, o.customer_name, o.promised_date, o.order_value_usd,
               o.contracted_rate_usd, o.order_status
        FROM exceptions e
        LEFT JOIN orders o ON e.order_id = o.order_id
        ORDER BY e.dollar_impact_usd DESC
        LIMIT 3
        """
    ).fetchall()

    diagnoses = []
    for r in rows:
        details = json.loads(r["details_json"])
        oid = r["order_id"]
        inv_id = r["invoice_id"] or "N/A"
        carrier = r["carrier"]
        impact = float(r["dollar_impact_usd"])
        contracted = r["contracted_rate_usd"]
        inv_row = (
            conn.execute("SELECT * FROM invoices WHERE invoice_id = ?", (r["invoice_id"],)).fetchone()
            if r["invoice_id"]
            else None
        )
        invoiced_amt = float(inv_row["billed_amount_usd"]) if inv_row else None

        ev_rows = conn.execute(
            "SELECT * FROM tracking_events WHERE order_id = ? ORDER BY event_time ASC",
            (oid,),
        ).fetchall()
        first_ts = ev_rows[0]["event_time"] if ev_rows else "No tracking scan"
        last_ts = ev_rows[-1]["event_time"] if ev_rows else "No tracking scan"

        inv_text = (
            f"invoiced ${invoiced_amt:,.2f} vs. contracted ${contracted:,.2f}"
            if (invoiced_amt is not None and contracted is not None)
            else f"invoiced amount ${invoiced_amt:,.2f}"
            if invoiced_amt is not None
            else "no linked invoice yet"
        )

        if r["exception_type"] == "SLA breach":
            promised = r["promised_date"]
            deliv = details.get("delivered_time", "still undelivered")
            template_text = (
                f"Order {oid} ({r['customer_tier']} customer {r['customer_name']}) handled by {carrier} "
                f"missed its promised delivery window of {promised} "
                f"(first scan: {first_ts}, actual/last scan: {deliv}). "
                f"Billing check: {inv_text}. Exposure calculated in code: ${impact:,.2f}."
            )
        elif r["exception_type"] == "Billing overcharge":
            rule = details.get("rule", "billing_overcharge")
            template_text = (
                f"Invoice {inv_id} on order {oid} from {carrier} triggered '{rule}' "
                f"({inv_text}; tracking span: {first_ts} to {last_ts}). "
                f"Overcharge recoverable: ${impact:,.2f}."
            )
        else:
            template_text = (
                f"Exception {r['exception_id']} on order {oid} ({carrier}): {r['summary']} "
                f"({inv_text}; tracking span: {first_ts} to {last_ts}). "
                f"Estimated risk: ${impact:,.2f}."
            )

        # Optional LLM synthesis with strict grounding check + template fallback
        root_cause = template_text
        source_mode = "template_fallback"
        if use_llm:
            prompt = (
                "Write a 2-sentence plain-English root cause explanation for a VP of Operations. "
                "Copy every order ID, invoice ID, timestamp, and dollar figure EXACTLY from the facts below "
                "without changing or inventing any number:\n"
                f"{template_text}"
            )
            llm_out = _call_llm_if_configured(prompt)
            if llm_out:
                ok, _ = verify_grounding(llm_out, db_path=db_path)
                if ok:
                    root_cause = llm_out
                    source_mode = "llm_grounded"
                else:
                    source_mode = "template_fallback_grounding_rejected"

        diagnoses.append(
            {
                "exception_id": r["exception_id"],
                "order_id": oid,
                "invoice_id": inv_id,
                "carrier": carrier,
                "exception_type": r["exception_type"],
                "dollar_impact_usd": impact,
                "invoiced_amount_usd": invoiced_amt,
                "contracted_rate_usd": contracted,
                "first_timestamp": first_ts,
                "last_timestamp": last_ts,
                "source_mode": source_mode,
                "root_cause": root_cause,
            }
        )

    conn.close()
    return diagnoses


def generate_emails(db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Generate 2 ready-to-send emails grounded directly in SQLite records."""
    conn = get_connection(db_path)

    # 1. Carrier dispute notice: top carrier by billing overcharges
    top_carrier_row = conn.execute(
        """
        SELECT carrier, ROUND(SUM(dollar_impact_usd), 2) AS total_overcharge
        FROM exceptions
        WHERE exception_type = 'Billing overcharge'
        GROUP BY carrier
        ORDER BY total_overcharge DESC
        LIMIT 1
        """
    ).fetchone()

    carrier_email = {"subject": "", "to": "", "body": "", "carrier": "", "total_usd": 0.0}
    if top_carrier_row:
        carrier = top_carrier_row["carrier"]
        total_ovc = float(top_carrier_row["total_overcharge"])
        ovc_rows = conn.execute(
            """
            SELECT e.invoice_id, e.order_id, e.dollar_impact_usd,
                   i.billed_amount_usd, o.contracted_rate_usd, e.summary
            FROM exceptions e
            JOIN invoices i ON e.invoice_id = i.invoice_id
            LEFT JOIN orders o ON e.order_id = o.order_id
            WHERE e.exception_type = 'Billing overcharge' AND e.carrier = ?
            ORDER BY e.dollar_impact_usd DESC
            """,
            (carrier,),
        ).fetchall()

        lines = []
        for row in ovc_rows:
            contracted_str = (
                f"${row['contracted_rate_usd']:,.2f}"
                if row["contracted_rate_usd"] is not None
                else "$0.00"
            )
            lines.append(
                f"- {row['invoice_id']} ({row['order_id']}): billed ${row['billed_amount_usd']:,.2f} "
                f"vs. contracted {contracted_str} — dispute ${row['dollar_impact_usd']:,.2f}"
            )

        carrier_slug = carrier.lower().replace(" ", "")
        carrier_email = {
            "carrier": carrier,
            "total_usd": total_ovc,
            "to": f"billing-disputes@{carrier_slug}.com",
            "subject": f"Billing Dispute Notice — {len(ovc_rows)} Invoices Totaling ${total_ovc:,.2f}",
            "body": (
                f"Hi {carrier} Billing Team,\n\n"
                f"During our December reconciliation across our ERP order records and invoice ledger, "
                f"we flagged {len(ovc_rows)} invoices totaling ${total_ovc:,.2f} above our contracted rates "
                f"(or billed against cancelled/duplicate shipments):\n\n"
                + "\n".join(lines)
                + f"\n\nPlease review these records and issue a credit memo of ${total_ovc:,.2f} or share "
                f"rate-card justification within 5 business days.\n\n"
                f"Best regards,\n"
                f"Operations Finance, SwiftShip Logistics"
            ),
        }

    # 2. Customer update email: highest-impact Enterprise SLA breach
    top_sla = conn.execute(
        """
        SELECT e.*, o.customer_name, o.promised_date, o.order_value_usd
        FROM exceptions e
        JOIN orders o ON e.order_id = o.order_id
        WHERE e.exception_type = 'SLA breach'
        ORDER BY CASE WHEN e.customer_tier = 'Enterprise' THEN 0 ELSE 1 END,
                 e.dollar_impact_usd DESC
        LIMIT 1
        """
    ).fetchone()

    customer_email = {"subject": "", "to": "", "body": "", "order_id": "", "credit_usd": 0.0}
    if top_sla:
        details = json.loads(top_sla["details_json"])
        oid = top_sla["order_id"]
        cust = top_sla["customer_name"]
        carrier = top_sla["carrier"]
        promised = top_sla["promised_date"]
        credit = float(top_sla["dollar_impact_usd"])
        deliv_ts = details.get("delivered_time") or f"still in transit as of {details.get('last_event_time', 'today')}"
        cust_slug = cust.lower().replace(" ", "").replace(",", "")

        customer_email = {
            "order_id": oid,
            "customer_name": cust,
            "credit_usd": credit,
            "to": f"logistics@{cust_slug}.com",
            "subject": f"Delivery Update & SLA Credit for Order {oid}",
            "body": (
                f"Hi {cust} Team,\n\n"
                f"We are reaching out proactively about shipment {oid} (carried by {carrier}). "
                f"The promised delivery window was {promised}, and our tracking logs show it reached "
                f"final status at {deliv_ts}.\n\n"
                f"We know late deliveries disrupt your schedule, so we have already applied an SLA "
                f"service credit of ${credit:,.2f} to your account. We have also escalated this lane "
                f"with {carrier} to prevent repeat delays.\n\n"
                f"Please reply to this email if you need proof of delivery or updated scheduling support.\n\n"
                f"Best regards,\n"
                f"Customer Operations, SwiftShip Logistics"
            ),
        }

    conn.close()
    return {
        "carrier_dispute_email": carrier_email,
        "customer_update_email": customer_email,
    }


def verify_grounding(text: str, db_path: Optional[Path] = None) -> Tuple[bool, List[str]]:
    """Automated code check verifying every order ID, invoice ID, and $ figure matches SQLite DB."""
    conn = get_connection(db_path)

    valid_orders = {r[0] for r in conn.execute("SELECT order_id FROM orders").fetchall()}
    valid_orders |= {r[0] for r in conn.execute("SELECT order_id FROM exceptions").fetchall()}

    valid_invoices = {r[0] for r in conn.execute("SELECT invoice_id FROM invoices").fetchall()}

    valid_amounts = set()
    for table, col in [
        ("exceptions", "dollar_impact_usd"),
        ("orders", "order_value_usd"),
        ("orders", "contracted_rate_usd"),
        ("invoices", "billed_amount_usd"),
    ]:
        for r in conn.execute(f"SELECT {col} FROM {table}").fetchall():
            if r[0] is not None:
                valid_amounts.add(round(float(r[0]), 2))

    # Also allow SQL-computed carrier/type aggregate totals
    for r in conn.execute(
        "SELECT SUM(dollar_impact_usd) FROM exceptions WHERE exception_type = 'Billing overcharge' GROUP BY carrier"
    ).fetchall():
        valid_amounts.add(round(float(r[0]), 2))
    for r in conn.execute(
        "SELECT SUM(dollar_impact_usd) FROM exceptions GROUP BY exception_type"
    ).fetchall():
        valid_amounts.add(round(float(r[0]), 2))
    valid_amounts.add(0.0)
    conn.close()

    mismatches = []

    for oid in set(re.findall(r"ORD-[A-Z0-9-]+", text)):
        if oid not in valid_orders:
            mismatches.append(f"Order ID not found in DB: {oid}")

    for iid in set(re.findall(r"INV-[A-Z0-9-]+", text)):
        if iid not in valid_invoices:
            mismatches.append(f"Invoice ID not found in DB: {iid}")

    for raw_amt in set(re.findall(r"\$([0-9,]+(?:\.[0-9]{1,2})?)", text)):
        val = round(float(raw_amt.replace(",", "")), 2)
        if val not in valid_amounts:
            mismatches.append(f"Dollar figure not grounded in DB: ${raw_amt}")

    return len(mismatches) == 0, mismatches


if __name__ == "__main__":
    diags = generate_top_3_diagnoses()
    emails = generate_emails()
    full_text = json.dumps(diags) + "\n" + emails["carrier_dispute_email"]["body"] + "\n" + emails["customer_update_email"]["body"]
    ok, issues = verify_grounding(full_text)
    print(json.dumps({"grounding_ok": ok, "issues": issues, "top_3": diags, "emails": emails}, indent=2))
