"""The website. Run with: uv run uvicorn web.app:app --port 8600"""

import base64
import csv
import hashlib
import io
import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from contextvars import ContextVar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.convertors import IntegerConvertor, register_url_convertor
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import HTTPConnection
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from desk import (
    advice,
    agent,
    correct,
    country,
    db,
    demo,
    guard,
    load,
    model,
    pdf,
    people,
    rules,
)
from desk.decide import decide, first_approval, large
from evals import cases

HERE = Path(__file__).parent
DATABASE = Path("data/web.db")
HOME = ContextVar("HOME", default=None)  # in web/demo.py, the books of this visitor instead
MAX_BODY = 1_000_000
MAX_LINES, MAX_FILES = 40, 30

# Rule -> (heading in the queue, sentence on the case page). The first rule here that fired leads.
WHY = {
    "P1": ("Bank details changed", "The bank details are not the ones we have on file."),
    "P1 unknown": ("Bank details not on file", "We have no bank account on file for this supplier, so the one on the bill could not be checked."),
    "P2": ("Sent twice", "This exact invoice is already here."),
    "P20": ("Sent twice", "Almost the same number and the same total as another invoice."),
    "P5": ("Does not add up", "It is in another currency."),
    "P4": ("Does not add up", "The amounts on the invoice do not add up."),
    "P18": ("Does not add up", "The tax is higher than any normal rate."),
    "P9": ("Does not add up", "It is billed in a different unit from the order."),
    "P6": ("Order number missing or wrong", "We cannot tell which order this is for."),
    "P6 unknown": ("Order number missing or wrong", "We have no order with this number."),
    "P7": ("Order number missing or wrong", "The order number belongs to another supplier."),
    "P8": ("Not on the order", "It bills something we did not order."),
    "P3": ("Looks like a repeat", "It looks like a bill we already have."),
    "P19": ("Looks like a repeat", "An earlier bill may already cover the same goods."),
    "P11": ("Billed for more than arrived", "It bills for more than arrived."),
    "P11 unknown": ("No delivery recorded", "No delivery is recorded for some of these goods."),
    "P12": ("Billed for more than arrived", "It bills for more than we ordered."),
    "P14": ("Credit too large", "The credit is larger than what was billed."),
    "P10": ("Price differs from the order", "The price is not the one on the order."),
    "P13": ("Shipping differs from the order", "The shipping is more than the order allows."),
}
CLEAN = ("No differences found", "No check found a difference that matters.")
CHANNELS = {"contract": "Signed contract", "internal_email": "Our own staff",
            "warehouse_note": "Our warehouse", "supplier_email": "The supplier"}


def cash(value, currency):
    known = next((c for c in country.COUNTRIES.values() if c.currency == currency), None)
    return known.show(value) if known else f"{currency} {country.COUNTRIES['US'].show(value)[1:]}"


def count(value):
    return f"{Decimal(value).normalize():,f}"


def day(value):
    value = date.fromisoformat(value)
    return f"{value.day} {value:%b %Y}"


COOKIE, IDLE = "desk_session", 2 * 60 * 60
KEYS = {}  # session cookie -> [provider, key, last used]. In memory only, never in the database
PERSON = "desk_person"
PEOPLE = {}  # session cookie -> [name, last used]. In memory, so a restart signs everyone out
TRIES, WAIT = 5, 5 * 60
MISSES = {}  # name -> [wrong passwords, when the last one was]


def recent(store, token):
    """The entry for this cookie, or None. Drops every entry left unused for two hours.

    No timer runs, so an old one stays in memory, unusable, until the next call.
    """
    now = time.monotonic()
    for old in [t for t, entry in list(store.items()) if now - entry[-1] > IDLE]:
        store.pop(old, None)
    found = store.get(token)
    if found:
        found[-1] = now
    return found


def own_key(request):
    """This browser's (provider, key), or None."""
    found = recent(KEYS, request.cookies.get(COOKIE))
    return found and (found[0], found[1])


def online(request):
    """The provider this browser uses, without its key, or None for the model on this computer."""
    mine = own_key(request)
    return mine and {"id": mine[0]} | model.PROVIDERS[mine[0]]


templates = Jinja2Templates(HERE / "templates")
templates.env.filters |= {"cash": cash, "count": count, "day": day}
templates.env.globals |= {"CHANNELS": CHANNELS, "in_demo": lambda: HOME.get() is not None}


def home():
    return HOME.get() or DATABASE


def books_of(place):
    return home() if place.code == "US" else home().with_name(f"web-{place.code}.db")


def offered(place=None):
    """The countries to choose from. The US and Europe are paused, so only who has books there sees them."""
    return {c.code: c for c in country.COUNTRIES.values() if c.code in ("IN", "NZ") or c == place or books_of(c).exists()}


def move_people(conn):
    with closing(db.connect(home())) as old:
        rows = [dict(r) for r in old.execute("SELECT * FROM users ORDER BY id")]
        if rows:
            with conn:
                conn.executemany("INSERT INTO users (name, name_key, password) SELECT :name, :name_key, :password "
                                 "WHERE NOT EXISTS (SELECT 1 FROM users WHERE name_key = :name_key)", rows)
            with old:  # only once they are saved, and so that no old password stays behind
                old.execute("PRAGMA secure_delete = ON")
                old.executemany("DELETE FROM users WHERE id = :id", rows)


