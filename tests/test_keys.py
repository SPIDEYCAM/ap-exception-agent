"""A person's own API key: where it goes, and every place it must never turn up."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from desk import agent, db, model
from evals import cases
from tests.test_web import decisions, ticks, visit, waiting  # noqa: F401
from web import app as site

KEY = "sk-FAKE-do-not-leak-7391"


@pytest.fixture
def provider(monkeypatch):
    """A stand-in for every provider. Set .status, .reply or .headers; .seen lists the requests."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or "null")
            server.seen.append((self.path, self.headers.get("authorization"), body))
            data = server.reply if isinstance(server.reply, bytes) else json.dumps(server.reply).encode()
            self.send_response(server.status)
            for name, value in server.extra.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.status, server.seen, server.extra = 200, [], {}
    server.says = lambda said, why="stop": {
        "choices": [{"message": {"content": said if isinstance(said, str) else json.dumps(said)},
                     "finish_reason": why}]}
    server.reply = server.says({"ok": True})
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    for name, known in model.PROVIDERS.items():
        monkeypatch.setitem(model.PROVIDERS, name,
                            known | {"url": f"http://127.0.0.1:{server.server_port}/{name}"})
    monkeypatch.setattr(site, "KEYS", {})
    yield server
    server.shutdown()
    server.server_close()


def sign(visit, provider="groq", key=KEY):  # noqa: F811
    """Give the site a key. Returns (status, cookie, page)."""
    status, headers, page = visit("/model", {"provider": provider, "key": key})
    return status, headers.get(b"set-cookie", b"").decode(), page


def answer_for(case_id, conn, invoice_id):
    label = next(c for c in cases.all_cases() if c["id"] == case_id)["label"]
    files = agent.files(conn, invoice_id)
    return {"reason": "Ten never came.", "action": label["actions"][0], "ask": "none", "order": "",
            "quotes": [{"file": n, "text": e["quote"]} for e in label["evidence"]
                       for n, row in files.items() if e["quote"] in row["body"]][:4],
            "accepted": [{"item": a["item"], "quantity": float(a["qty"]),
                          "unit_price": float(a["unit_price"])} for a in label["accepted"]]}


def right_answer(case_id, bill):
    conn = db.connect(site.DATABASE)
    try:
        return answer_for(case_id, conn, bill)
    finally:
        conn.close()


def test_a_key_is_tested_then_used_for_advice_that_names_the_provider(visit, provider, monkeypatch):  # noqa: F811
    monkeypatch.setattr(model, "post", lambda *a, **k: pytest.fail("asked the local model"))
    visit("/")
    bill = waiting("RC-8817")
    status, cookie, _ = sign(visit)
    assert status == 303 and len(provider.seen) == 1
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower() and "Max-Age" not in cookie
    cookie = cookie.split(";")[0]
    page = visit(f"/invoice/{bill}", cookie=cookie)[2]
    assert "Groq" in page and "tokens" in page and 'name="to" value="groq"' in page
    provider.reply = provider.says(right_answer("002", bill))
    assert visit(f"/invoice/{bill}/ask", {"to": "groq"}, cookie=cookie)[0] == 303
    path, sent, body = provider.seen[1]
    assert (path, sent) == ("/groq", f"Bearer {KEY}")
    assert body["max_completion_tokens"] == model.HOSTED_REPLY and "ACC-" not in json.dumps(body)
    page = visit(f"/invoice/{bill}")[2]  # another browser reads the same advice
    assert "Pay $1,680.00" in page and "Written by an AI model at Groq" in page
    assert "on this computer. The amount" not in page
    form = {"decision": "approve", "who": "Dee", "note": "ok", "confirmed": ticks(page),
            "seen": re.search(r'name="seen" value="(\w+)"', page)[1]}
    assert visit(f"/invoice/{bill}", form)[0] == 303 and decisions(bill) == [("approve", "Dee")]


@pytest.mark.parametrize(("status", "reply"), [
    (200, None), (401, "echo"), (400, "echo"), (429, "echo"), (500, "echo"), (302, "echo"),
    (200, "echo"), (200, b"not json " + KEY.encode()), (200, {"choices": []}),
    (200, {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]})])
def test_the_key_is_in_no_database_page_log_or_error(visit, provider, tmp_path, caplog, capfd,  # noqa: F811
                                                    status, reply):
    caplog.set_level(0)
    visit("/")
    bill = waiting("RC-8817")
    cookie = sign(visit)[1]
    out = [cookie, sign(visit, key=KEY + "é")[2], sign(visit, "nobody")[2]]
    provider.status, provider.extra = status, {"location": "/elsewhere"} if status == 302 else {}
    provider.reply = (provider.says(right_answer("002", bill)) if reply is None else
                      {"error": {"message": f"Incorrect API key provided: {KEY}"}} if reply == "echo"
                      else reply)
    session = cookie.split(";")[0]
    for form, path in (({"to": "groq"}, f"/invoice/{bill}/ask"),
                       ({"provider": "openai", "key": KEY}, "/model")):
        code, headers, page = visit(path, form, cookie=session)
        out += [str(headers), page]
        assert code in (200, 303, 400)
    out += [visit(p, cookie=session)[2] for p in ("/", "/model", f"/invoice/{bill}", "/check")]
    assert all(path != "/elsewhere" for path, _, _ in provider.seen)
    out += [caplog.text, *capfd.readouterr()]
    stored = [f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()]
    assert stored and not any(KEY.encode() in data for data in stored)
    assert not any(KEY in text for text in out)


