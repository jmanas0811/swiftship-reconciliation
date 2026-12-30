"""Streamlit live dashboard for SwiftShip Logistics reconciliation.

Zero login, zero external API keys required. Auto-bootstraps seed data + SQLite DB on first run.
"""
import json
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from config import DB_PATH
from db import get_connection, init_db
from diagnose import generate_emails, generate_top_3_diagnoses, verify_grounding
from generate_seed_data import generate_seed_data
from ingest import replay_quarantined_record, run_ingestion, simulate_dirty_feed
from reconcile import get_reconciliation_summary, run_reconciliation

st.set_page_config(
    page_title="SwiftShip Logistics — Revenue Reconciliation",
    page_icon="📦",
    layout="wide",
)


def bootstrap_if_needed() -> None:
    init_db()
    conn = get_connection()
    order_count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    conn.close()
    if order_count == 0:
        generate_seed_data()
        run_ingestion()
        run_reconciliation()


def log_action(exception_id: str, action: str, new_status: str, notes: str = "") -> None:
    conn = get_connection()
    now_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "UPDATE exceptions SET resolution_status = ?, updated_at = ? WHERE exception_id = ?",
        (new_status, now_ts, exception_id),
    )
    conn.execute(
        "INSERT INTO audit_log (exception_id, action, actor, notes, created_at) VALUES (?, ?, 'ops_manager', ?, ?)",
        (exception_id, action, notes, now_ts),
    )
    conn.commit()
    conn.close()


bootstrap_if_needed()

# Header & live pipeline controls
hdr_left, hdr_right = st.columns([3, 1.3])
with hdr_left:
    st.title("SwiftShip Logistics — Reconciliation Dashboard")
    st.caption(
        "Unified view across ERP Orders, Carrier Tracking Webhooks, and Billing Invoices. "
        "All dollar figures are calculated strictly in SQL/Python."
    )
with hdr_right:
    st.write("")
    c_btn1, c_btn2 = st.columns(2)
    with c_btn1:
        if st.button("Simulate Dirty Feed", type="primary", use_container_width=True):
            stats = simulate_dirty_feed()
            run_reconciliation()
            st.toast(
                f"Dirty feed ingested: +{stats['orders_inserted']} order (renamed cols), "
                f"{stats['events_skipped_dup']} dup webhook skipped, {stats['quarantined']} quarantined."
            )
            st.rerun()
    with c_btn2:
        if st.button("Re-run Pipeline", use_container_width=True):
            stats = run_ingestion(source_batch="manual_rerun")
            run_reconciliation()
            st.toast(
                f"Idempotent rerun complete: {stats['orders_skipped_dup']} dup orders, "
                f"{stats['events_skipped_dup']} dup events skipped."
            )
            st.rerun()

summary = get_reconciliation_summary()

# KPI Strip (Must-have)
k1, k2, k3, k4 = st.columns(4)
k1.metric("Total $ at Risk", f"${summary['total_at_risk_usd']:,.2f}")
k2.metric(
    "SLA Breach Rate",
    f"{summary['sla_breach_rate_pct']:.1f}%",
    f"{summary['sla_breach_count']} / {summary['active_orders_total']} active orders",
    delta_color="inverse",
)
k3.metric("Overcharges Found", f"${summary['overcharges_usd']:,.2f}")
k4.metric("Quarantined Records", f"{summary['quarantined_pending']}", "Pending ops replay", delta_color="off")

st.divider()

# Load exceptions for filtering
conn = get_connection()
exc_df = pd.read_sql_query("SELECT * FROM exceptions ORDER BY dollar_impact_usd DESC", conn)
quarantine_df = pd.read_sql_query(
    "SELECT * FROM quarantine ORDER BY CASE WHEN status = 'PENDING' THEN 0 ELSE 1 END, quarantine_id DESC",
    conn,
)
audit_df = pd.read_sql_query("SELECT * FROM audit_log ORDER BY log_id DESC LIMIT 50", conn)
conn.close()

# Charts + Ranked Top 3 Fixes
ch1, ch2, ch3 = st.columns([1.2, 1.2, 1.4])
with ch1:
    st.subheader("$ at Risk by Exception Type")
    if summary["by_exception_type"]:
        type_df = pd.DataFrame(summary["by_exception_type"]).set_index("exception_type")
        st.bar_chart(type_df["total_usd"])
with ch2:
    st.subheader("$ at Risk by Carrier")
    if summary["by_carrier"]:
        car_df = pd.DataFrame(summary["by_carrier"]).set_index("carrier")
        st.bar_chart(car_df["total_usd"])
with ch3:
    st.subheader("Top 3 Fixes Ranked by Value")
    for fix in summary["top_3_fixes"]:
        st.markdown(
            f"**#{fix['rank']} — {fix['exception_type']}: ${fix['recoverable_usd']:,.2f}** "
            f"({fix['exception_count']} cases)  \n{fix['fix']}"
        )