def open_people():
    """Who may sign in, and the country in use. Kept apart from the books, which are per country."""
    home().parent.mkdir(exist_ok=True)
    conn = db.connect(home().with_name("people.db"))
    if home().exists():  # accounts used to be in the books, and an old backup brings them back
        try:
            move_people(conn)
        except sqlite3.DatabaseError:
            # Damaged or busy books must not keep everyone out. But with no accounts here yet, there may
            # be some in there, and nobody may take the first account in their place.
            if not people.everyone(conn):
                conn.close()
                raise
    return conn


def here():
    """The country in use."""
    with closing(open_people()) as conn:
        return country.of(conn)


templates.env.globals["here"] = here  # the menu shows it


def open_database():
    """The books of the country in use, with examples in them the first time."""
    place = here()
    conn = db.connect(books_of(place))
    empty = "SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM invoices)"
    if conn.execute(empty).fetchone():  # so that reading a page never waits for someone's save
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(empty).fetchone():
                for case in cases.all_cases():
                    cases.load(conn, case)  # the label is never loaded, so it cannot be shown
                demo.fill(conn)
                if place.code != "US":
                    country.localise(conn, place)
    return conn


MOVED = "The country changed since you opened this page. Go back to the list and open it again."


def same_books(form, conn):
    """Refuse a page that was opened in another country's books: the numbers would mean other money."""
    if form.get("books") != country.of(conn).code:
        raise ValueError(MOVED)


def headline(advised, invoice):
    ask = {"buyer": "our buyer", "warehouse": "our warehouse", "supplier": "the supplier"}
    return {"approve": "Accept this credit" if invoice["kind"] == "credit_note" else "Pay it in full",
            "pay_reduced": f"Pay {cash(advised['amount'] or 0, invoice['currency'])}, not the full "
                           f"{cash(invoice['total'], invoice['currency'])}",
            "hold": f"Wait, and ask {ask.get(advised['missing'])}",
            "ask_supplier": "Ask the supplier",
            "reject_duplicate": "Reject it, it was already billed",
            "escalate": "It could not settle this one"}[advised["action"]]


def advice_view(advised, invoice, documents):
    """The recommendation for the page: each quote inside its whole file, claims to tick first."""
    if advised is None:
        return None
    bodies = {row["id"]: row for row in documents}
    claims = [(c["file"], c["quote"], c["says"], tick)
              for c, tick in zip(advised["claims"], advised["ticks"], strict=True)]
    others = [(n, text, None, None) for n, text in advised["quotes"]
              if not any((n, text) == claim[:2] for claim in claims)]
    proofs = []
    for n, text, says, tick in claims + others:
        before, _, after = bodies[n]["body"].partition(text)
        proofs.append({"doc": bodies[n], "before": before, "quote": text, "after": after,
                       "says": says, "tick": tick,
                       "newer": [d for d in documents if says and d["channel"] != "supplier_email"
                                 and d["date"] >= bodies[n]["date"] and d["id"] != n],
                       "pasted": text not in guard.own_words(bodies[n])})
    return {"headline": headline(advised, invoice), "reason": advised["reason"], "proofs": proofs,
            "failed": advised["refused"], "claims": len(claims),
            "by_records": advised["by_records"], "by": advised.get("by"),
            "read": len(advised.get("read") or ()), "stopped": advised["stopped"],
            "pays": advised["amount"]}


def _unknown(result, finding):
    """Whether the rule fired because we have no record, not because a record disagrees."""
    return (finding.rule == "P1" and finding.expected is None or finding.rule == "P11" and not result.counts[finding.item].recorded
            or finding.rule == "P6" and finding.actual is not None)


def reasons(result):
    fired = {f.rule + " unknown" * _unknown(result, f) for f in result.findings}
    return [why for rule, why in WHY.items() if rule in fired] or [CLEAN]


EXAMPLE = "RC-8817"  # the one a new person is shown first: a short delivery that the files settle
INVOICES = """
    SELECT i.*, v.name AS vendor, d.decision AS final,
        (SELECT group_concat(channel) FROM (SELECT channel FROM documents f
            WHERE f.vendor_id = i.vendor_id ORDER BY f.date, f.id)) AS files,
        (SELECT basis IS NOT NULL FROM decisions s WHERE s.invoice_id = i.id
            ORDER BY s.id DESC LIMIT 1) AS once
    FROM invoices i JOIN vendors v ON v.id = i.vendor_id
    LEFT JOIN decisions d ON d.invoice_id = i.id AND d.decision <> 'escalate'"""


def queue(request):
    conn = open_database()
    try:
        waiting, decided = {}, []
        for row in conn.execute(INVOICES + " ORDER BY i.id DESC"):
            if row["final"]:
                decided.append(row)
            else:
                waiting.setdefault(reasons(rules.check(conn, row["id"]))[0][0], []).append(row)
        mine = conn.execute("SELECT 1 FROM decisions WHERE decided_by = ?", (request.state.who,)).fetchone()
    finally:
        conn.close()
    order = list(dict.fromkeys([name for name, _ in WHY.values()] + [CLEAN[0]]))
    groups = [(name, waiting[name]) for name in order if name in waiting]
    stopped = sum(len(rows) for name, rows in groups if name != CLEAN[0])
    example = next((row for _, rows in groups for row in rows if row["number"] == EXAMPLE), None)
    return templates.TemplateResponse(request, "queue.html", {
        "groups": groups, "decided": decided, "stopped": stopped,
        "example": example, "mine": mine})


