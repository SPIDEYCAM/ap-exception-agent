"""Review screen. Run with: uv run streamlit run app.py"""

from pathlib import Path

import streamlit as st

from desk import db, demo, rules
from desk.decide import decide

DATABASE = Path("data/desk.db")
LABELS = {"escalate": ("🔴", "A person must decide"),
          "reject_duplicate": ("🟠", "Exact duplicate"),
          "investigate": ("🟡", "Needs investigation"),
          "matched": ("🟢", "Matches the order")}

st.set_page_config(page_title="AP Exception Desk", layout="wide")


def open_database():
    DATABASE.parent.mkdir(exist_ok=True)
    conn = db.connect(DATABASE)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM invoices").fetchone():
            demo.fill(conn)
    return conn


def table(conn, sql, *values):
    st.dataframe([dict(row) for row in conn.execute(sql, values)], hide_index=True)


conn = open_database()
invoices = conn.execute("""
    SELECT i.*, v.name AS vendor, d.decision AS final FROM invoices i
    JOIN vendors v ON v.id = i.vendor_id
    LEFT JOIN decisions d ON d.invoice_id = i.id AND d.decision <> 'escalate'
    ORDER BY i.id""").fetchall()
results = {row["id"]: rules.check(conn, row["id"]) for row in invoices}
by_id = {row["id"]: row for row in invoices}

st.title("AP Exception Desk")
st.caption("Demo data, all invented. Every check on this page is done by code.")

waiting = [row["id"] for row in invoices if row["final"] is None]
done = [row["id"] for row in invoices if row["final"] is not None]
with st.sidebar:
    show = st.radio("Show", [f"Waiting ({len(waiting)})", f"Decided ({len(done)})"])
    ids = waiting if show.startswith("Waiting") else done
    if not ids:
        st.info("Nothing here.")
        st.stop()
    chosen = st.radio("Invoice", ids, format_func=lambda i: " ".join(
        (LABELS[results[i].outcome][0], by_id[i]["number"], by_id[i]["vendor"])))

invoice, result = by_id[chosen], results[chosen]
icon, label = LABELS[result.outcome]
st.subheader(f"{icon} {label}")
left, middle, right = st.columns(3)
left.metric("Total", f"{db.amount(invoice['total']):,.2f} {invoice['currency']}")
middle.metric("Invoice date", invoice["date"])
right.metric("Order", invoice["po_number"] or "missing")

if result.findings:
    st.markdown("**What the checks found**")
    st.dataframe([{"Rule": f.rule, "Problem": f.message, "Item": f.item or "",
                   "Expected": "" if f.expected is None else str(f.expected),
                   "Found": str(f.actual)} for f in result.findings], hide_index=True)
for note in result.notes:
    st.info(note)

billed, ordered = st.columns(2)
with billed:
    st.markdown("**Billed on this invoice**")
    table(conn, "SELECT item, qty, unit, unit_price, amount FROM invoice_lines "
                "WHERE invoice_id = ?", chosen)
with ordered:
    st.markdown("**Ordered and received**")
    order = rules.find_order(conn, invoice["po_number"])
    table(conn, """
        SELECT p.item, p.qty AS ordered, p.unit, p.unit_price, group_concat(r.qty, ' + ') AS received
        FROM po_lines p JOIN purchase_orders o ON o.number = p.po_number AND o.vendor_id = ?
        LEFT JOIN receipts r ON r.po_number = p.po_number AND r.item = p.item
        WHERE p.po_number = ? GROUP BY p.item""", invoice["vendor_id"],
          order and order["number"])

if invoice["final"] is None:
    st.markdown("**Your decision**")
    who = st.text_input("Your name", key="who")
    note = st.text_input("Reason", key=f"note{chosen}")
    for column, decision in zip(st.columns(3), ("approve", "reject", "escalate"), strict=True):
        if column.button(decision.capitalize(), key=f"{decision}{chosen}", width="stretch"):
            try:
                decide(conn, chosen, decision, who, note, st.session_state["seen"])
            except ValueError as problem:
                st.error(str(problem))
            else:
                st.rerun()
    # What was on screen when a button is clicked, so decide() can spot a change since then.
    st.session_state["seen"] = result

st.markdown("**History**")
table(conn, "SELECT at, decision, decided_by, note FROM decisions WHERE invoice_id = ? ORDER BY id",
      chosen)
conn.close()
