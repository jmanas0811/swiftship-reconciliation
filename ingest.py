"""Idempotent ingestion pipeline with quarantine and column alias normalization."""
import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import (
    CURRENCY_SYMBOLS,
    DATA_DIR,
    DB_PATH,
    ERP_COLUMN_ALIASES,
    FX_TO_USD,
    INVOICE_COLUMN_ALIASES,
    VALID_ORDER_STATUSES,
    VALID_TIERS,
    VALID_TRACKING_STATUSES,
)
from db import get_connection, init_db


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record_hash(source_table: str, payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(f"{source_table}:{canonical}".encode("utf-8")).hexdigest()[:24]


def normalize_columns(row: Dict[str, Any], alias_map: Dict[str, str]) -> Dict[str, Any]:
    out = {}
    for k, v in row.items():
        if k is None:
            continue
        clean_k = k.strip().lower().replace(" ", "_")
        target = alias_map.get(clean_k, clean_k)
        out[target] = v.strip() if isinstance(v, str) else v
    return out


def parse_date_iso(raw: Any, date_only: bool = False) -> Tuple[Optional[str], Optional[str]]:
    if raw is None or str(raw).strip() == "":
        return None, "missing date value"
    s = str(raw).strip()
    formats = [
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%Y-%m-%d",
        "%m/%d/%Y",
        "%d-%b-%Y",
        "%Y/%m/%d",
        "%d/%m/%Y",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            if date_only:
                return dt.strftime("%Y-%m-%dT18:00:00Z"), None
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), None
        except ValueError:
            continue
    return None, f"unparseable date format: '{s}'"


def parse_money_usd(raw: Any, default_currency: str = "USD") -> Tuple[Optional[float], Optional[str], Optional[str]]:
    if raw is None or str(raw).strip() == "":
        return None, None, "missing monetary amount"
    s = str(raw).strip()
    currency = (default_currency or "USD").strip().upper()

    for sym, code in CURRENCY_SYMBOLS.items():
        if sym in s:
            currency = code
            s = s.replace(sym, "").strip()

    prefix_match = re.match(r"^([A-Za-z]{3})\s+(.+)$", s)
    if prefix_match:
        currency = prefix_match.group(1).upper()
        s = prefix_match.group(2).strip()

    s_clean = s.replace(",", "")
    try:
        amount = float(s_clean)
    except ValueError:
        return None, currency, f"non-numeric amount: '{raw}'"

    if amount < 0:
        return None, currency, f"negative amount not allowed: {raw}"

    if currency not in FX_TO_USD:
        return None, currency, f"unsupported currency: '{currency}'"

    usd_value = round(amount * FX_TO_USD[currency], 2)
    return usd_value, currency, None


def _quarantine_record(
    conn,
    source_table: str,
    source_file: str,
    reason: str,
    raw_payload: Dict[str, Any],
) -> bool:
    rhash = _record_hash(source_table, raw_payload)
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO quarantine
            (record_hash, source_table, source_file, reason, raw_payload, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
        """,
        (rhash, source_table, source_file, reason, json.dumps(raw_payload, default=str), _now_iso()),
    )
    return cur.rowcount == 1


def _validate_and_insert_order(conn, raw_row: Dict[str, Any], source_file: str) -> str:
    """Returns 'inserted', 'duplicate', or 'quarantined'."""
    row = normalize_columns(raw_row, ERP_COLUMN_ALIASES)

    order_id = str(row.get("order_id") or "").strip()
    if not order_id:
        _quarantine_record(conn, "orders", source_file, "Missing required field: order_id", raw_row)
        return "quarantined"

    carrier = str(row.get("carrier") or "").strip()
    if not carrier:
        _quarantine_record(conn, "orders", source_file, f"Missing required field: carrier (order_id={order_id})", raw_row)
        return "quarantined"

    tier = str(row.get("customer_tier") or "Standard").strip().title()
    if tier not in VALID_TIERS:
        _quarantine_record(conn, "orders", source_file, f"Invalid customer_tier: '{tier}'", raw_row)
        return "quarantined"

    promised_iso, date_err = parse_date_iso(row.get("promised_date"), date_only=True)
    if date_err:
        _quarantine_record(conn, "orders", source_file, f"Invalid promised_date ({date_err})", raw_row)
        return "quarantined"

    default_curr = str(row.get("currency") or "USD")
    order_val, _, val_err = parse_money_usd(row.get("order_value"), default_curr)
    if val_err:
        _quarantine_record(conn, "orders", source_file, f"Invalid order_value ({val_err})", raw_row)
        return "quarantined"

    contract_val, _, cr_err = parse_money_usd(row.get("contracted_rate"), default_curr)
    if cr_err:
        _quarantine_record(conn, "orders", source_file, f"Invalid contracted_rate ({cr_err})", raw_row)
        return "quarantined"

    status = str(row.get("order_status") or "Active").strip().title()
    if status not in VALID_ORDER_STATUSES:
        _quarantine_record(conn, "orders", source_file, f"Invalid order_status: '{status}'", raw_row)
        return "quarantined"

    customer_name = str(row.get("customer_name") or "Unknown Customer").strip()

    cur = conn.execute(
        """
        INSERT OR IGNORE INTO orders (
            order_id, customer_name, customer_tier, carrier, promised_date,
            order_value_usd, contracted_rate_usd, order_status,
            raw_promised_date, source_file, ingested_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order_id,
            customer_name,
            tier,
            carrier,
            promised_iso,
            order_val,
            contract_val,
            status,
            str(row.get("promised_date") or ""),
            source_file,
            _now_iso(),
        ),
    )
    return "inserted" if cur.rowcount == 1 else "duplicate"


def _validate_and_insert_event(conn, raw_row: Dict[str, Any], source_file: str) -> str:
    event_id = str(raw_row.get("event_id") or "").strip()
    if not event_id:
        _quarantine_record(conn, "tracking_events", source_file, "Missing required field: event_id", raw_row)
        return "quarantined"

    order_id = str(raw_row.get("order_id") or "").strip()
    if not order_id:
        _quarantine_record(conn, "tracking_events", source_file, "Missing required field: order_id", raw_row)
        return "quarantined"

    status = str(raw_row.get("status") or "").strip()
    if status not in VALID_TRACKING_STATUSES:
        _quarantine_record(
            conn,
            "tracking_events",
            source_file,
            f"Unknown tracking status: '{status}' (expected one of {VALID_TRACKING_STATUSES})",
            raw_row,
        )
        return "quarantined"

    event_iso, date_err = parse_date_iso(raw_row.get("event_time"), date_only=False)
    if date_err:
        _quarantine_record(conn, "tracking_events", source_file, f"Invalid event_time ({date_err})", raw_row)
        return "quarantined"

    cur = conn.execute(
        """
        INSERT OR IGNORE INTO tracking_events (
            event_id, order_id, carrier, status, event_time, location,
            raw_event_time, source_file, ingested_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            order_id,
            str(raw_row.get("carrier") or "").strip(),
            status,
            event_iso,
            str(raw_row.get("location") or "").strip(),
            str(raw_row.get("event_time") or ""),
            source_file,
            _now_iso(),
        ),
    )
    return "inserted" if cur.rowcount == 1 else "duplicate"


def _validate_and_insert_invoice(conn, raw_row: Dict[str, Any], source_file: str) -> str:
    row = normalize_columns(raw_row, INVOICE_COLUMN_ALIASES)

    invoice_id = str(row.get("invoice_id") or "").strip()
    if not invoice_id:
        _quarantine_record(conn, "invoices", source_file, "Missing required field: invoice_id", raw_row)
        return "quarantined"

    order_id = str(row.get("order_id") or "").strip()
    if not order_id:
        _quarantine_record(conn, "invoices", source_file, "Missing required field: order_id", raw_row)
        return "quarantined"

    carrier = str(row.get("carrier") or "").strip()
    if not carrier:
        _quarantine_record(conn, "invoices", source_file, f"Missing required field: carrier (invoice_id={invoice_id})", raw_row)
        return "quarantined"

    inv_iso, date_err = parse_date_iso(row.get("invoice_date"), date_only=True)
    if date_err:
        _quarantine_record(conn, "invoices", source_file, f"Invalid invoice_date ({date_err})", raw_row)
        return "quarantined"

    default_curr = str(row.get("currency") or "USD")
    billed_usd, norm_curr, amt_err = parse_money_usd(row.get("billed_amount"), default_curr)
    if amt_err:
        _quarantine_record(conn, "invoices", source_file, f"Invalid billed_amount ({amt_err})", raw_row)
        return "quarantined"

    refund_raw = row.get("refund_claim", "0")
    refund_usd, _, ref_err = parse_money_usd(refund_raw, "USD") if str(refund_raw).strip() else (0.0, "USD", None)
    if ref_err:
        refund_usd = 0.0

    cur = conn.execute(
        """
        INSERT OR IGNORE INTO invoices (
            invoice_id, order_id, carrier, invoice_date, billed_amount_raw,
            currency, billed_amount_usd, refund_claim_usd, source_file, ingested_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            invoice_id,
            order_id,
            carrier,
            inv_iso[:10],
            str(row.get("billed_amount") or ""),
            norm_curr,
            billed_usd,
            refund_usd or 0.0,
            source_file,
            _now_iso(),
        ),
    )
    return "inserted" if cur.rowcount == 1 else "duplicate"


def run_ingestion(
    data_dir: Path = DATA_DIR,
    db_path: Optional[Path] = None,
    source_batch: str = "seed_batch",
) -> Dict[str, Any]:
    init_db(db_path)
    conn = get_connection(db_path)

    stats = {
        "source_batch": source_batch,
        "orders_inserted": 0,
        "orders_skipped_dup": 0,
        "events_inserted": 0,
        "events_skipped_dup": 0,
        "invoices_inserted": 0,
        "invoices_skipped_dup": 0,
        "quarantined": 0,
    }

    erp_file = data_dir / "erp_orders.csv"
    if erp_file.exists():
        with open(erp_file, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                res = _validate_and_insert_order(conn, row, erp_file.name)
                if res == "inserted":
                    stats["orders_inserted"] += 1
                elif res == "duplicate":
                    stats["orders_skipped_dup"] += 1
                else:
                    stats["quarantined"] += 1

    tracking_file = data_dir / "carrier_tracking.json"
    if tracking_file.exists():
        with open(tracking_file, "r", encoding="utf-8") as f:
            events = json.load(f)
            for row in events:
                res = _validate_and_insert_event(conn, row, tracking_file.name)
                if res == "inserted":
                    stats["events_inserted"] += 1
                elif res == "duplicate":
                    stats["events_skipped_dup"] += 1
                else:
                    stats["quarantined"] += 1

    invoice_file = data_dir / "billing_invoices.csv"
    if invoice_file.exists():
        with open(invoice_file, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                res = _validate_and_insert_invoice(conn, row, invoice_file.name)
                if res == "inserted":
                    stats["invoices_inserted"] += 1
                elif res == "duplicate":
                    stats["invoices_skipped_dup"] += 1
                else:
                    stats["quarantined"] += 1

    conn.execute(
        """
        INSERT INTO ingestion_runs (
            source_batch, orders_inserted, orders_skipped_dup,
            events_inserted, events_skipped_dup,
            invoices_inserted, invoices_skipped_dup, quarantined, ran_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_batch,
            stats["orders_inserted"],
            stats["orders_skipped_dup"],
            stats["events_inserted"],
            stats["events_skipped_dup"],
            stats["invoices_inserted"],
            stats["invoices_skipped_dup"],
            stats["quarantined"],
            _now_iso(),
        ),
    )

    conn.commit()
    conn.close()
    return stats


def replay_quarantined_record(
    quarantine_id: int,
    corrected_payload: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Replay a user-edited quarantined record back into the target table."""
    init_db(db_path)
    conn = get_connection(db_path)
    qrow = conn.execute(
        "SELECT * FROM quarantine WHERE quarantine_id = ?", (quarantine_id,)
    ).fetchone()
    if not qrow:
        conn.close()
        return False, f"Quarantine record #{quarantine_id} not found."

    source_table = qrow["source_table"]
    source_file = f"replay_q{quarantine_id}"

    # Validate before updating quarantine status (use a temporary quarantine check)
    before_q_count = conn.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]

    if source_table == "orders":
        res = _validate_and_insert_order(conn, corrected_payload, source_file)
    elif source_table == "tracking_events":
        res = _validate_and_insert_event(conn, corrected_payload, source_file)
    elif source_table == "invoices":
        res = _validate_and_insert_invoice(conn, corrected_payload, source_file)
    else:
        conn.close()
        return False, f"Unsupported source table: {source_table}"

    after_q_count = conn.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]

    if res in ("inserted", "duplicate"):
        conn.execute(
            """
            UPDATE quarantine
            SET status = 'REPLAYED', replayed_at = ?, raw_payload = ?
            WHERE quarantine_id = ?
            """,
            (_now_iso(), json.dumps(corrected_payload, default=str), quarantine_id),
        )
        conn.execute(
            """
            INSERT INTO audit_log (exception_id, action, actor, notes, created_at)
            VALUES (NULL, 'QUARANTINE_REPLAYED', 'ops_user', ?, ?)
            """,
            (f"Replayed quarantine #{quarantine_id} into {source_table} ({res})", _now_iso()),
        )
        conn.commit()
        conn.close()
        msg = (
            f"Successfully replayed into `{source_table}` ({res})."
            if res == "inserted"
            else f"Record already existed in `{source_table}` (skipped duplicate cleanly)."
        )
        return True, msg

    # If still invalid, remove the newly spawned duplicate quarantine row if any and report failure
    if after_q_count > before_q_count:
        latest_id = conn.execute("SELECT MAX(quarantine_id) FROM quarantine").fetchone()[0]
        latest_reason = conn.execute(
            "SELECT reason FROM quarantine WHERE quarantine_id = ?", (latest_id,)
        ).fetchone()[0]
        conn.execute("DELETE FROM quarantine WHERE quarantine_id = ?", (latest_id,))
        conn.commit()
        conn.close()
        return False, f"Replay rejected: {latest_reason}"

    conn.close()
    return False, "Replay rejected: record still fails validation rules."


def simulate_dirty_feed(db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Push a fresh live messy batch including renamed ERP columns, duplicate webhook, overcharge, and corrupt row."""
    init_db(db_path)
    conn = get_connection(db_path)
    stamp = datetime.now(timezone.utc).strftime("%H%M%S")

    # ERP batch with RENAMED columns (handled cleanly by ERP_COLUMN_ALIASES)
    renamed_erp_rows = [
        {
            "order_ref": f"ORD-LIVE-{stamp}-1",
            "client": "Meridian MedTech",
            "tier": "Enterprise",
            "carrier_name": "DHL Express",
            "promised_delivery": "12/26/2026",
            "value_usd": "6200.00",
            "contract_amount": "580.00",
            "status": "Active",
        },
        {
            "order_ref": f"ORD-LIVE-{stamp}-BAD",
            "client": "Bad Feed Corp",
            "tier": "Standard",
            "carrier_name": "",  # Missing carrier -> quarantined
            "promised_delivery": "2026-12-28",
            "value_usd": "1200.00",
            "contract_amount": "140.00",
            "status": "Active",
        },
    ]

    live_events = [
        {
            "event_id": f"EVT-LIVE-{stamp}-1",
            "order_id": f"ORD-LIVE-{stamp}-1",
            "carrier": "DHL Express",
            "status": "Delivered",
            "event_time": "2026-12-29T18:30:00Z",  # 3+ days late SLA breach!
            "location": "Newark, NJ",
        },
        # Duplicate webhook with same event_id
        {
            "event_id": f"EVT-LIVE-{stamp}-1",
            "order_id": f"ORD-LIVE-{stamp}-1",
            "carrier": "DHL Express",
            "status": "Delivered",
            "event_time": "2026-12-29T18:30:00Z",
            "location": "Newark, NJ",
        },
    ]

    live_invoices = [
        {
            "inv_id": f"INV-LIVE-{stamp}-1",
            "order_ref": f"ORD-LIVE-{stamp}-1",
            "carrier_name": "DHL Express",
            "billed_date": "2026-12-30",
            "charge_amount": "€950.00",  # ~$1,026 USD vs $580 contracted -> overcharge!
            "currency": "EUR",
            "refund_claim": "446.00",
        }
    ]

    stats = {
        "source_batch": f"live_dirty_feed_{stamp}",
        "orders_inserted": 0,
        "orders_skipped_dup": 0,
        "events_inserted": 0,
        "events_skipped_dup": 0,
        "invoices_inserted": 0,
        "invoices_skipped_dup": 0,
        "quarantined": 0,
    }

    for r in renamed_erp_rows:
        res = _validate_and_insert_order(conn, r, f"live_erp_renamed_{stamp}.csv")
        stats["orders_inserted" if res == "inserted" else "orders_skipped_dup" if res == "duplicate" else "quarantined"] += 1

    for e in live_events:
        res = _validate_and_insert_event(conn, e, f"live_webhooks_{stamp}.json")
        stats["events_inserted" if res == "inserted" else "events_skipped_dup" if res == "duplicate" else "quarantined"] += 1

    for inv in live_invoices:
        res = _validate_and_insert_invoice(conn, inv, f"live_invoices_{stamp}.csv")
        stats["invoices_inserted" if res == "inserted" else "invoices_skipped_dup" if res == "duplicate" else "quarantined"] += 1

    conn.execute(
        """
        INSERT INTO ingestion_runs (
            source_batch, orders_inserted, orders_skipped_dup,
            events_inserted, events_skipped_dup,
            invoices_inserted, invoices_skipped_dup, quarantined, ran_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            stats["source_batch"],
            stats["orders_inserted"],
            stats["orders_skipped_dup"],
            stats["events_inserted"],
            stats["events_skipped_dup"],
            stats["invoices_inserted"],
            stats["invoices_skipped_dup"],
            stats["quarantined"],
            _now_iso(),
        ),
    )
    conn.execute(
        """
        INSERT INTO audit_log (exception_id, action, actor, notes, created_at)
        VALUES (NULL, 'DIRTY_FEED_SIMULATED', 'ops_user', ?, ?)
        """,
        (f"Simulated dirty batch {stamp} with renamed ERP columns (order_ref, promised_delivery, carrier_name).", _now_iso()),
    )
    conn.commit()
    conn.close()
    return stats


if __name__ == "__main__":
    print(json.dumps(run_ingestion(), indent=2))