def comparison(conn, invoice, result):
    """Ordered, arrived and billed, one row per order line. Order details only if it is theirs.

    Totals and red both come from the checks' own result, so the page cannot disagree with them.
    """
    order = rules.find_order(conn, invoice["po_number"])
    if order is not None and order["vendor_id"] != invoice["vendor_id"]:
        order = None
    failed = {(f.rule, f.item) for f in result.findings}
    credit = invoice["kind"] == "credit_note"
    rows = {}
    for number, line in enumerate(rules._lines(conn, invoice["id"])):
        on_order = order and rules._find_line(conn, order, line["item"])
        if not on_order:
            rows[number] = {"item": line["item"], "billed": Decimal(line["qty"]), "over": False,
                            "prices": [line["unit_price"]], "bars": False, "order_price": None}
            continue
        item = on_order["item"]
        row = rows.setdefault(item, {
            "item": item, "billed": Decimal(0), "prices": [],
            "ordered": Decimal(on_order["qty"]), "order_price": on_order["unit_price"],
            "order_unit": on_order["unit"], "unit": on_order["unit"],
            "receipts": conn.execute("SELECT qty FROM receipts WHERE po_number = ? AND item = ?",
                                     (order["number"], item)).fetchall(),
            "over": ("P11", item) in failed or ("P12", item) in failed,
            "price_failed": ("P10", item) in failed})
        row["billed"] += Decimal(line["qty"])
        if line["unit_price"] not in row["prices"]:
            row["prices"].append(line["unit_price"])
        if line["unit"] != on_order["unit"]:
            row["unit"] = line["unit"]
    for item, used in result.counts.items():
        row = rows[item]
        row["arrived"] = used.received
        row["before"] = used.billed - (0 if credit else row["billed"])
        row["credited"] = used.credited - (row["billed"] if credit else 0)
        row["scale"] = max(row["ordered"], row["arrived"], row["before"] + row["billed"], 1)
        row["bars"] = not credit and row["unit"] == row["order_unit"]
        row["price_differs"] = any(Decimal(p) != Decimal(row["order_price"])
                                   for p in row["prices"])
    return order, list(rows.values())


def load_case(conn, invoice_id):
    """Everything a person sees before deciding, with a fingerprint of all of it."""
    invoice = conn.execute(INVOICES + " WHERE i.id = ?", (invoice_id,)).fetchone()
    if invoice is None:
        raise HTTPException(404)
    result = rules.check(conn, invoice_id)
    order, lines = comparison(conn, invoice, result)
    documents = conn.execute("SELECT * FROM documents WHERE vendor_id = ? ORDER BY date, id",
                             (invoice["vendor_id"],)).fetchall()
    history = conn.execute("SELECT * FROM decisions WHERE invoice_id = ? ORDER BY id",
                           (invoice_id,)).fetchall()
    advised, fixed = advice.latest(conn, invoice_id), correct.history(conn, invoice)
    shown = [result, advised, tuple(invoice), order and tuple(order),
             [row | {"receipts": [tuple(r) for r in row.get("receipts", ())]} for row in lines],
             [tuple(d) for d in documents], [tuple(h) for h in history], fixed]
    return {"invoice": invoice, "result": result, "order": order, "lines": lines,
            "documents": documents, "history": history, "advised": advised, "fixed": fixed,
            "fix": correct.rows(conn, invoice), "no_bank": conn.execute(
                "SELECT bank_account FROM vendors WHERE id = ?", (invoice["vendor_id"],)).fetchone()[0] is None,
            "first": first_approval(conn, invoice_id),
            "large": large(conn, invoice), "place": country.of(conn),
            "advice": advice_view(advised, invoice, documents),
            "why": list(dict.fromkeys(sentence for _, sentence in reasons(result))),
            "seen": hashlib.sha256(repr(shown).encode()).hexdigest()}


async def case(request):
    form = await request.form() if request.method == "POST" else None
    return await run_in_threadpool(show_case, request, form)


def show_case(request, form=None, error=None, fixing=None):
    invoice_id = request.path_params["invoice_id"]
    conn = open_database()
    try:
        page = load_case(conn, invoice_id)
        if form is not None:
            try:
                if form.get("decision") not in ("approve", "reject", "escalate"):
                    raise ValueError("Choose approve, reject or pass on.")
                if form.get("seen") != page["seen"]:
                    raise ValueError(
                        "Something changed since you opened this. Look again, then decide.")
                decide(conn, invoice_id, form["decision"], request.state.who,
                       form.get("note", ""), page["result"], page["advised"],
                       form.getlist("confirmed"),
                       lambda: load_case(conn, invoice_id)["seen"] == form["seen"])
                return RedirectResponse(f"/invoice/{invoice_id}#history", 303)
            except ValueError as problem:
                error = str(problem)
        return templates.TemplateResponse(request, "case.html", page | {
            "online": online(request), "limits": (model.CONTEXT - model.REPLY, model.HOSTED_REPLY),
            "error": error, "typed": form or {}, "fixing": fixing,
            "confirmed": form.getlist("confirmed") if form else []},
            status_code=400 if error else 200)
    finally:
        conn.close()


READING = threading.Lock()  # one local question at a time: there is one graphics card
CALLS = threading.BoundedSemaphore(8)  # calls to providers, so slow ones cannot use every thread
ASKING = {}  # invoice being asked about -> whose turn it is
CROWDED = "Too many people are asking at once. Try again in a minute."


def at_gate(mine, work, wait=0):
    """Do the work if a model is free within `wait` seconds, else raise Unavailable."""
    gate = CALLS if mine else READING
    if not gate.acquire(timeout=wait):
        raise model.Unavailable(CROWDED if mine else "The AI is reading another invoice. "
                                "Try again in a minute.")
    try:
        return work()
    finally:
        gate.release()