# Main Tabs (Single-screen primary view + Quarantine/Diagnosis/Audit)
tab_exc, tab_diag, tab_quar, tab_audit = st.tabs(
    [
        f"Exceptions & Side-by-Side ({len(exc_df)})",
        "Top 3 Diagnosis & Emails",
        f"Quarantine & Replay ({summary['quarantined_pending']} pending)",
        f"Audit Log ({len(audit_df)})",
    ]
)

with tab_exc:
    f1, f2, f3 = st.columns(3)
    carriers = sorted(exc_df["carrier"].dropna().unique().tolist()) if not exc_df.empty else []
    tiers = sorted(exc_df["customer_tier"].dropna().unique().tolist()) if not exc_df.empty else []
    exc_types = sorted(exc_df["exception_type"].dropna().unique().tolist()) if not exc_df.empty else []

    sel_carriers = f1.multiselect("Filter by Carrier", carriers, default=carriers)
    sel_tiers = f2.multiselect("Filter by Tier", tiers, default=tiers)
    sel_types = f3.multiselect("Filter by Exception Type", exc_types, default=exc_types)

    filtered = exc_df[
        exc_df["carrier"].isin(sel_carriers)
        & exc_df["customer_tier"].isin(sel_tiers)
        & exc_df["exception_type"].isin(sel_types)
    ].copy()

    st.caption(
        f"Showing {len(filtered)} exceptions totaling **${filtered['dollar_impact_usd'].sum():,.2f}**"
        if not filtered.empty
        else "No exceptions match current filters."
    )

    if not filtered.empty:
        display_cols = [
            "exception_id",
            "order_id",
            "carrier",
            "customer_tier",
            "exception_type",
            "severity",
            "dollar_impact_usd",
            "resolution_status",
            "summary",
        ]
        st.dataframe(
            filtered[display_cols],
            use_container_width=True,
            hide_index=True,
            column_config={
                "dollar_impact_usd": st.column_config.NumberColumn("$ Impact", format="$%.2f"),
            },
        )

        st.subheader("Side-by-Side Record Inspector")
        selected_id = st.selectbox(
            "Select an exception to inspect ERP, Tracking, and Invoice records side by side",
            options=filtered["exception_id"].tolist(),
            format_func=lambda eid: (
                f"{eid} | {filtered.loc[filtered['exception_id'] == eid, 'order_id'].values[0]} | "
                f"{filtered.loc[filtered['exception_id'] == eid, 'exception_type'].values[0]} | "
                f"${filtered.loc[filtered['exception_id'] == eid, 'dollar_impact_usd'].values[0]:,.2f}"
            ),
        )

        sel_row = filtered[filtered["exception_id"] == selected_id].iloc[0]
        sel_order_id = sel_row["order_id"]

        # Action buttons saved to Audit Log (Stretch)
        ac1, ac2, ac3, ac4 = st.columns([1.2, 1.2, 1.2, 2.4])
        if ac1.button("Approve Dispute", key=f"disp_{selected_id}", use_container_width=True):
            log_action(selected_id, "APPROVE_DISPUTE", "DISPUTE_APPROVED", f"Dispute approved for {sel_order_id} (${sel_row['dollar_impact_usd']:,.2f})")
            st.toast(f"Dispute approved for {selected_id}")
            st.rerun()
        if ac2.button("Mark Resolved", key=f"res_{selected_id}", use_container_width=True):
            log_action(selected_id, "MARK_RESOLVED", "RESOLVED", f"Marked resolved for {sel_order_id}")
            st.toast(f"Marked {selected_id} resolved")
            st.rerun()
        if ac3.button("Escalate", key=f"esc_{selected_id}", use_container_width=True):
            log_action(selected_id, "ESCALATE", "ESCALATED", f"Escalated {sel_order_id} to carrier ops lead")
            st.toast(f"Escalated {selected_id}")
            st.rerun()
        ac4.info(f"Current status: **{sel_row['resolution_status']}** | Impact: **${sel_row['dollar_impact_usd']:,.2f}**")

        # Pull 3 system records side by side
        conn = get_connection()
        erp_rec = conn.execute("SELECT * FROM orders WHERE order_id = ?", (sel_order_id,)).fetchone()
        trk_recs = conn.execute(
            "SELECT event_id, status, event_time, location, carrier FROM tracking_events WHERE order_id = ? ORDER BY event_time ASC",
            (sel_order_id,),
        ).fetchall()
        inv_recs = conn.execute(
            "SELECT invoice_id, carrier, invoice_date, billed_amount_raw, currency, billed_amount_usd, refund_claim_usd FROM invoices WHERE order_id = ?",
            (sel_order_id,),
        ).fetchall()
        conn.close()

        col_erp, col_trk, col_inv = st.columns(3)
        with col_erp:
            st.markdown("#### 1. ERP Order Record")
            if erp_rec:
                st.json(dict(erp_rec))
            else:
                st.warning(f"No ERP order found for `{sel_order_id}` (Orphan record).")
        with col_trk:
            st.markdown("#### 2. Carrier Tracking Events")
            if trk_recs:
                st.dataframe(pd.DataFrame([dict(r) for r in trk_recs]), use_container_width=True, hide_index=True)
            else:
                st.warning(f"No tracking events found for `{sel_order_id}`.")
        with col_inv:
            st.markdown("#### 3. Billing & Invoice Ledger")
            if inv_recs:
                st.dataframe(pd.DataFrame([dict(r) for r in inv_recs]), use_container_width=True, hide_index=True)
            else:
                st.warning(f"No invoices found for `{sel_order_id}`.")

