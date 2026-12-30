"""SQLite schema and connection helpers for SwiftShip Logistics."""
import sqlite3
from pathlib import Path
from typing import Optional

from config import DB_PATH


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF;")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    conn = get_connection(db_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY,
            customer_name TEXT NOT NULL,
            customer_tier TEXT NOT NULL,
            carrier TEXT NOT NULL,
            promised_date TEXT NOT NULL,
            order_value_usd REAL NOT NULL,
            contracted_rate_usd REAL NOT NULL,
            order_status TEXT NOT NULL,
            raw_promised_date TEXT,
            source_file TEXT,
            ingested_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tracking_events (
            event_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            carrier TEXT,
            status TEXT NOT NULL,
            event_time TEXT NOT NULL,
            location TEXT,
            raw_event_time TEXT,
            source_file TEXT,
            ingested_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS invoices (
            invoice_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            carrier TEXT NOT NULL,
            invoice_date TEXT NOT NULL,
            billed_amount_raw TEXT,
            currency TEXT NOT NULL,
            billed_amount_usd REAL NOT NULL,
            refund_claim_usd REAL NOT NULL DEFAULT 0.0,
            source_file TEXT,
            ingested_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quarantine (
            quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_hash TEXT UNIQUE NOT NULL,
            source_table TEXT NOT NULL,
            source_file TEXT NOT NULL,
            reason TEXT NOT NULL,
            raw_payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            replayed_at TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS exceptions (
            exception_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            invoice_id TEXT,
            carrier TEXT NOT NULL,
            customer_tier TEXT NOT NULL,
            exception_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            dollar_impact_usd REAL NOT NULL,
            summary TEXT NOT NULL,
            details_json TEXT NOT NULL,
            resolution_status TEXT NOT NULL DEFAULT 'OPEN',
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            exception_id TEXT,
            action TEXT NOT NULL,
            actor TEXT NOT NULL,
            notes TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ingestion_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_batch TEXT NOT NULL,
            orders_inserted INTEGER NOT NULL DEFAULT 0,
            orders_skipped_dup INTEGER NOT NULL DEFAULT 0,
            events_inserted INTEGER NOT NULL DEFAULT 0,
            events_skipped_dup INTEGER NOT NULL DEFAULT 0,
            invoices_inserted INTEGER NOT NULL DEFAULT 0,
            invoices_skipped_dup INTEGER NOT NULL DEFAULT 0,
            quarantined INTEGER NOT NULL DEFAULT 0,
            ran_at TEXT NOT NULL
        );
        """
    )

    conn.commit()
    conn.close()