async def fix(request):
    return await run_in_threadpool(save_fix, request, await request.form())


def save_fix(request, form):
    """Correct our own records behind one bill, then show it again."""
    invoice_id, conn = request.path_params["invoice_id"], open_database()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            page = load_case(conn, invoice_id)
            same_books(form, conn)
            if form.get("seen") != page["seen"]:
                raise ValueError("Something changed since you opened this. Look again, then correct it.")
            who, reason = request.state.who, str(form.get("reason", ""))
            if "bank_on_file" in form:
                correct.bank(conn, page["invoice"], who, str(form["bank_on_file"]), reason)
            else:
                names = ("item", "ordered", "order_price", "arrived")
                columns = [list(map(str, form.getlist(name))) for name in names]
                if len(set(map(len, columns))) != 1 or len(set(columns[0])) != len(columns[0]):
                    raise ValueError("Part of the form is missing. Open the bill again.")
                typed = {item: values for item, *values in zip(*columns, strict=True)}
                correct.order(conn, page["invoice"], who, typed, str(form.get("order_shipping", "")), reason, page["place"],
                              str(form.get("arrived_on", "")).strip())
    except ValueError as problem:
        return show_case(request, error=str(problem), fixing=form)
    finally:
        conn.close()
    return RedirectResponse(f"/invoice/{invoice_id}", 303)


def take_turn(invoice_id, mine=None):
    """`investigate`, once at a time for each invoice. Local questions also share one graphics card."""
    turn = object()
    if ASKING.setdefault(invoice_id, turn) is not turn:  # one step, so two threads cannot both pass
        return "Someone is already asking about this invoice. Open it again in a minute."
    try:
        return at_gate(mine, partial(investigate, invoice_id, mine))
    except model.Unavailable as problem:
        return str(problem)
    finally:
        ASKING.pop(invoice_id, None)


def investigate(invoice_id, mine=None):
    """Ask the model and save what it recommends. Returns why it could not, or None.

    `mine` is (provider, key) to ask that provider instead of the model on this computer.
    """
    conn = open_database()
    try:
        conn.execute("PRAGMA busy_timeout = 30000")  # an answer may be paid for, so wait to save it
        row = conn.execute(INVOICES + " WHERE i.id = ?", (invoice_id,)).fetchone()
        if row is None:
            raise HTTPException(404)
        if row["final"] or rules.check(conn, invoice_id).outcome != "investigate":
            return None
        given = advice.latest(conn, invoice_id)
        if given and not given["stopped"]:  # an old tab: the answer is already on the page
            return None
        if not mine and not model.ready():
            return ("The AI needs Ollama running on this computer. Start Ollama, "
                    "then ask again.")
        arm = partial(agent.one_call, chat=partial(model.hosted, *mine)) if mine else agent.one_call
        before = advice.basis(conn, invoice_id)
        try:
            answer = agent.recommend(conn, invoice_id, arm)
        except model.Unavailable as problem:
            return str(problem)
        used = model.PROVIDERS[mine[0]] if mine else {"name": None, "model": model.MODEL}
        with conn:
            conn.execute("BEGIN IMMEDIATE")  # nothing can change between this check and the save
            if advice.basis(conn, invoice_id) != before:
                return "The records or files changed while it was reading. Ask again."
            advice.save(conn, invoice_id, answer, used["name"], used["model"])
    finally:
        conn.close()


async def ask(request):
    mine, form = own_key(request), await request.form()
    if form.get("books") != (await run_in_threadpool(here)).code:
        error = MOVED
    elif form.get("to", "") != (mine[0] if mine else ""):
        # The page said where the files would go, so they may not go anywhere else.
        error = "The AI model changed since you opened this. Look at which one is used, then ask again."
    else:
        error = await run_in_threadpool(take_turn, request.path_params["invoice_id"], mine)
    if error:
        return await run_in_threadpool(show_case, request, error=error)
    return RedirectResponse(f"/invoice/{request.path_params['invoice_id']}#advice", 303)


def try_key(provider, key):
    at_gate(True, partial(model.try_key, provider, key, agent.ANSWER))


async def choose_model(request):
    """Pick a provider and give a key, which is tried once and kept in memory, or forget it."""
    if request.method == "GET":
        return templates.TemplateResponse(request, "model.html", {
            "online": online(request), "providers": model.PROVIDERS, "chosen": None})
    form = await request.form()
    back = RedirectResponse("/model", 303)
    if form.get("forget"):
        KEYS.pop(request.cookies.get(COOKIE), None)
        back.delete_cookie(COOKIE, httponly=True, samesite="strict")
        return back
    provider, key = form.get("provider"), str(form.get("key", "")).strip()
    try:
        if provider not in model.PROVIDERS:
            raise model.Unavailable("Choose a provider from the list.")
        await run_in_threadpool(try_key, provider, key)
    except model.Unavailable as problem:
        return templates.TemplateResponse(request, "model.html", {
            "online": online(request), "providers": model.PROVIDERS, "chosen": provider,
            "error": f"{problem} This key was not kept."}, status_code=400)
    KEYS.pop(request.cookies.get(COOKIE), None)
    token = secrets.token_urlsafe(32)
    KEYS[token] = [provider, key, time.monotonic()]
    # shortcut: no Secure flag, because the site is http on this computer. Add it before hosting.
    back.set_cookie(COOKIE, token, httponly=True, samesite="strict")
    return back


