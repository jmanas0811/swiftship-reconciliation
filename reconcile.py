"""Deterministic rule-based reconciliation engine for SwiftShip Logistics.

All dollar impact calculations are performed strictly in Python/SQL.
Raises 4 exception types:
1. SLA breach (Enterprise vs Standard flagged)
2. Billing overcharge (above tolerance, cancelled order billed, duplicate invoice)
3. Stalled shipment (>48 hours without update while in transit)
4. Orphan or conflict (missing ERP order, or contradictory tracking/order status)
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import (
    BILLING_TOLERANCE_PCT,
    BILLING_TOLERANCE_USD,
    CONFLICT_RISK_BASE_USD,
    DB_PATH,
    SLA_PENALTY_ENTERPRISE_MIN,
    SLA_PENALTY_ENTERPRISE_RATE,
    SLA_PENALTY_STANDARD_MIN,
    SLA_PENALTY_STANDARD_RATE,
    SNAPSHOT_TIME_ISO,
    STALLED_HOURS_THRESHOLD,
    STALLED_RISK_ENTERPRISE_USD,
    STALLED_RISK_STANDARD_USD,
)
from db import get_connection, init_db


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sla_penalty(order_value_usd: float, tier: str) -> float:
    if tier == "Enterprise":
        return round(max(SLA_PENALTY_ENTERPRISE_MIN, order_value_usd * SLA_PENALTY_ENTERPRISE_RATE), 2)
    return round(max(SLA_PENALTY_STANDARD_MIN, order_value_usd * SLA_PENALTY_STANDARD_RATE), 2)


def run_reconciliation(db_path: Optional[Path] = None) -> Dict[str, Any]:
    init_db(db_path)
    conn = get_connection(db_path)
    snapshot_dt = _parse_iso(SNAPSHOT_TIME_ISO)

    # Preserve existing manual resolution statuses across re-runs
    prev_statuses = {
        row["exception_id"]: row["resolution_status"]
        for row in conn.execute("SELECT exception_id, resolution_status FROM exceptions").fetchall()
    }

    orders = {
        row["order_id"]: dict(row)
        for row in conn.execute("SELECT * FROM orders").fetchall()
    }

    events_by_order: Dict[str, List[Dict[str, Any]]] = {}
    for row in conn.execute("SELECT * FROM tracking_events ORDER BY event_time ASC").fetchall():
        d = dict(row)
        events_by_order.setdefault(d["order_id"], []).append(d)

    invoices_by_order: Dict[str, List[Dict[str, Any]]] = {}
    all_invoices = []
    for row in conn.execute("SELECT * FROM invoices ORDER BY invoice_date ASC, invoice_id ASC").fetchall():
        d = dict(row)
        all_invoices.append(d)
        invoices_by_order.setdefault(d["order_id"], []).append(d)

    new_exceptions: List[Dict[str, Any]] = []

    def add_exc(
        exc_id: str,
        order_id: str,
        invoice_id: Optional[str],
        carrier: str,
        tier: str,
        exc_type: str,
        severity: str,
        dollar_impact: float,
        summary: str,
        details: Dict[str, Any],
    ):
        new_exceptions.append(
            {
                "exception_id": exc_id,
                "order_id": order_id,
                "invoice_id": invoice_id,
                "carrier": carrier,
                "customer_tier": tier,
                "exception_type": exc_type,
                "severity": severity,
                "dollar_impact_usd": round(float(dollar_impact), 2),
                "summary": summary,
                "details_json": json.dumps(details, default=str),
                "resolution_status": prev_statuses.get(exc_id, "OPEN"),
                "updated_at": _now_iso(),
            }
        )

    # 1. Order-centric checks: SLA breach, Stalled shipment, Status conflict
    for order_id, order in orders.items():
        evs = sorted(events_by_order.get(order_id, []), key=lambda x: x["event_time"])
        invs = invoices_by_order.get(order_id, [])
        first_inv_id = invs[0]["invoice_id"] if invs else None
        carrier = order["carrier"]
        tier = order["customer_tier"]
        promised_dt = _parse_iso(order["promised_date"])
        order_val = float(order["order_value_usd"])
        contracted = float(order["contracted_rate_usd"])

        if order["order_status"] == "Cancelled":
            # Check contradictory tracking activity on cancelled order
            out_or_deliv = [e for e in evs if e["status"] in ("OutForDelivery", "Delivered")]
            if out_or_deliv:
                e = out_or_deliv[-1]
                add_exc(
                    exc_id=f"EXC-CONF-CANC-{order_id}",
                    order_id=order_id,
                    invoice_id=first_inv_id,
                    carrier=carrier,
                    tier=tier,
                    exc_type="Orphan or conflict",
                    severity="HIGH",
                    dollar_impact=CONFLICT_RISK_BASE_USD,
                    summary=f"Order {order_id} is Cancelled in ERP but tracking shows {e['status']} on {e['event_time']}.",
                    details={
                        "rule": "cancelled_order_active_tracking",
                        "order_status": order["order_status"],
                        "conflicting_event_id": e["event_id"],
                        "conflicting_status": e["status"],
                        "conflicting_time": e["event_time"],
                        "contracted_rate_usd": contracted,
                    },
                )
            continue

        delivered_evs = [e for e in evs if e["status"] == "Delivered"]

        # Contradictory tracking status: event after Delivered
        if delivered_evs:
            first_deliv_dt = _parse_iso(delivered_evs[0]["event_time"])
            after_deliv = [
                e
                for e in evs
                if _parse_iso(e["event_time"]) > first_deliv_dt and e["status"] != "Delivered"
            ]
            if after_deliv:
                bad_ev = after_deliv[-1]
                add_exc(
                    exc_id=f"EXC-CONF-SEQ-{order_id}",
                    order_id=order_id,
                    invoice_id=first_inv_id,
                    carrier=carrier,
                    tier=tier,
                    exc_type="Orphan or conflict",
                    severity="MEDIUM",
                    dollar_impact=CONFLICT_RISK_BASE_USD,
                    summary=(
                        f"Status conflict on {order_id}: Delivered at {delivered_evs[0]['event_time']} "
                        f"followed by {bad_ev['status']} at {bad_ev['event_time']}."
                    ),
                    details={
                        "rule": "event_after_delivered",
                        "delivered_time": delivered_evs[0]["event_time"],
                        "conflicting_event_id": bad_ev["event_id"],
                        "conflicting_status": bad_ev["status"],
                        "conflicting_time": bad_ev["event_time"],
                        "contracted_rate_usd": contracted,
                    },
                )

            # SLA breach (delivered late)
            if first_deliv_dt > promised_dt:
                hours_late = round((first_deliv_dt - promised_dt).total_seconds() / 3600.0, 1)
                penalty = _sla_penalty(order_val, tier)
                add_exc(
                    exc_id=f"EXC-SLA-{order_id}",
                    order_id=order_id,
                    invoice_id=first_inv_id,
                    carrier=carrier,
                    tier=tier,
                    exc_type="SLA breach",
                    severity="HIGH" if tier == "Enterprise" else "MEDIUM",
                    dollar_impact=penalty,
                    summary=(
                        f"[{tier}] SLA breach: {order_id} delivered {hours_late}h late "
                        f"(promised {order['promised_date']}, delivered {delivered_evs[0]['event_time']})."
                    ),
                    details={
                        "rule": "delivered_after_promised_window",
                        "customer_name": order["customer_name"],
                        "customer_tier": tier,
                        "promised_date": order["promised_date"],
                        "delivered_time": delivered_evs[0]["event_time"],
                        "hours_late": hours_late,
                        "order_value_usd": order_val,
                        "contracted_rate_usd": contracted,
                        "invoiced_amount_usd": invs[0]["billed_amount_usd"] if invs else None,
                        "penalty_formula": (
                            f"max(${SLA_PENALTY_ENTERPRISE_MIN:.0f}, {int(SLA_PENALTY_ENTERPRISE_RATE*100)}% of ${order_val:,.2f})"
                            if tier == "Enterprise"
                            else f"max(${SLA_PENALTY_STANDARD_MIN:.0f}, {int(SLA_PENALTY_STANDARD_RATE*100)}% of ${order_val:,.2f})"
                        ),
                    },
                )
        else:
            # Not delivered yet
            if snapshot_dt > promised_dt:
                hours_overdue = round((snapshot_dt - promised_dt).total_seconds() / 3600.0, 1)
                penalty = _sla_penalty(order_val, tier)
                last_ev = evs[-1] if evs else None
                add_exc(
                    exc_id=f"EXC-SLA-{order_id}",
                    order_id=order_id,
                    invoice_id=first_inv_id,
                    carrier=carrier,
                    tier=tier,
                    exc_type="SLA breach",
                    severity="HIGH" if tier == "Enterprise" else "MEDIUM",
                    dollar_impact=penalty,
                    summary=(
                        f"[{tier}] Open SLA breach: {order_id} is {hours_overdue}h past promised date "
                        f"{order['promised_date']} and still undelivered."
                    ),
                    details={
                        "rule": "past_promised_undelivered",
                        "customer_name": order["customer_name"],
                        "customer_tier": tier,
                        "promised_date": order["promised_date"],
                        "last_status": last_ev["status"] if last_ev else "NoTracking",
                        "last_event_time": last_ev["event_time"] if last_ev else None,
                        "hours_overdue": hours_overdue,
                        "order_value_usd": order_val,
                        "contracted_rate_usd": contracted,
                        "invoiced_amount_usd": invs[0]["billed_amount_usd"] if invs else None,
                    },
                )

            # Stalled shipment (>48h without tracking update while in transit)
            if evs:
                last_ev = evs[-1]
                last_dt = _parse_iso(last_ev["event_time"])
                hours_silent = round((snapshot_dt - last_dt).total_seconds() / 3600.0, 1)
                if hours_silent > STALLED_HOURS_THRESHOLD:
                    risk_amt = STALLED_RISK_ENTERPRISE_USD if tier == "Enterprise" else STALLED_RISK_STANDARD_USD
                    add_exc(
                        exc_id=f"EXC-STALL-{order_id}",
                        order_id=order_id,
                        invoice_id=first_inv_id,
                        carrier=carrier,
                        tier=tier,
                        exc_type="Stalled shipment",
                        severity="HIGH" if tier == "Enterprise" else "MEDIUM",
                        dollar_impact=risk_amt,
                        summary=(
                            f"Stalled shipment: {order_id} has had no scan for {hours_silent}h "
                            f"(last: {last_ev['status']} at {last_ev['location']} on {last_ev['event_time']})."
                        ),
                        details={
                            "rule": "no_update_over_48h",
                            "last_event_id": last_ev["event_id"],
                            "last_status": last_ev["status"],
                            "last_location": last_ev["location"],
                            "last_event_time": last_ev["event_time"],
                            "hours_silent": hours_silent,
                            "snapshot_time": SNAPSHOT_TIME_ISO,
                        },
                    )

    # 2. Invoice-centric checks: Billing overcharge, duplicate invoice, cancelled order billed, orphan invoice
    seen_billed_orders = {}
    for inv in all_invoices:
        inv_id = inv["invoice_id"]
        oid = inv["order_id"]
        carrier = inv["carrier"]
        billed_usd = float(inv["billed_amount_usd"])

        if oid not in orders:
            add_exc(
                exc_id=f"EXC-ORPH-INV-{inv_id}",
                order_id=oid,
                invoice_id=inv_id,
                carrier=carrier,
                tier="Unknown",
                exc_type="Orphan or conflict",
                severity="HIGH",
                dollar_impact=billed_usd,
                summary=f"Orphan invoice {inv_id} (${billed_usd:,.2f}) references unknown ERP order {oid}.",
                details={
                    "rule": "invoice_without_erp_order",
                    "invoice_id": inv_id,
                    "order_id": oid,
                    "invoice_date": inv["invoice_date"],
                    "billed_amount_usd": billed_usd,
                    "billed_amount_raw": inv["billed_amount_raw"],
                    "currency": inv["currency"],
                },
            )
            continue

        order = orders[oid]
        tier = order["customer_tier"]
        contracted = float(order["contracted_rate_usd"])

        # Cancelled order billed
        if order["order_status"] == "Cancelled":
            add_exc(
                exc_id=f"EXC-OVC-CANC-{inv_id}",
                order_id=oid,
                invoice_id=inv_id,
                carrier=carrier,
                tier=tier,
                exc_type="Billing overcharge",
                severity="HIGH",
                dollar_impact=billed_usd,
                summary=(
                    f"Cancelled order billed: {inv_id} charged ${billed_usd:,.2f} "
                    f"for cancelled order {oid}."
                ),
                details={
                    "rule": "billed_cancelled_order",
                    "invoice_id": inv_id,
                    "order_id": oid,
                    "order_status": order["order_status"],
                    "contracted_rate_usd": contracted,
                    "invoiced_amount_usd": billed_usd,
                    "invoice_date": inv["invoice_date"],
                },
            )
            continue

        # Duplicate billing for same order (different invoice_id)
        if oid in seen_billed_orders:
            orig_inv = seen_billed_orders[oid]
            add_exc(
                exc_id=f"EXC-OVC-DUP-{inv_id}",
                order_id=oid,
                invoice_id=inv_id,
                carrier=carrier,
                tier=tier,
                exc_type="Billing overcharge",
                severity="HIGH",
                dollar_impact=billed_usd,
                summary=(
                    f"Duplicate invoice: {inv_id} (${billed_usd:,.2f}) double-bills order {oid} "
                    f"(already billed on {orig_inv})."
                ),
                details={
                    "rule": "duplicate_invoice_same_order",
                    "invoice_id": inv_id,
                    "original_invoice_id": orig_inv,
                    "order_id": oid,
                    "contracted_rate_usd": contracted,
                    "invoiced_amount_usd": billed_usd,
                    "invoice_date": inv["invoice_date"],
                },
            )
            continue
        seen_billed_orders[oid] = inv_id

        # Rate overcharge beyond tolerance ($25 or 3%)
        allowed_diff = max(BILLING_TOLERANCE_USD, round(contracted * BILLING_TOLERANCE_PCT, 2))
        diff = round(billed_usd - contracted, 2)
        if diff > allowed_diff:
            add_exc(
                exc_id=f"EXC-OVC-RATE-{inv_id}",
                order_id=oid,
                invoice_id=inv_id,
                carrier=carrier,
                tier=tier,
                exc_type="Billing overcharge",
                severity="HIGH" if diff >= 350 else "MEDIUM",
                dollar_impact=diff,
                summary=(
                    f"Rate overcharge on {inv_id} ({oid}): invoiced ${billed_usd:,.2f} vs. "
                    f"contracted ${contracted:,.2f} (+${diff:,.2f})."
                ),
                details={
                    "rule": "overcharge_above_tolerance",
                    "invoice_id": inv_id,
                    "order_id": oid,
                    "contracted_rate_usd": contracted,
                    "invoiced_amount_usd": billed_usd,
                    "invoiced_raw": inv["billed_amount_raw"],
                    "currency": inv["currency"],
                    "overcharge_usd": diff,
                    "tolerance_usd": allowed_diff,
                    "invoice_date": inv["invoice_date"],
                },
            )

    # 3. Orphan tracking events (unknown order_id)
    for oid, evs in events_by_order.items():
        if oid not in orders:
            last_ev = evs[-1]
            add_exc(
                exc_id=f"EXC-ORPH-TRK-{oid}",
                order_id=oid,
                invoice_id=None,
                carrier=last_ev["carrier"] or "Unknown",
                tier="Unknown",
                exc_type="Orphan or conflict",
                severity="MEDIUM",
                dollar_impact=CONFLICT_RISK_BASE_USD,
                summary=(
                    f"Orphan tracking event {last_ev['event_id']} ({last_ev['status']}) "
                    f"references unknown ERP order {oid}."
                ),
                details={
                    "rule": "tracking_without_erp_order",
                    "event_id": last_ev["event_id"],
                    "order_id": oid,
                    "status": last_ev["status"],
                    "event_time": last_ev["event_time"],
                    "location": last_ev["location"],
                },
            )

    # Replace exceptions atomically while keeping preserved resolution statuses
    conn.execute("DELETE FROM exceptions")
    conn.executemany(
        """
        INSERT INTO exceptions (
            exception_id, order_id, invoice_id, carrier, customer_tier,
            exception_type, severity, dollar_impact_usd, summary,
            details_json, resolution_status, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                e["exception_id"],
                e["order_id"],
                e["invoice_id"],
                e["carrier"],
                e["customer_tier"],
                e["exception_type"],
                e["severity"],
                e["dollar_impact_usd"],
                e["summary"],
                e["details_json"],
                e["resolution_status"],
                e["updated_at"],
            )
            for e in new_exceptions
        ],
    )
    conn.commit()

    summary = get_reconciliation_summary(db_path)
    conn.close()
    return summary


