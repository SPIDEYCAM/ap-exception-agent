"""Record a person's decision. The model never calls this."""

from desk import advice, correct, country, db, rules


def first_approval(conn, invoice_id):
    """The approval waiting for a second one (P17), or None. It lapses if anything changed since,
    or if anyone passed the invoice on after it."""
    last = conn.execute("SELECT * FROM decisions WHERE invoice_id = ? ORDER BY id DESC LIMIT 1",
                        (invoice_id,)).fetchone()
    return last if last and last["basis"] and last["basis"] == advice.basis(conn, invoice_id) else None


def large(conn, invoice):
    """Whether it needs two people (P17). A total in another currency cannot be held to our limit."""
    place = country.of(conn)
    return invoice["currency"] != place.currency or db.amount(invoice["total"]) >= place.second


def decide(conn, invoice_id, decision, who, note, seen, advised=None, ticks=(),
           still=None):
    """Save approve, reject or escalate, or raise ValueError saying why not.

    `seen` is the rules.Result the person was looking at. The invoice is checked again first, so
    nobody approves something that changed since the page was loaded.

    `advised` is the recommendation they were looking at (advice.latest). Approving one that says
    to pay follows it: for its amount, and only once every sentence it rests on is in `ticks`.

    From the second approver limit of the country, the first approval is saved as passed on, so the invoice stays open. Another
    person approving the same amount, with nothing changed, makes it final.

    `still` is called once nothing else can write, and says whether the whole page is unchanged.
    """
    who, note, basis, order = who.strip(), note.strip().replace("\r\n", "\n"), None, None
    if not who:
        raise ValueError("Enter your name first.")
    if len(note) > 1000:
        raise ValueError("Keep the reason under 1,000 characters.")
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
            amount = invoice["total"]
            if advised and advised["amount"] is not None:
                if not set(advised["ticks"]) <= set(ticks):
                    raise ValueError("Read each file the advice rests on, then tick that it says so. "
                                     "If it does not, reject the invoice or pass it on.")
                amount = advised["amount"]
                if {"P6", "P7"} & {f.rule for f in now.findings}:
                    # Proven by code and confirmed by the ticks, so later bills on that order count this one.
                    real = rules.find_order(conn, advised["order"])
                    order = real and real["number"]
                note = " ".join([note, *(f"[Confirmed: {c['says']}, file {c['file']}]"
                                         for c in advised["claims"])]).strip()
            if correct.barred(conn, invoice, who):
                raise ValueError("You corrected a record of this supplier, so someone else must approve their bills (P22).")
        if (decision != "approve" or now.outcome != "matched") and not note:
            raise ValueError("Write a short reason.")
        if conn.execute("SELECT 1 FROM decisions WHERE invoice_id = ? AND decision <> 'escalate'",
                        (invoice_id,)).fetchone():
            raise ValueError("Someone has already decided this invoice.")
        if decision == "approve" and large(conn, invoice):
            first = first_approval(conn, invoice_id)
            if (first is None or db.amount(first["amount"]) != db.amount(amount)
                    or first["order_number"] != order):
                decision, basis = "escalate", advice.basis(conn, invoice_id)
            elif db.tidy(first["decided_by"]) == db.tidy(who):
                raise ValueError("You approved this already. A bill this large needs a second person (P17).")
        db.insert(conn, "decisions", invoice_id=invoice_id, decision=decision, decided_by=who,
                  note=note, amount=amount, basis=basis,
                  order_number=order)