def test_a_refused_key_is_not_kept(visit, provider):  # noqa: F811
    provider.status = 401
    status, cookie, page = sign(visit)
    assert (status, cookie, site.KEYS) == (400, "", {}) and "refused" in page


@pytest.mark.parametrize("key", ["", "short", "has space in it", "line\r\nX-Evil: 1234567", "k" * 600])
def test_a_key_that_cannot_be_one_is_never_sent(visit, provider, key):  # noqa: F811
    assert sign(visit, key=key)[0] == 400 and not provider.seen


def test_only_listed_providers_and_no_addresses(visit, provider):  # noqa: F811
    for name in ("http://169.254.169.254/", "ollama", ""):
        assert sign(visit, name)[0] == 400
    assert not provider.seen
    assert visit("/model", {"provider": "groq", "key": KEY}, origin="http://evil.example")[0] == 403


def test_forgetting_a_key(visit, provider):  # noqa: F811
    cookie = sign(visit)[1].split(";")[0]
    assert "Forget" in visit("/model", cookie=cookie)[2] and "Forget" not in visit("/model")[2]
    status, headers, _ = visit("/model", {"forget": "yes"}, cookie=cookie)
    assert status == 303 and site.KEYS == {} and b"set-cookie" in headers


def test_an_idle_key_is_forgotten(visit, provider, monkeypatch):  # noqa: F811
    cookie = sign(visit)[1].split(";")[0]
    later = site.time.monotonic() + site.IDLE + 1
    monkeypatch.setattr(site.time, "monotonic", lambda: later)
    assert "Forget" not in visit("/model", cookie=cookie)[2] and site.KEYS == {}


@pytest.mark.parametrize(("signed", "to"), [(True, ""), (True, "openai"), (False, "groq")])
def test_files_only_go_where_the_page_said(visit, provider, monkeypatch, signed, to):  # noqa: F811
    monkeypatch.setattr(model, "ready", lambda: pytest.fail("asked the local model"))
    visit("/")
    bill = waiting("RC-8817")
    cookie = sign(visit)[1].split(";")[0] if signed else None
    before = len(provider.seen)
    status, _, page = visit(f"/invoice/{bill}/ask", {"to": to}, cookie=cookie)
    assert status == 400 and "changed since you opened this" in page and len(provider.seen) == before


def test_a_busy_provider_leaves_the_question_open(visit, provider):  # noqa: F811
    visit("/")
    bill = waiting("RC-8817")
    cookie = sign(visit)[1].split(";")[0]
    provider.status = 429
    status, _, page = visit(f"/invoice/{bill}/ask", {"to": "groq"}, cookie=cookie)
    assert status == 400 and "limit" in page and "Ask the investigator first" in page
    assert not site.READING.locked()


@pytest.mark.parametrize("name", list(model.PROVIDERS))
def test_what_is_sent_to_a_provider(provider, name):
    said = model.hosted(name, KEY, [{"role": "user", "content": "hi"}], schema=agent.ANSWER)
    _, _, body = provider.seen[0]
    sent = body["response_format"]["json_schema"]
    assert said["content"] == '{"ok": true}' and body["model"] == model.PROVIDERS[name]["model"]
    assert sent["strict"] and "maxItems" not in json.dumps(sent)
    assert json.dumps(sent).count('"additionalProperties": false') == 3
    assert "additionalProperties" not in json.dumps(agent.ANSWER)


def test_each_run_is_capped(provider):
    with pytest.raises(model.Unavailable, match="too long"):
        model.hosted("groq", KEY, [{"role": "user", "content": "x" * 30_000}], schema=agent.ANSWER)
    assert not provider.seen
    provider.reply = provider.says('{"ok": tr', "length")
    with pytest.raises(model.Unavailable, match="cut off"):
        model.hosted("groq", KEY, [{"role": "user", "content": "x"}], schema=agent.ANSWER)


def test_every_case_fits_the_cap(provider, tmp_path):
    for case in cases.all_cases():
        conn = db.connect(tmp_path / f"{case['id']}.db")
        bill, _ = cases.load(conn, case)
        agent.one_call(conn, bill, chat=lambda messages, schema: (
            model.hosted("groq", KEY, messages, schema),
            {"content": json.dumps({"reason": "", "quotes": [], "action": "hold", "ask": "buyer",
                                    "order": "", "accepted": []})})[1])
        conn.close()
    assert len(provider.seen) == 20


def test_other_alphabets_count_for_more(provider):
    with pytest.raises(model.Unavailable, match="too long"):  # 9,000 characters, over 7,492 tokens
        model.hosted("groq", KEY, [{"role": "user", "content": "发" * 9_000}], schema=agent.ANSWER)
    assert not provider.seen


def test_a_deeply_nested_answer_is_refused_safely(provider):
    provider.reply = b"[" * 200_000
    with pytest.raises(model.Unavailable, match="could not read"):
        model.hosted("groq", KEY, [{"role": "user", "content": "x"}], schema=agent.ANSWER)