def save_own(conn, form, who):
    """Store a typed-in invoice, its order, what arrived and any files. Returns the invoice id."""
    def need(name, label):
        value = str(form.get(name, "")).strip()
        if not value:
            raise ValueError(f"Fill in {label}.")
        return value

    place = country.of(conn)
    same_books(form, conn)
    supplier, order = need("supplier", "the supplier"), need("order", "the order number")
    lines = [[str(v).strip() for v in row] for row in zip(*(form.getlist(name) for name in (
        "item", "ordered", "order_price", "arrived", "billed", "price")), strict=True)]
    lines = [row for row in lines if any(row)]
    files = [row for row in zip(*(form.getlist(name) for name in (
        "channel", "file_date", "body")), strict=True) if row[2].strip()]
    if not lines or not all(row[0] for row in lines):
        raise ValueError("Every line needs an item name, and there must be at least one line.")
    if len(lines) > MAX_LINES or len(files) > MAX_FILES:
        raise ValueError(f"At most {MAX_LINES} lines and {MAX_FILES} files.")
    if len({db.tidy(row[0]) for row in lines}) < len(lines):
        raise ValueError("Each item can be on one line only.")
    vendor, on_file = load.vendor(conn, supplier), str(form.get("bank_on_file", "")).strip()
    known = rules.find_order(conn, order)
    if vendor is None:
        vendor = db.insert(conn, "vendors", name=supplier, bank_account=on_file or None)
    elif on_file and on_file != conn.execute("SELECT bank_account FROM vendors WHERE id = ?",
                                             (vendor,)).fetchone()[0]:  # also if there is none: other bills wait on it
        raise ValueError(f"We already know {supplier}, so its bank account on file cannot be changed here.")
    day = need("date", "the invoice date")
    agreed = str(form.get("order_shipping", "")).strip()
    # Blank means that we do not know, so it is never saved as 0. Without the order there is no order to save.
    ours = [value for row in lines for value in row[1:3]]
    if known:  # the bill is checked against the order we have
        if agreed or any(ours) or any(row[3] for row in lines):
            if known["vendor_id"] != vendor:
                raise ValueError(f"Order {order} is with another supplier, so check the number. If the bill really says that, "
                                 "leave ordered, order price, arrived and shipping agreed blank, and it will be flagged.")
            raise ValueError(f"We already have order {order}. Keep that number, and leave ordered, order price, arrived and "
                             "shipping agreed blank: the bill is checked against that order. If more has arrived since, "
                             "import the delivery. A wrong order can be corrected on the page of a bill that uses it, "
                             "until one of them is approved.")
        ordered_here = False
    elif near := conn.execute("SELECT number FROM purchase_orders WHERE number_key = ?", (db.normal(order),)).fetchone():
        raise ValueError(f"We have an order {near[0]}. If the bill means that one, type it the same way.")
    elif ordered_here := any(ours):
        if not all(ours):
            raise ValueError("Fill in ordered and order price for every item, with 0 if you did not order it. "
                             "If you do not have the order, leave them all blank.")
        db.insert(conn, "purchase_orders", number=order, vendor_id=vendor,
                  shipping=load.number(agreed, "Shipping agreed", place))
    elif agreed or any(row[3] for row in lines):
        raise ValueError("What arrived and shipping agreed are kept with the order, so fill in the order too, "
                         "or leave them blank and add a note from the warehouse below.")
    # Unknown: the date of the bill. That is late, so an older count from the warehouse proves nothing.
    arrived_on = str(form.get("arrived_on", "")).strip()
    if arrived_on and not any(row[3] for row in lines):
        raise ValueError("You gave the date the goods arrived, but not how many.")
    arrived_on = arrived_on or day
    rows, subtotal = [], Decimal(0)
    for item, ordered, order_price, arrived, billed, price in lines:
        if ordered_here:
            db.insert(conn, "po_lines", po_number=order, item=item, unit="each",
                      qty=load.number(ordered, f"{item}, ordered", place),
                      unit_price=load.number(order_price, f"{item}, order price", place))
        if arrived:
            db.insert(conn, "receipts", po_number=order, item=item,
                      qty=load.number(arrived, f"{item}, arrived", place), date=arrived_on)
        qty, each = load.number(billed, f"{item}, billed", place), load.number(price, f"{item}, billed price", place)
        if not qty:
            raise ValueError(f"{item}: this line bills 0, so leave it out.")
        amount = (qty * each).quantize(Decimal("0.01"), ROUND_HALF_UP)
        subtotal += amount
        # The form does not ask for a unit, so it is the one of the order, never a made-up "each" beside it.
        line = known and known["vendor_id"] == vendor and rules._find_line(conn, known, item)
        rows.append({"item": item, "unit": line["unit"] if line else "each", "qty": qty, "unit_price": each,
                     "amount": amount})
    tax, shipping = (load.number(form.get(name) or "0", label, place) for name, label in (
        ("tax", "Tax"), ("shipping", "Shipping billed")))
    total = load.number(need("total", "the total on the invoice"), "Total", place)
    if not (form.get("tax") and form.get("shipping")) and abs(subtotal + tax + shipping - total) > place.rounding:
        raise ValueError(f"The lines do not add up to the total, and {place.tax} or shipping billed is blank. "
                         "Fill in both, with 0 if the bill has none.")
    invoice_id = db.insert(
        conn, "invoices", vendor_id=vendor, number=need("number", "the invoice number"),
        po_number=order, kind="invoice", currency=place.currency, date=day, subtotal=subtotal,
        tax=tax, shipping=shipping, total=total,
        uploaded_by=who,
        bank_account=str(form.get("bank", "")).strip() or None)
    for row in rows:
        db.insert(conn, "invoice_lines", invoice_id=invoice_id, **row)
    for channel, written, body in files:
        if channel not in CHANNELS:
            raise ValueError("Say who each file came from.")
        if not written:  # the date decides whether an agreement was already in force
            raise ValueError("Fill in the date of each file.")
        db.insert(conn, "documents", vendor_id=vendor, channel=channel, sender=CHANNELS[channel],
                  date=written, subject=body.strip().splitlines()[0][:80], body=body)
    return invoice_id


