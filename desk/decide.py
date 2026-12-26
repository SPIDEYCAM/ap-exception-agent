"""Record a person's decision. The model never calls this."""

from decimal import Decimal

from desk import db, rules

SECOND_APPROVER = Decimal(5000)  # P17


def decide(conn, invoice_id, decision, who, note, seen):
    """Save approve, reject or escalate, or raise ValueError saying why not.

    `seen` is the rules.Result the person was looking at. The invoice is checked again first, so
    nobody approves something that changed since the page was loaded.
    """
    who, note = who.strip(), note.strip()
    if not who:
        raise ValueError("Enter your name first.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        now = rules.check(conn, invoice_id)
        if now != seen:
            raise ValueError("Something changed since you opened this. Look again, then decide.")
        if decision == "approve":
            if db.tidy(who) == db.tidy(invoice["uploaded_by"]):
                raise ValueError("The person who uploaded an invoice cannot approve it (P16).")
            if db.amount(invoice["total"]) >= SECOND_APPROVER:
                # shortcut: refused outright, until decisions can hold a first of two approvals
                raise ValueError("$5,000 or more needs a second approver (P17). Not built yet, "
                                 "so escalate it.")
        if (decision != "approve" or now.outcome != "matched") and not note:
            raise ValueError("Write a short reason.")
        if conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND decision <> 'escalate'",
                        (invoice_id,)).fetchone():
            raise ValueError("Someone has already decided this invoice.")
        db.insert(conn, "decisions", invoice_id=invoice_id, decision=decision, decided_by=who,
                  note=note)
