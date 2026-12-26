"""The website. Run with: uv run uvicorn web.app:app --port 8600"""

import hashlib
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from desk import db, demo, rules
from desk.decide import decide
from evals import cases

HERE = Path(__file__).parent
DATABASE = Path("data/web.db")
MAX_BODY = 1_000_000
MAX_LINES, MAX_FILES = 40, 30

# Rule -> (heading in the queue, sentence on the case page). The first rule here that fired leads.
WHY = {
    "P1": ("Bank details changed", "The bank details are not the ones we have on file."),
    "P2": ("Sent twice", "This exact invoice is already here."),
    "P20": ("Sent twice", "Almost the same number and the same total as another invoice."),
    "P5": ("Does not add up", "It is not in US dollars."),
    "P4": ("Does not add up", "The amounts on the invoice do not add up."),
    "P18": ("Does not add up", "The tax is higher than any normal rate."),
    "P9": ("Does not add up", "It is billed in a different unit from the order."),
    "P6": ("Order number missing or wrong", "We cannot tell which order this is for."),
    "P7": ("Order number missing or wrong", "The order number belongs to another supplier."),
    "P8": ("Not on the order", "It bills something we did not order."),
    "P3": ("Looks like a repeat", "It looks like a bill we already have."),
    "P19": ("Looks like a repeat", "An earlier bill may already cover the same goods."),
    "P11": ("Billed for more than arrived", "It bills for more than arrived."),
    "P12": ("Billed for more than arrived", "It bills for more than we ordered."),
    "P14": ("Credit too large", "The credit is larger than what was billed."),
    "P10": ("Price differs from the order", "The price is not the one on the order."),
    "P13": ("Shipping differs from the order", "The shipping is more than the order allows."),
}
CLEAN = ("Matches the order", "Everything matches the order and the delivery.")
CHANNELS = {"contract": "Signed contract", "internal_email": "Our own staff",
            "warehouse_note": "Our warehouse", "supplier_email": "The supplier"}


def money(value):
    """Two decimals, or more if the price really has them."""
    value = Decimal(value)
    return f"{value:,.{max(2, -value.normalize().as_tuple().exponent)}f}"


def count(value):
    return f"{Decimal(value).normalize():,f}"


def day(value):
    value = date.fromisoformat(value)
    return f"{value.day} {value:%b %Y}"


templates = Jinja2Templates(HERE / "templates")
templates.env.filters |= {"money": money, "count": count, "day": day}
templates.env.globals |= {"CHANNELS": CHANNELS}


def open_database():
    DATABASE.parent.mkdir(exist_ok=True)
    conn = db.connect(DATABASE)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM invoices").fetchone():
            for case in cases.all_cases():
                cases.load(conn, case)  # the label is never loaded, so it cannot be shown
            demo.fill(conn)
    return conn


def reasons(result):
    fired = {f.rule for f in result.findings}
    return [why for rule, why in WHY.items() if rule in fired] or [CLEAN]


def fingerprint(result):
    """Lets decide() notice that something changed after the page was loaded."""
    return hashlib.sha256(repr(result).encode()).hexdigest()