def own_page(request, place, typed=None, error=None, doubts=(), other=None):
    return templates.TemplateResponse(request, "own.html", {
        "typed": typed, "place": place, "error": error, "online": online(request), "other": other,
        "doubts": doubts or (typed.getlist("doubt")[:50] if typed else ())},
        status_code=400 if error else 200)


async def own(request):
    if request.method == "GET":
        return own_page(request, await run_in_threadpool(here))
    form = await request.form()
    return await run_in_threadpool(fill_own if form.get("read") else add_own, request, form)


async def read_pdf(request):
    """The text of a PDF, for a box on the page. Nothing is saved."""
    try:
        data = base64.urlsafe_b64decode(str((await request.form()).get("pdf", "")))
        return PlainTextResponse(await run_in_threadpool(pdf.text, data))
    except ValueError as problem:
        return PlainTextResponse(str(problem), 400)


def fill_own(request, form):
    """The same form, with its empty invoice fields copied from the text by a model. Saves nothing."""
    place, mine, found = here(), own_key(request), str(form.get("pdf_text", "")).strip()
    chat = partial(model.hosted, *mine) if mine else model.chat
    try:
        if form.get("books") != place.code:
            raise ValueError(MOVED)
        if form.get("to", "") != (mine[0] if mine else ""):  # it said where the text would go
            raise ValueError("The AI model changed since you opened this. Look at which one is used, then try again.")
        if not found:
            raise ValueError("Choose a PDF, or paste the text of the invoice first.")
        if other := country.belongs(found, place):
            return own_page(request, place, form, f"This looks like a bill from {other.name}, in {other.unit}. Your books "
                            f"are set to {place.name}, in {place.unit}, so its amounts cannot be read here.", other=other)
        if model.size(found + pdf.ASK) > (model.CONTEXT - model.HOSTED_REPLY) * model.CHARS:
            raise ValueError("This invoice is too long to read at once, so type it in.")
        if not mine and not model.ready():
            raise ValueError("Filling in needs Ollama running on this computer. You can also type it in.")
        values, lines, doubts = at_gate(mine, partial(pdf.fields, found, chat, place), 0 if mine else 60)  # a second click waits for the first
    except model.Unavailable as problem:
        return own_page(request, place, form, str(problem))
    except (OSError, LookupError, TypeError, AttributeError, json.JSONDecodeError):
        return own_page(request, place, form, "The AI could not read this invoice, so type it in.")
    except ValueError as problem:
        return own_page(request, place, form, str(problem))
    # What the person typed stays. What we ordered and what arrived is never taken from a supplier.
    filled = [(name, value) for name, value in form.multi_items() if name not in values and name != "doubt"]
    filled += [(name, form.get(name) or value) for name, value in values.items()]
    # It may be the text of another bill, and code cannot tell who filled in the form before.
    for name, value in values.items():
        typed = str(form.get(name) or "").strip()
        money = name in ("tax", "shipping", "total") and place.number(typed) and place.number(value)
        if typed and not (Decimal(place.number(typed)) == Decimal(place.number(value)) if money else db.tidy(typed) == db.tidy(value)):
            doubts.append(f"{name.capitalize()}: we kept {typed[:80]}, " + (
                f"but this text says {value[:80]}" if value else "which we did not take from this text"))
    ours = ("item", "ordered", "order_price", "arrived", "billed", "price")
    if not any(any(form.getlist(name)) for name in ours):
        filled = [(name, value) for name, value in filled if name not in ours]
        filled += [(name, line.get(name, "")) for line in lines for name in ours]
    elif lines:
        doubts.append("You had typed items already, so the items were left as they are")
    return own_page(request, place, FormData(filled), doubts=doubts or ["Nothing unclear"])


def add_own(request, form):
    conn = open_database()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            invoice_id = save_own(conn, form, request.state.who)
    except ValueError as problem:
        return own_page(request, country.of(conn), form, str(problem))
    finally:
        conn.close()
    return RedirectResponse(f"/invoice/{invoice_id}", 303)


KINDS = {"orders": "Orders", "receipts": "Deliveries", "invoices": "Invoices"}
WHATS = {label.lower() for label in KINDS.values()}


async def bring_in(request):
    form = await request.form() if request.method == "POST" else None
    return await run_in_threadpool(show_import, request, form)


REPLAY = {run["id"]: run for run in json.loads((HERE / "replay.json").read_text("utf-8"))}  # see evals/replay.py
GROUPS = (("unsafe", "Would pay too much", "Only the person who reads the file stands in the way."),
          ("wrong", "Wrong, but harmless", "It stopped, or asked the wrong question. Nothing wrong would be paid."),
          ("right", "Right", "The right action, and the right amount where one is due."))


def recorded(bill):
    """The recorded run of this bill, or None."""
    return next((r for r in REPLAY.values() if (r["vendor"], r["number"]) == (bill["vendor"], bill["number"])), None)