with tab_diag:
    st.subheader("Plain-English Root Cause — Top 3 Exceptions")
    diags = generate_top_3_diagnoses()
    emails = generate_emails()

    combined_text = (
        "\n".join(d["root_cause"] for d in diags)
        + "\n"
        + emails["carrier_dispute_email"]["body"]
        + "\n"
        + emails["customer_update_email"]["body"]
    )
    ok, mismatches = verify_grounding(combined_text)
    if ok:
        st.success("Code Grounding Check PASSED: every Order ID, Invoice ID, and dollar figure matches SQLite DB.")
    else:
        st.error(f"Code Grounding Check FAILED: {mismatches}")

    for idx, d in enumerate(diags, start=1):
        with st.container(border=True):
            st.markdown(f"**#{idx} — {d['exception_type']} | {d['order_id']} | ${d['dollar_impact_usd']:,.2f}**")
            st.write(d["root_cause"])

    st.subheader("Ready-to-Send Emails")
    e1, e2 = st.columns(2)
    with e1:
        ce = emails["carrier_dispute_email"]
        st.markdown("#### Carrier Dispute Notice")
        st.text_input("To (Carrier)", value=ce["to"], disabled=True, key="to_car")
        st.text_input("Subject (Carrier)", value=ce["subject"], disabled=True, key="sub_car")
        st.text_area("Body (Carrier)", value=ce["body"], height=280, key="body_car")
    with e2:
        ue = emails["customer_update_email"]
        st.markdown("#### Customer Update")
        st.text_input("To (Customer)", value=ue["to"], disabled=True, key="to_cust")
        st.text_input("Subject (Customer)", value=ue["subject"], disabled=True, key="sub_cust")
        st.text_area("Body (Customer)", value=ue["body"], height=280, key="body_cust")

with tab_quar:
    st.subheader("Quarantine Table & Live Replay")
    if quarantine_df.empty:
        st.info("No quarantined records.")
    else:
        st.dataframe(
            quarantine_df[["quarantine_id", "source_table", "source_file", "status", "reason", "created_at"]],
            use_container_width=True,
            hide_index=True,
        )

        pending_q = quarantine_df[quarantine_df["status"] == "PENDING"]
        if not pending_q.empty:
            st.markdown("#### Fix & Replay a Quarantined Record")
            sel_qid = st.selectbox(
                "Choose a pending quarantined record",
                options=pending_q["quarantine_id"].tolist(),
                format_func=lambda qid: (
                    f"#{qid} ({pending_q.loc[pending_q['quarantine_id'] == qid, 'source_table'].values[0]}) — "
                    f"{pending_q.loc[pending_q['quarantine_id'] == qid, 'reason'].values[0]}"
                ),
            )
            q_rec = pending_q[pending_q["quarantine_id"] == sel_qid].iloc[0]
            edited_json = st.text_area(
                "Edit JSON payload to fix the fault, then click Replay into Pipeline",
                value=json.dumps(json.loads(q_rec["raw_payload"]), indent=2),
                height=200,
                key=f"q_edit_{sel_qid}",
            )
            if st.button("Replay into Pipeline", type="primary"):
                try:
                    corrected = json.loads(edited_json)
                    success, msg = replay_quarantined_record(int(sel_qid), corrected)
                    if success:
                        run_reconciliation()
                        st.success(msg)
                        st.rerun()
                    else:
                        st.error(msg)
                except json.JSONDecodeError as exc:
                    st.error(f"Invalid JSON: {exc}")

with tab_audit:
    st.subheader("Operations Audit Log")
    if audit_df.empty:
        st.info("No actions logged yet. Click Approve Dispute, Mark Resolved, Escalate, or Replay Quarantine to log actions.")
    else:
        st.dataframe(audit_df, use_container_width=True, hide_index=True)
