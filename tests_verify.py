"""End-to-end verification script for SwiftShip Logistics pipeline."""
import json
import py_compile
import tempfile
from pathlib import Path

from db import get_connection
from diagnose import generate_emails, generate_top_3_diagnoses, verify_grounding
from generate_seed_data import generate_seed_data
from ingest import replay_quarantined_record, run_ingestion, simulate_dirty_feed
from reconcile import run_reconciliation


def run_all_checks() -> None:
    base_dir = Path(__file__).resolve().parent

    # 1. Syntax-check all Python modules including app.py
    for fname in ["config.py", "db.py", "generate_seed_data.py", "ingest.py", "reconcile.py", "diagnose.py", "app.py"]:
        py_compile.compile(str(base_dir / fname), doraise=True)
    print("[PASS] All Python modules compile cleanly.")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        data_dir = tmp_dir / "data"
        db_path = tmp_dir / "test_swiftship.db"

        # 2. Seed dataset minimums
        seed_info = generate_seed_data(seed=42, output_dir=data_dir)
        assert seed_info["erp_rows_written"] >= 50
        assert seed_info["tracking_events_written"] >= 150
        assert seed_info["invoice_rows_written"] >= 50
        print(f"[PASS] Seed counts: {seed_info['erp_rows_written']} ERP rows, {seed_info['tracking_events_written']} tracking events, {seed_info['invoice_rows_written']} invoices.")

        # 3. Run ingestion TWICE -> verify idempotency
        run1 = run_ingestion(data_dir=data_dir, db_path=db_path, source_batch="run_1")
        conn = get_connection(db_path)
        counts_1 = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ["orders", "tracking_events", "invoices", "quarantine"]
        }
        conn.close()

        run2 = run_ingestion(data_dir=data_dir, db_path=db_path, source_batch="run_2")
        conn = get_connection(db_path)
        counts_2 = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ["orders", "tracking_events", "invoices", "quarantine"]
        }
        conn.close()

        assert counts_1 == counts_2, f"Idempotency failed: {counts_1} vs {counts_2}"
        assert run2["orders_inserted"] == 0 and run2["events_inserted"] == 0 and run2["invoices_inserted"] == 0
        assert counts_1["quarantine"] >= 6
        print(f"[PASS] Idempotent ingestion verified. Counts unchanged on 2nd run: {counts_1}")

        # 4. Reconciliation covers all 4 exception types
        summary = run_reconciliation(db_path=db_path)
        exc_types = {r["exception_type"] for r in summary["by_exception_type"]}
        expected = {"SLA breach", "Billing overcharge", "Stalled shipment", "Orphan or conflict"}
        assert expected.issubset(exc_types), f"Missing exception types: {expected - exc_types}"
        print(f"[PASS] All 4 exception types raised. Total $ at risk: ${summary['total_at_risk_usd']:,.2f}")

        # 5. Diagnosis + email grounding check passes, and catches a deliberate fake number
        diags = generate_top_3_diagnoses(db_path=db_path)
        emails = generate_emails(db_path=db_path)
        full_text = (
            "\n".join(d["root_cause"] for d in diags)
            + "\n"
            + emails["carrier_dispute_email"]["body"]
            + "\n"
            + emails["customer_update_email"]["body"]
        )
        ok, issues = verify_grounding(full_text, db_path=db_path)
        assert ok, f"Grounding check failed unexpectedly: {issues}"
        fake_ok, fake_issues = verify_grounding(full_text + " Also refund $99,999.99 for ORD-FAKE-1.", db_path=db_path)
        assert not fake_ok and len(fake_issues) == 2
        print("[PASS] Grounding check passed on DB-generated outputs and caught mutated ID/amount.")

        # 6. Quarantine replay works
        conn = get_connection(db_path)
        qrow = conn.execute("SELECT * FROM quarantine WHERE source_table = 'orders' LIMIT 1").fetchone()
        conn.close()
        fixed_payload = json.loads(qrow["raw_payload"])
        fixed_payload["order_id"] = "ORD-2026-FIXED"
        fixed_payload["carrier"] = "FedEx Freight"
        fixed_payload["promised_date"] = "2026-12-22"
        rep_ok, rep_msg = replay_quarantined_record(qrow["quarantine_id"], fixed_payload, db_path=db_path)
        assert rep_ok, f"Replay failed: {rep_msg}"
        print(f"[PASS] Quarantine replay succeeded: {rep_msg}")

        # 7. Simulate dirty feed (including renamed ERP columns)
        dirty_stats = simulate_dirty_feed(db_path=db_path)
        assert dirty_stats["orders_inserted"] == 1
        assert dirty_stats["events_skipped_dup"] == 1
        assert dirty_stats["quarantined"] >= 1
        print(f"[PASS] Simulate dirty feed verified: {dirty_stats}")

        print("\n=== VERIFIED SUMMARY FOR YOUR CUSTOMER_HANDOVER.md ===")
        print(json.dumps(summary, indent=2))
        print("\n=== TOP 3 DIAGNOSES ===")
        for d in diags:
            print("-", d["root_cause"])


if __name__ == "__main__":
    run_all_checks()