def get_reconciliation_summary(db_path: Optional[Path] = None) -> Dict[str, Any]:
    conn = get_connection(db_path)

    total_orders = conn.execute("SELECT COUNT(*) FROM orders WHERE order_status != 'Cancelled'").fetchone()[0]
    sla_breach_orders = conn.execute(
        "SELECT COUNT(DISTINCT order_id) FROM exceptions WHERE exception_type = 'SLA breach'"
    ).fetchone()[0]
    total_at_risk = conn.execute("SELECT COALESCE(SUM(dollar_impact_usd), 0) FROM exceptions").fetchone()[0]
    overcharges_usd = conn.execute(
        "SELECT COALESCE(SUM(dollar_impact_usd), 0) FROM exceptions WHERE exception_type = 'Billing overcharge'"
    ).fetchone()[0]
    quarantined_pending = conn.execute(
        "SELECT COUNT(*) FROM quarantine WHERE status = 'PENDING'"
    ).fetchone()[0]

    by_type = [
        dict(r)
        for r in conn.execute(
            """
            SELECT exception_type,
                   COUNT(*) AS exception_count,
                   ROUND(SUM(dollar_impact_usd), 2) AS total_usd
            FROM exceptions
            GROUP BY exception_type
            ORDER BY total_usd DESC
            """
        ).fetchall()
    ]

    by_carrier = [
        dict(r)
        for r in conn.execute(
            """
            SELECT carrier,
                   COUNT(*) AS exception_count,
                   ROUND(SUM(dollar_impact_usd), 2) AS total_usd
            FROM exceptions
            GROUP BY carrier
            ORDER BY total_usd DESC
            """
        ).fetchall()
    ]

    sla_by_tier = [
        dict(r)
        for r in conn.execute(
            """
            SELECT customer_tier,
                   COUNT(*) AS breach_count,
                   ROUND(SUM(dollar_impact_usd), 2) AS total_usd
            FROM exceptions
            WHERE exception_type = 'SLA breach'
            GROUP BY customer_tier
            ORDER BY total_usd DESC
            """
        ).fetchall()
    ]

    # Top 3 fixes ranked strictly by dollar impact calculated in SQL
    fix_map = {
        "SLA breach": "Enforce automated 24h-prior delay alerts & re-route Enterprise loads before SLA window expires",
        "Billing overcharge": "Block invoice approval unless billed USD matches contracted rate (±3% / $25) & order is active/unbilled",
        "Stalled shipment": "Auto-escalate any in-transit shipment with >48h scan silence directly to carrier ops desk",
        "Orphan or conflict": "Require valid ERP order_id lookup at webhook/invoice intake & quarantine mismatches for daily ops triage",
    }

    top_3_fixes = [
        {
            "rank": idx + 1,
            "exception_type": row["exception_type"],
            "fix": fix_map.get(row["exception_type"], "Investigate root cause"),
            "exception_count": row["exception_count"],
            "recoverable_usd": row["total_usd"],
        }
        for idx, row in enumerate(by_type[:3])
    ]

    conn.close()
    sla_rate = round((sla_breach_orders / total_orders * 100.0), 1) if total_orders else 0.0

    return {
        "total_at_risk_usd": round(total_at_risk, 2),
        "sla_breach_rate_pct": sla_rate,
        "sla_breach_count": sla_breach_orders,
        "active_orders_total": total_orders,
        "overcharges_usd": round(overcharges_usd, 2),
        "quarantined_pending": quarantined_pending,
        "by_exception_type": by_type,
        "by_carrier": by_carrier,
        "sla_by_tier": sla_by_tier,
        "top_3_fixes": top_3_fixes,
    }


if __name__ == "__main__":
    print(json.dumps(run_reconciliation(), indent=2))
