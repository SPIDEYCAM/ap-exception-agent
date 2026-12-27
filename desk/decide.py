"""Record a person's decision. The model never calls this."""

from decimal import Decimal

from desk import advice, db, rules

SECOND_APPROVER = Decimal(5000)  # P17


def decide(conn, invoice_id, decision, who, note, seen, advised=None, ticks=(),
           still=None):
    """Save approve, reject or escalate, or raise ValueError saying why not.

    `seen` is the rules.Result the person was looking at. The invoice is checked again first, so
    nobody approves something that changed since the page was loaded.

    `advised` is the recommendation they were looking at (advice.latest). Approving one that says
    to pay follows it: for its amount, and only once every sentence it rests on is in `ticks`.

    `still` is called once nothing else can write, and says whether the whole page is unchanged.
    """
    who, note = who.strip(), note.strip()
    if not who:
        raise ValueError("Enter your name first.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        now, amount = rules.check(conn, invoice_id), None
        if (now != seen or advice.latest(conn, invoice_id) != advised
                or still is not None and not still()):
            raise ValueError("Something changed since you opened this. Look again, then decide.")
        if decision == "approve":
            if db.tidy(who) == db.tidy(invoice["uploaded_by"]):
                raise ValueError("The person who uploaded an invoice cannot approve it (P16).")
            if db.amount(invoice["total"]) >= SECOND_APPROVER:
                # shortcut: refused outright, until decisions can hold a first of two approvals
                raise ValueError("$5,000 or more needs a second approver (P17). Not built yet, "
                                 "so escalate it.")
            amount = invoice["total"]
            if advised and advised["amount"] is not None:
                if not set(advised["ticks"]) <= set(ticks):
                    raise ValueError("Read each file the advice rests on, then tick that it says so. "
                                     "If it does not, reject the invoice or pass it on.")
                amount = advised["amount"]
                note = " ".join([note, *(f"[Confirmed: {c['says']}, file {c['file']}]"
                                         for c in advised["claims"])]).strip()
        if (decision != "approve" or now.outcome != "matched") and not note:
            raise ValueError("Write a short reason.")
        if conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND decision <> 'escalate'",
                        (invoice_id,)).fetchone():
            raise ValueError("Someone has already decided this invoice.")
        db.insert(conn, "decisions", invoice_id=invoice_id, decision=decision, decided_by=who,
                  note=note, amount=amount)
