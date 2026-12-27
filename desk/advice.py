"""The saved recommendation for an invoice. Saving one changes nothing else and decides nothing."""

import hashlib
import json
from decimal import Decimal

from desk import correct, db, evidence, rules

RUN = "recommendations"  # one numbered list per invoice in agent_steps


def basis(conn, invoice_id):
    """A fingerprint of what the recommendation was based on."""
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    shown = [tuple(invoice), rules.check(conn, invoice_id),
             [tuple(row) for row in evidence.files(conn, invoice_id).values()],
             [tuple(row) for row in conn.execute(
                 "SELECT d.id, d.invoice_id, d.decision FROM decisions d JOIN invoices i "
                 "ON i.id = d.invoice_id WHERE i.vendor_id = ? AND d.decision <> 'escalate' "
                 "AND d.invoice_id <> ? ORDER BY d.id", (invoice["vendor_id"], invoice_id))]]
    if fixed := correct.history(conn, invoice):  # also one that changes no check, so no approval outlives it
        shown.append([row["id"] for row in fixed])
    return hashlib.sha256(repr(shown).encode()).hexdigest()


def save(conn, invoice_id, answer, by=None, model=None):
    """Keep what a person may see. `by` names an outside provider. The caller commits."""
    kept = {key: answer[key] for key in (
        "action", "amount", "missing", "reason", "order", "quotes", "claims")}
    kept |= {"facts": basis(conn, invoice_id), "refused": answer.get("refused", False),
             "by_records": answer.get("by_records", False), "by": by,
             "model": model, "read": answer.get("read")}
    number = conn.execute("SELECT count(*) FROM agent_steps WHERE invoice_id = ? AND run_id = ?",
                          (invoice_id, RUN)).fetchone()[0]
    db.insert(conn, "agent_steps", invoice_id=invoice_id, run_id=RUN, step=number,
              kind="recommendation", content=json.dumps(kept, default=str))


def latest(conn, invoice_id):
    """The newest recommendation, or None if there is none or the records or files changed since.

    `ticks` names each claim, so a tick made for one recommendation cannot count for another.
    `stopped` means the model never finished, so it is worth asking again.
    """
    row = conn.execute("SELECT step, content FROM agent_steps WHERE invoice_id = ? AND run_id = ? "
                       "ORDER BY step DESC LIMIT 1", (invoice_id, RUN)).fetchone()
    if row is None:
        return None
    found = json.loads(row["content"])
    if found["facts"] != basis(conn, invoice_id):
        return None
    amount = found["amount"]
    return found | {"amount": None if amount is None else Decimal(amount),
                    "stopped": found["refused"] and found["reason"].startswith("Stopped:"),
                    "ticks": [f"{row['step']}:{n}" for n in range(len(found["claims"]))]}