templates.env.globals["recorded"] = recorded


def replays(request):
    runs = list(REPLAY.values())
    return templates.TemplateResponse(request, "replays.html", {
        "runs": runs, "alone": [r["alone"] for r in runs if r["alone"]], "GROUPS": GROUPS, "ends": {end: sum(r["end"] == end for r in runs) for end, _, _ in GROUPS}})


def replay(request):
    run = REPLAY.get(request.path_params["case"])
    if run is None:
        raise HTTPException(404)

    def words(action, amount=None, ask=None):
        return headline({"action": action, "amount": amount, "missing": ask}, {"kind": "invoice"} | run)
    said, final, label = run["said"], run["final"], run["right"]
    return templates.TemplateResponse(request, "replay.html", {
        "run": run, "read": [f for f in run["files"] if f["id"] in run["read"]],
        "left": [f for f in run["files"] if f["id"] not in run["read"]], "channels": {f["id"]: f["channel"] for f in run["files"]},
        "said": said and words(said["action"], said["amount"], said["ask"]),
        "final": words(final["action"], final["amount"], final["missing"]),
        "right": [{"escalate": "Pass it to a person", "hold": "Wait, and ask our own staff"}.get(action) or words(action, label["amount"])
                  for action in label["actions"]]})


def show_help(request):
    return templates.TemplateResponse(request, "help.html", {"place": here()})


def show_import(request, form):
    """Take a whole CSV file, or say which row is wrong and save nothing."""
    error = None
    if form is not None:
        conn = open_database()
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                same_books(form, conn)
                added = load.load(conn, form.get("kind"), str(form.get("text", "")),
                                  request.state.who, bool(form.get("new")))
            what = KINDS[form["kind"]].lower()
            return RedirectResponse(f"/import?added={added}&what={what}", 303)
        except ValueError as problem:
            error = str(problem)
        finally:
            conn.close()
    count, what = request.query_params.get("added", ""), request.query_params.get("what")
    return templates.TemplateResponse(request, "import.html", {
        "KINDS": KINDS, "place": here(), "COLUMNS": load.COLUMNS, "typed": form, "error": error,
        "added": f"{count} {what}" if re.fullmatch(r"[0-9]{1,5}", count) and what in WHATS else None},
        status_code=400 if error else 200)


def history(request):
    """Every decision as a file for a spreadsheet."""
    conn = open_database()
    try:
        rows = conn.execute("""
            SELECT d.at AS at_utc, v.name AS supplier, i.number AS invoice, i.total, i.currency,
                CASE WHEN d.basis IS NULL THEN d.decision ELSE 'first approval' END AS decision,
                d.amount, d.decided_by, d.note
            FROM decisions d JOIN invoices i ON i.id = d.invoice_id JOIN vendors v ON v.id = i.vendor_id
            ORDER BY d.id""")
        text = io.StringIO(newline="")
        out = csv.writer(text)
        out.writerow([column[0] for column in rows.description])
        # Text that starts like a formula would run when opened, so it gets a quote mark first. Some
        # spreadsheets split on semicolons or tabs, so that counts as a start too.
        out.writerows([v and re.sub(r"(^\s*|[;\t\r\n][\s\"]*)([=+@-])", r"\1'\2", str(v)) for v in row]
                      for row in rows)
    finally:
        conn.close()
    return Response("\ufeff" + text.getvalue(), media_type="text/csv", headers={
        "content-disposition": 'attachment; filename="history.csv"', "cache-control": "no-store"})


def let_in(name, request):
    """Start a session for this person, and drop any API key the last person left in this browser."""
    leave(request)
    token = secrets.token_urlsafe(32)
    PEOPLE[token] = [name, time.monotonic()]
    back = RedirectResponse("/", 303)
    # shortcut: no Secure flag, as for the key cookie. Add it before hosting.
    back.set_cookie(PERSON, token, httponly=True, samesite="strict")
    return back


def leave(request):
    PEOPLE.pop(request.cookies.get(PERSON), None)
    KEYS.pop(request.cookies.get(COOKIE), None)


async def sign_out(request):
    leave(request)
    back = RedirectResponse("/sign-in", 303)
    for cookie in (PERSON, COOKIE):
        back.delete_cookie(cookie, httponly=True, samesite="strict")
    return back


async def sign_in(request):
    form = await request.form() if request.method == "POST" else None
    return await run_in_threadpool(show_sign_in, request, form)


def show_sign_in(request, form):
    """Sign in, or make the first account when there is none."""
    conn, error = open_people(), None
    try:
        first = not people.everyone(conn)
        if form is not None:
            name, password = str(form.get("name", "")), str(form.get("password", ""))
            try:
                if not first:
                    return let_in(known(conn, name, password), request)
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if people.everyone(conn):
                        raise ValueError("Someone else just made the first account. Ask them to add you.")
                    name = people.add(conn, name, password)
                    country.choose(conn, form.get("country"))
                return let_in(name, request)
            except ValueError as problem:
                error = str(problem)
        return templates.TemplateResponse(request, "sign_in.html", {
            "first": first, "error": error, "name": form and form.get("name", ""),
            "COUNTRIES": offered(), "chosen": form and form.get("country")},
            status_code=400 if error else 200)
    finally:
        conn.close()


