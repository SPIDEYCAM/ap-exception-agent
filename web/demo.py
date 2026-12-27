"""The public demo: `uv run uvicorn web.demo:app`. Invented bills only, and a temporary database for each visitor.

It is a separate program on purpose. Only the pages listed in `app` exist here, so adding bills, reading PDFs, keys,
accounts and corrections cannot be reached, and nothing a setting could switch on. No model runs: "Ask the AI" shows
the answer recorded in web/replay.json. Run one process only, since the visitors are in its memory.
"""

import asyncio
import contextlib
import os
import secrets
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import HTTPConnection
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from desk import advice, country, db
from evals import cases
from web import app as site

HOST = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")  # set by the host itself
HOSTED = bool(HOST)
COOKIE, WHO = "demo_visitor", "Visitor"
IDLE = 2 * 60 * 60
MOST = 150  # visitors at once, each about 0.5 MB on disk
A_MINUTE = 30  # new visitors, so that nobody can push everyone else out quickly
POSTS = 100  # by one visitor
LARGEST = 20_000  # bytes in one form: 1,000 Hindi letters take 9,000


@dataclass
class Visitor:
    folder: Path
    last: float
    posts: int = 0


VISITORS = {}  # cookie -> Visitor
ARRIVED = []  # when the newest visitors came
ROOT = Path(tempfile.mkdtemp(prefix="counterfoil-demo-"))


def _first():
    """The books every visitor starts with, made once and then copied."""
    home = ROOT / "first" / "web.db"
    home.parent.mkdir()
    token = site.HOME.set(home)
    try:
        with contextlib.closing(site.open_people()) as conn, conn:
            country.choose(conn, "NZ")
        with contextlib.closing(db.connect(site.books_of(country.COUNTRIES["NZ"]))) as conn, conn:
            for case in [*cases.all_cases(), *cases.all_cases(cases.GST)]:
                cases.load(conn, case)
            country.localise(conn, country.COUNTRIES["NZ"])
    finally:
        site.HOME.reset(token)
    return home


FIRST = _first()


def forget(token):
    gone = VISITORS.pop(token, None)
    if gone:
        shutil.rmtree(gone.folder, ignore_errors=True)


def sweep():
    """Delete whoever has not been here for two hours."""
    for token, one in list(VISITORS.items()):
        if time.monotonic() - one.last > IDLE:
            forget(token)


def arrive():
    """The cookie of a new visitor, or None when too many came in this minute."""
    now = time.monotonic()
    ARRIVED[:] = [at for at in ARRIVED if now - at < 60]
    if len(ARRIVED) >= A_MINUTE:
        return None
    ARRIVED.append(now)
    sweep()
    while len(VISITORS) >= MOST:
        forget(min(VISITORS, key=lambda t: VISITORS[t].last))
    token = secrets.token_urlsafe(32)
    folder = Path(tempfile.mkdtemp(dir=ROOT))
    shutil.copytree(FIRST.parent, folder, dirs_exist_ok=True)
    VISITORS[token] = Visitor(folder, now)
    return token


class Visit:
    """Gives each request the books of its own visitor. Pages that read no books make none."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        token = HTTPConnection(scope).cookies.get(COOKIE)
        mine, new = VISITORS.get(token), None
        if mine is None and (scope["path"] in ("/", "/history.csv") or scope["path"].startswith("/invoice/")):
            new = arrive()
            if new is None:
                return await PlainTextResponse("Many people just arrived. Try again in a minute.", 503)(scope, receive, send)
            mine = VISITORS[new]
        if mine:
            mine.last = time.monotonic()
            if scope["method"] == "POST":
                mine.posts += 1
                if mine.posts > POSTS:
                    return await PlainTextResponse("That is enough for one demo visit.", 429)(scope, receive, send)

        async def with_cookie(message):
            if message["type"] == "http.response.start":
                message["headers"] = list(message["headers"])
                if new:
                    # Lax, or a link from another site would start a new visit each time. Guard checks where posts come from.
                    message["headers"].append((b"set-cookie", f"{COOKIE}={new}; Path=/; HttpOnly; SameSite=Lax"
                                               f"{'; Secure' if HOSTED else ''}".encode()))
                if HOSTED:
                    message["headers"].append((b"strict-transport-security", b"max-age=31536000"))
            await send(message)

        scope.setdefault("state", {})["who"] = WHO
        books = site.HOME.set(mine.folder / "web.db" if mine else FIRST)
        try:
            await self.app(scope, receive, with_cookie)
        finally:
            site.HOME.reset(books)
            if mine and mine not in VISITORS.values():  # deleted meanwhile, and a slow request may have remade it
                shutil.rmtree(mine.folder, ignore_errors=True)


async def ask(request):
    return await run_in_threadpool(play, request)


def play(request):
    """Save the recorded answer for this bill as its advice, as if the model had just given it."""
    invoice_id = request.path_params["invoice_id"]
    conn = site.open_database()
    try:
        bill = conn.execute(site.INVOICES + " WHERE i.id = ?", (invoice_id,)).fetchone()
        run = bill and site.recorded(bill)
        if run is None:
            return site.show_case(request, error="There is no recording for this bill. You can still decide it.")
        # The same files, but with the numbers they have in this visitor's books.
        ids = [row[0] for row in conn.execute("SELECT id FROM documents WHERE vendor_id = ? ORDER BY date, id", (bill["vendor_id"],))]
        now = dict(zip((f["id"] for f in run["files"]), ids, strict=True))
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if not bill["final"] and advice.latest(conn, invoice_id) is None:
                advice.save(conn, invoice_id, run["final"] | {
                    "quotes": [(now[n], text) for n, text in run["quotes"]], "refused": run["refused"], "by_records": run["by_records"],
                    "claims": [claim | {"file": now[claim["file"]]} for claim in run["claims"]],
                    "read": [now[n] for n in run["read"]]})
    finally:
        conn.close()
    return RedirectResponse(f"/invoice/{invoice_id}#advice", 303)


@contextlib.asynccontextmanager
async def running(_):
    async def sweeps():
        while True:
            await asyncio.sleep(300)
            sweep()  # not in a thread: arrive() goes through the same visitors
    task = asyncio.create_task(sweeps())
    try:
        yield
    finally:
        task.cancel()
        shutil.rmtree(ROOT, ignore_errors=True)


app = Starlette(
    routes=[Route("/", site.queue), Route("/invoice/{invoice_id:invoice}", site.case, methods=["GET", "POST"]),
            Route("/invoice/{invoice_id:invoice}/ask", ask, methods=["POST"]),
            Route("/replay", site.replays), Route("/replay/{case}", site.replay),
            Route("/help", site.show_help), Route("/history.csv", site.history),
            Mount("/static", StaticFiles(directory=site.HERE / "static"))],
    middleware=[Middleware(site.Guard, largest=LARGEST),
                Middleware(TrustedHostMiddleware, allowed_hosts=[HOST] if HOSTED else ["localhost", "127.0.0.1"]),
                Middleware(Visit)],
    exception_handlers=site.app.exception_handlers, lifespan=running)
