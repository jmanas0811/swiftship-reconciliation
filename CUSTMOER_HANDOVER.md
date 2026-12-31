# SwiftShip Logistics — Operations Handover

**Prepared for:** VP of Operations, SwiftShip Logistics  
**Live Dashboard:** https://swiftship-reconciliation-rh5v8ndlsb9p9s3gthyv4c.streamlit.app/

## 1. Where the Money Is Going
Right now, SwiftShip's order list, carrier tracking updates, and billing ledger do not automatically check each other. Because of that gap, our December batch shows **$23393.11 at risk across 58 active orders** (in line with your estimated $18,000 monthly loss).

Here is the breakdown calculated directly from your records:

| Problem Type | Count | Money at Risk |
| --- | --- | --- |
| Late deliveries (SLA breaches) | 16 orders (28.1%) | $11,816.43 |
| Billing overcharges (rate errors, duplicates, cancelled orders) | 16 invoices | $7,958.28 |
| Missing or conflicting records | 7 records | $1,908.40 |
| Shipments stuck >48 hours with no update | 5 shipments | $1,710.00 |
| **Total** | **44 issues** | **$23,393.11** |

- **Enterprise vs. Standard late deliveries:** 13 of the 16 late orders are **Enterprise** accounts totaling **10,551.90**,while3are**Standard**accountstotaling**334.53**. Fixing Enterprise delays is the fastest way to protect revenue and customer trust.
- **Exposure by carrier:** **DHL Express** (9,658.73across20issues)and**XPOLogistics**(7,074.60 across 12 issues) account for over three-quarters of the total loss, followed by **BlueDart B2B** (5,025.25across11issues)and**FedExFreight**(258.53 for 1 issue).

### Top 3 Fixes Ranked by Value
1. **Prevent Enterprise late deliveries ($10,886.43):** Trigger an alert 24 hours before a shipment misses its promised window so ops can follow up or reroute with the carrier before penalties apply.
2. **Stop overpayments before bills are paid ($7,512.28):** Hold any invoice that is more than 3% (or $25) above the agreed price, bills the same order twice, or charges for a cancelled order.
3. **Catch missing or mismatched orders at intake ($1,908.40):** Require every tracking update and invoice to match a valid order number before it moves forward, and review mismatches daily.

## 2. Day 1 and the Next 30 Days

**What works today (Day 1):**
- Cleans up messy order, tracking, and billing files automatically (different date formats and currencies are standardized to USD).
- Running the same file twice never creates duplicate records.
- Unreadable rows are safely parked in a **Quarantine** list with the exact reason why they failed—currently **8 pending records**—instead of being silently dropped.
- One-screen live dashboard showing money at risk, filters by carrier/tier/issue type, side-by-side record checks, and action buttons (**Approve Dispute**, **Mark Resolved**, **Escalate**) saved to an audit log.
- Ready-to-send carrier dispute and customer update emails where every order number, invoice number, and dollar figure is checked against the database.

**What needs SwiftShip's IT or ERP access (Weeks 2–4):**
- **Week 2 — Automated order pull:** Connect directly to your order system so exports run automatically each morning instead of manual file uploads.
- **Week 3 — Live carrier tracking:** Connect live carrier feeds (starting with DHL Express and XPO Logistics) and turn on automatic 48-hour stalled-shipment alerts.
- **Week 4 — Automated billing hold:** Link flagged invoices to your finance approval step so overcharges are paused before payment goes out.

## 3. Operations Runbook (What Your Team Does Day-to-Day)

**If a carrier tracking feed stops sending updates:**
1. Download the carrier's backup daily CSV file from their portal.
2. Drop it into the team upload folder and click **Re-run Pipeline** on the dashboard.
3. Once the live feed comes back, click **Re-run Pipeline** again—repeated updates are skipped automatically, so nothing gets double-counted.

**If quarantined (unreadable) records start piling up:**
1. Spend 10 minutes each morning in the **Quarantine & Replay** tab.
2. Read the exact failure reason on each row (for example: missing carrier name, unreadable date, or invalid/negative bill amount).
3. Fix the incorrect value right in the editor and click **Replay into Pipeline** so the record moves cleanly into the dashboard and updates the totals.

## 4. 30-Day KPIs (How We Prove the Money Is Coming Back)
- **Overall SLA breach rate:** Reduce from **28.1%** to **under 12%** (cutting Enterprise breaches from 13 to fewer than 4 per month).
- **Overcharges caught before payout:** Catch **100%** of flagged rate overcharges, duplicate bills, and cancelled-order charges (**$7,512.28** baseline) before payment leaves the account.
- **Quarantine backlog:** Keep unreadable records pending at the end of each business day **under 5** (down from 8 today).
- **Carrier dispute turnaround:** Submit disputes within 2 business days and recover carrier credits within **15 business days**.
- **Stalled shipments (>48h silent):** Follow up on **100%** of flagged shipments the same business day.