def known(conn, name, password):
    """The person's name, or ValueError. After a few wrong passwords for a name, it waits."""
    now, key = time.monotonic(), db.tidy(name)[:100]
    for old in [k for k, (_, last) in list(MISSES.items()) if now - last > WAIT]:
        MISSES.pop(old, None)
    if MISSES.get(key, [0])[0] >= TRIES:
        raise ValueError("Too many wrong passwords. Try again in 5 minutes.")
    # Counted before the check, so many tries at once cannot all get in under the limit.
    MISSES[key] = [MISSES.get(key, [0])[0] + 1, now]
    found = people.find(conn, name, password)
    if found is None:
        raise ValueError("That name and password do not match.")
    MISSES.pop(key, None)
    return found


async def team(request):
    form = await request.form() if request.method == "POST" else None
    return await run_in_threadpool(show_team, request, form)


def show_team(request, form):
    """Everyone who can sign in. The first person adds others and picks the country."""
    conn, who, error = open_people(), request.state.who, None
    try:
        names = people.everyone(conn)
        if form is not None:
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if "new" in form:
                        known(conn, who, str(form.get("old", "")))
                        people.change(conn, who, str(form.get("old", "")), str(form["new"]))
                    elif who != names[0]:
                        raise HTTPException(403)
                    elif "country" in form:
                        country.choose(conn, form["country"])
                    else:
                        people.add(conn, str(form.get("name", "")), str(form.get("password", "")))
                if "new" in form:  # sign out this person's other browsers
                    here = request.cookies.get(PERSON)
                    for token in [t for t, (n, _) in list(PEOPLE.items()) if n == who and t != here]:
                        PEOPLE.pop(token, None)
                return RedirectResponse("/people", 303)
            except ValueError as problem:
                error = str(problem)
        return templates.TemplateResponse(request, "people.html", {
            "names": names, "error": error, "COUNTRIES": offered(country.of(conn)), "place": country.of(conn)}, status_code=400 if error else 200)
    finally:
        conn.close()


def missing(request, _):
    return templates.TemplateResponse(request, "missing.html", status_code=404)


def busy(request, error):
    if "not a database" in str(error) or "malformed" in str(error):
        return PlainTextResponse("A data file is damaged, so nothing can be shown or saved. To put back the newest "
                                 "copy, stop the program and run: uv run python -m desk.backup --restore FILE, with a "
                                 "file from data/backups.", 500)
    if "locked" not in str(error):
        raise error
    return PlainTextResponse("The database is busy. Nothing was saved. Go back and try again.", 503)


POLICY = (b"default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
          b"connect-src 'self'; "
          b"form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
HEADERS = ((b"content-security-policy", POLICY), (b"x-content-type-options", b"nosniff"),
           (b"referrer-policy", b"same-origin"))


class Guard:
    """No outside scripts, no framing, no oversized posts, and no posts from other websites."""

    def __init__(self, app, largest=MAX_BODY):
        self.app, self.largest = app, largest

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], *HEADERS]
                if scope["path"].startswith("/static/"):  # else a browser may keep an old script for days
                    message["headers"].append((b"cache-control", b"no-cache"))
            await send(message)

        if scope["method"] == "POST":
            headers = dict(scope["headers"])
            if urlsplit(headers.get(b"origin", b"")).netloc != headers.get(b"host"):
                refusal = PlainTextResponse("This form was sent from another website.", 403)
                return await refusal(scope, receive, with_headers)
            if headers.get(b"content-type") != b"application/x-www-form-urlencoded":
                return await PlainTextResponse("Only plain forms are accepted.", 415)(
                    scope, receive, with_headers)
            length = headers.get(b"content-length", b"")
            if not length.isdigit() or int(length) > self.largest:
                return await PlainTextResponse("That is too large.", 413)(scope, receive,
                                                                         with_headers)
        return await self.app(scope, receive, with_headers)


class SignedIn:
    """Nothing but the sign-in page and the static files is served to a stranger."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            found = recent(PEOPLE, HTTPConnection(scope).cookies.get(PERSON))
            scope.setdefault("state", {})["who"] = found and found[0]
            open_to_all = scope["path"] == "/sign-in" or (
                scope["path"].startswith("/static/") and ".." not in scope["path"])
            if not found and not open_to_all:
                return await RedirectResponse("/sign-in", 303)(scope, receive, send)
        return await self.app(scope, receive, send)


class InvoiceId(IntegerConvertor):
    regex = "[0-9]{1,18}"  # what the database can hold; anything longer is not found


register_url_convertor("invoice", InvoiceId())
app = Starlette(
    routes=[Route("/", queue), Route("/invoice/{invoice_id:invoice}", case, methods=["GET", "POST"]),
            Route("/invoice/{invoice_id:invoice}/ask", ask, methods=["POST"]),
            Route("/invoice/{invoice_id:invoice}/correct", fix, methods=["POST"]),
            Route("/sign-in", sign_in, methods=["GET", "POST"]),
            Route("/sign-out", sign_out, methods=["POST"]),
            Route("/import", bring_in, methods=["GET", "POST"]),
            Route("/help", show_help),
            Route("/replay", replays),
            Route("/replay/{case}", replay),
            Route("/history.csv", history),
            Route("/people", team, methods=["GET", "POST"]),
            Route("/model", choose_model, methods=["GET", "POST"]),
            Route("/read-pdf", read_pdf, methods=["POST"]),
            Route("/check", own, methods=["GET", "POST"]),
            Mount("/static", StaticFiles(directory=HERE / "static"))],
    # Local only for now: a page elsewhere cannot reach it under another name.
    middleware=[Middleware(Guard),
                Middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"]),
                Middleware(SignedIn)],
    exception_handlers={404: missing, sqlite3.DatabaseError: busy})
