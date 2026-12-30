# SwiftShip Logistics — Forward Deployed Engineer Reconciliation Pipeline

Connects three disconnected logistics systems (**ERP order exports**, **carrier tracking webhooks**, and **billing/invoice ledgers**), quarantines malformed data safely, calculates exact dollar exposure in Python/SQL, and surfaces everything in a live, no-login Streamlit dashboard.

## Architecture

1. **`generate_seed_data.py`** — Deterministic (`seed=42`) messy dataset generator producing:
   - `data/erp_orders.csv` (60 valid orders + duplicates + mixed date formats + missing carrier / corrupt date / missing ID rows)
   - `data/carrier_tracking.json` (200+ out-of-order events + duplicate `event_id`s + orphan orders + stalled >48h shipments + contradictory status events + corrupt rows)
   - `data/billing_invoices.csv` (60+ invoices + mixed currencies `USD/EUR/GBP/CAD` + duplicate invoices + rate overcharges + cancelled orders billed + orphan invoices + corrupt rows)
2. **`ingest.py`** — Idempotent ingestion pipeline with:
   - Column alias normalization (`order_ref` -> `order_id`, `promised_delivery` -> `promised_date`, `carrier_name` -> `carrier`, etc.)
   - Multi-format date parsing & static FX conversion to USD
   - Deterministic `quarantine` table with exact failure reasons (nothing is silently dropped)
   - `INSERT OR IGNORE` on natural keys (`order_id`, `event_id`, `invoice_id`) so re-running never duplicates records
   - `replay_quarantined_record()` for live UI edits & replay
   - `simulate_dirty_feed()` to inject a live messy batch with renamed ERP columns
3. **`reconcile.py`** — Fixed-rule reconciliation engine raising all 4 exception types (`SLA breach` flagging Enterprise vs Standard, `Billing overcharge`, `Stalled shipment`, `Orphan or conflict`), computing every dollar figure in SQL/Python and ranking the top 3 fixes by value.
4. **`diagnose.py`** — Plain-English root-cause generator for the top 3 exceptions, 2 ready-to-send emails (carrier dispute notice + customer update), and `verify_grounding()` to catch any mismatched ID or dollar figure against SQLite.
5. **`app.py`** — Single-screen Streamlit dashboard (zero login, zero API keys) with KPIs, filters, side-by-side ERP/tracking/invoice inspector, audit-log action buttons, quarantine replay editor, and dirty-feed simulator.

## Quickstart (Local)

```bash
pip install -r requirements.txt
python3 generate_seed_data.py
python3 ingest.py
python3 reconcile.py
python3 tests_verify.py
streamlit run app.py
```

Running `streamlit run app.py` on a fresh clone automatically generates the seed data, runs ingestion, and builds `swiftship.db`.

## Deploy Publicly (Streamlit Community Cloud)

1. Push this folder to a **public GitHub repository**.
2. Go to [share.streamlit.io](https://share.streamlit.io/) -> **New app**.
3. Select your repo, branch (`main`), and main file path `app.py`.
4. Click **Deploy**. No secrets or API keys are required.
5. Open both the GitHub URL and Streamlit URL in an incognito window to verify they load without logging in.

## Live Debugging Cheat Sheet (Interview Prep)

To trace a broken record:
1. Check `quarantine` table in SQLite (or the **Quarantine & Replay** tab): `SELECT quarantine_id, source_table, reason, raw_payload FROM quarantine;`
2. Trace the validator in `ingest.py`: `_validate_and_insert_order()`, `_validate_and_insert_event()`, or `_validate_and_insert_invoice()`.
3. For an order that ingested cleanly but raised an exception, inspect `details_json` inside `exceptions` or use the **Side-by-Side Record Inspector** in `app.py`.
4. Edit and replay the fix via `replay_quarantined_record()` and re-run `run_reconciliation()`.

## Note on `CUSTOMER_HANDOVER.md`

Per the assignment rules, write `CUSTOMER_HANDOVER.md` yourself in plain English for SwiftShip's VP of Operations (1–2 pages) using the exact verified metrics output by `python3 tests_verify.py`.