INVOICES = """
    SELECT i.*, v.name AS vendor, d.decision AS final,
        (SELECT group_concat(channel) FROM (SELECT channel FROM documents f
            WHERE f.vendor_id = i.vendor_id ORDER BY f.date, f.id)) AS files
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
    finally:
        conn.close()
    order = list(dict.fromkeys([name for name, _ in WHY.values()] + [CLEAN[0]]))
    groups = [(name, waiting[name]) for name in order if name in waiting]
    stopped = sum(len(rows) for name, rows in groups if name != CLEAN[0])
    return templates.TemplateResponse(request, "queue.html", {
        "groups": groups, "decided": decided, "stopped": stopped})


def comparison(conn, invoice):
    """Ordered, arrived and billed for each invoice line. Order details only if it is theirs."""
    order = rules.find_order(conn, invoice["po_number"])
    if order is not None and order["vendor_id"] != invoice["vendor_id"]:
        order = None
    earlier = []
    if order is not None:
        for other in rules._others(conn, invoice):  # the one place that says which bills count
            theirs = rules.find_order(conn, other["po_number"])
            if (other["kind"] == "invoice" and other["final"] != "reject"
                    and theirs is not None and theirs["number"] == order["number"]):
                earlier += rules._lines(conn, other["id"])
    rows = []
    for line in rules._lines(conn, invoice["id"]):
        row = {"item": line["item"], "unit": line["unit"], "billed": Decimal(line["qty"]),
               "price": line["unit_price"], "ordered": None}
        on_order = order and rules._find_line(conn, order, line["item"])
        if on_order:
            receipts = conn.execute("SELECT qty, date FROM receipts WHERE po_number = ? "
                                    "AND item = ? ORDER BY date, id",
                                    (order["number"], on_order["item"])).fetchall()
            before = sum((Decimal(e["qty"]) for e in earlier
                          if db.tidy(e["item"]) == db.tidy(line["item"])), Decimal(0))
            row |= {"ordered": Decimal(on_order["qty"]), "order_price": on_order["unit_price"],
                    "receipts": receipts, "before": before,
                    "arrived": sum((Decimal(r["qty"]) for r in receipts), Decimal(0))}
            row["scale"] = max(row["ordered"], row["arrived"], before + row["billed"], 1)
            row["dearer"] = Decimal(row["price"]) != Decimal(row["order_price"])
        rows.append(row)
    return order, rows


def show_case(request, conn, invoice_id, error=None, typed=None):
    invoice = conn.execute(INVOICES + " WHERE i.id = ?", (invoice_id,)).fetchone()
    if invoice is None:
        raise HTTPException(404)
    result = rules.check(conn, invoice_id)
    order, lines = comparison(conn, invoice)
    documents = conn.execute("SELECT * FROM documents WHERE vendor_id = ? ORDER BY date, id",
                             (invoice["vendor_id"],)).fetchall()
    history = conn.execute("SELECT * FROM decisions WHERE invoice_id = ? ORDER BY id",
                           (invoice_id,)).fetchall()
    return templates.TemplateResponse(request, "case.html", {
        "invoice": invoice, "result": result, "why": list(dict.fromkeys(
            sentence for _, sentence in reasons(result))),
        "seen": fingerprint(result), "order": order, "lines": lines, "documents": documents,
        "history": history, "error": error, "typed": typed or {}}, status_code=400 if error else 200)


async def case(request):
    invoice_id = request.path_params["invoice_id"]
    form = await request.form() if request.method == "POST" else None
    conn = open_database()
    try:
        if form is None:
            return show_case(request, conn, invoice_id)
        try:
            seen = rules.check(conn, invoice_id)
        except LookupError:
            raise HTTPException(404) from None
        decision = form.get("decision")
        try:
            if decision not in ("approve", "reject", "escalate"):
                raise ValueError("Choose approve, reject or pass on.")
            if form.get("seen") != fingerprint(seen):
                raise ValueError("Something changed since you opened this. Look again, then decide.")
            decide(conn, invoice_id, decision, form.get("who", ""), form.get("note", ""), seen)
        except ValueError as problem:
            return show_case(request, conn, invoice_id, str(problem), form)
        return RedirectResponse(f"/invoice/{invoice_id}#history", 303)
    finally:
        conn.close()


def save_own(conn, form):
    """Store a typed-in invoice, its order, what arrived and any files. Returns the invoice id."""
    def need(name, label):
        value = str(form.get(name, "")).strip()
        if not value:
            raise ValueError(f"Fill in {label}.")
        return value

    def number(value, label):
        try:
            return db.amount(value.strip().replace(",", "").removeprefix("$") or "0")
        except ValueError:
            raise ValueError(f"{label}: “{value}” is not a number we can use.") from None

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
    if conn.execute("SELECT 1 FROM purchase_orders WHERE number_key = ?",
                    (db.normal(order),)).fetchone():
        raise ValueError(f"Order {order} is already here. Use another order number.")
    known = [row["id"] for row in conn.execute("SELECT id, name FROM vendors")
             if db.tidy(row["name"]) == db.tidy(supplier)]
    vendor = known[0] if known else db.insert(conn, "vendors", name=supplier)
    day = need("date", "the invoice date")
    db.insert(conn, "purchase_orders", number=order, vendor_id=vendor,
              shipping=number(form.get("order_shipping", ""), "Shipping agreed"))
    rows, subtotal = [], Decimal(0)
    for item, ordered, order_price, arrived, billed, price in lines:
        db.insert(conn, "po_lines", po_number=order, item=item, unit="each",
                  qty=number(ordered, f"{item}, ordered"),
                  unit_price=number(order_price, f"{item}, order price"))
        if number(arrived, f"{item}, arrived"):
            db.insert(conn, "receipts", po_number=order, item=item,
                      qty=number(arrived, item), date=day)
        qty, each = number(billed, f"{item}, billed"), number(price, f"{item}, billed price")
        amount = (qty * each).quantize(Decimal("0.01"), ROUND_HALF_UP)
        subtotal += amount
        rows.append({"item": item, "unit": "each", "qty": qty, "unit_price": each,
                     "amount": amount})
    invoice_id = db.insert(
        conn, "invoices", vendor_id=vendor, number=need("number", "the invoice number"),
        po_number=order, kind="invoice", currency="USD", date=day, subtotal=subtotal,
        tax=number(form.get("tax", ""), "Tax"),
        shipping=number(form.get("shipping", ""), "Shipping billed"),
        total=number(need("total", "the total on the invoice"), "Total"),
        uploaded_by=need("who", "your name"))
    for row in rows:
        db.insert(conn, "invoice_lines", invoice_id=invoice_id, **row)
    for channel, written, body in files:
        if channel not in CHANNELS:
            raise ValueError("Say who each file came from.")
        db.insert(conn, "documents", vendor_id=vendor, channel=channel, sender=CHANNELS[channel],
                  date=written or day, subject=body.strip().splitlines()[0][:80], body=body)
    return invoice_id


async def own(request):
    if request.method == "GET":
        return templates.TemplateResponse(request, "own.html", {"typed": None})
    form = await request.form()
    conn = open_database()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            invoice_id = save_own(conn, form)
    except ValueError as problem:
        return templates.TemplateResponse(request, "own.html", {
            "typed": form, "error": str(problem)}, status_code=400)
    finally:
        conn.close()
    return RedirectResponse(f"/invoice/{invoice_id}", 303)


def missing(request, _):
    return templates.TemplateResponse(request, "missing.html", status_code=404)


POLICY = (b"default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
          b"form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
HEADERS = ((b"content-security-policy", POLICY), (b"x-content-type-options", b"nosniff"),
           (b"referrer-policy", b"same-origin"))


class Guard:
    """No outside scripts, no framing, no oversized posts, and no posts from other websites."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], *HEADERS]
            await send(message)

        if scope["method"] == "POST":
            headers = dict(scope["headers"])
            if urlsplit(headers.get(b"origin", b"")).netloc != headers.get(b"host"):
                refusal = PlainTextResponse("This form was sent from another website.", 403)
                return await refusal(scope, receive, with_headers)
            length = headers.get(b"content-length", b"")
            if not length.isdigit() or int(length) > MAX_BODY:
                return await PlainTextResponse("That is too large.", 413)(scope, receive,
                                                                         with_headers)
        return await self.app(scope, receive, with_headers)


app = Starlette(
    routes=[Route("/", queue), Route("/invoice/{invoice_id:int}", case, methods=["GET", "POST"]),
            Route("/check", own, methods=["GET", "POST"]),
            Mount("/static", StaticFiles(directory=HERE / "static"))],
    # Local only for now: a page elsewhere cannot reach it under another name.
    middleware=[Middleware(Guard),
                Middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])],
    exception_handlers={404: missing})
