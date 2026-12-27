"""Every model call: the local one through Ollama, or a listed provider with a person's own key.

`chat` never leaves this computer. `hosted` sends the prompt to that provider.
"""

import http.client
import json
import re
import urllib.error
import urllib.request

MODEL = "qwen3.5:4b-q4_K_M"
CONTEXT = 8192  # tokens for the prompt and the reply together
REPLY = 700
URL = "http://127.0.0.1:11434/api/"

HOSTED_REPLY = 2000  # room for the reasoning these models do before they answer
CHARS = 2.8  # characters per token. The densest case file measured 3.02
# The only addresses a key can go to. Links, models and prices (US dollars per million tokens in
# and out) were checked on 2026-12-27. Gemini's price is the one from 1 January 2027.
PROVIDERS = {
    "groq": {"name": "Groq", "model": "openai/gpt-oss-120b", "price": (0.33, 0.71), "free": True,
             "url": "https://api.groq.com/openai/v1/chat/completions",
             "keys": "https://console.groq.com/keys",
             "data": "Groq says it does not keep prompts by default, but may log some for up to "
                     "30 days to look into faults or abuse."},
    "gemini": {"name": "Google Gemini", "model": "gemini-3.8-flash", "price": (1.50, 7.50),
               "free": True,
               "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
               "keys": "https://aistudio.google.com/apikey",
               "data": "On the free tier Google uses what you send to improve its products, and "
                       "people may read it. Use it only for invented invoices."},
    "openai": {"name": "OpenAI", "model": "gpt-6-luna", "price": (0.10, 0.50), "free": False,
               "url": "https://api.openai.com/v1/chat/completions",
               "keys": "https://platform.openai.com/api-keys", "extra": {"store": False},
               "data": "OpenAI says it does not train on this, and keeps logs for up to 30 days."},
}
for _known in PROVIDERS.values():  # the most one question can cost
    _known["cost"] = ((CONTEXT - REPLY) * _known["price"][0]
                      + HOSTED_REPLY * _known["price"][1]) / 1_000_000


class Unavailable(Exception):
    """A provider did not answer. The message is safe to show: never the key or its own words."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):  # following one would send the key to another address
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


def post(path, body=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(URL + path, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def ready():
    """Whether Ollama is running here and has the model."""
    try:
        return any(m["name"] == MODEL for m in post("tags", timeout=3)["models"])
    except (OSError, ValueError, KeyError):
        return False


def chat(messages, tools=None, schema=None, timeout=60):
    """One reply: {"content", "tool_calls"}. With `schema` the content is JSON of that shape."""
    body = {"model": MODEL, "stream": False, "think": False, "messages": messages,
            "options": {"temperature": 0, "seed": 1, "num_ctx": CONTEXT, "num_predict": REPLY}}
    if tools:
        body["tools"] = tools
    if schema:
        body["format"] = schema
    reply = post("chat", body, timeout)
    if reply.get("prompt_eval_count", 0) + REPLY > CONTEXT:
        raise ValueError("the prompt is too long, so part of it may have been cut")
    return reply["message"]


def _strict(schema):
    """The schema as strict mode wants it. `maxItems` goes, as not every provider lists it."""
    if isinstance(schema, list):
        return [_strict(part) for part in schema]
    if not isinstance(schema, dict):
        return schema
    closed = {"additionalProperties": False} if schema.get("type") == "object" else {}
    return {k: _strict(v) for k, v in schema.items() if k != "maxItems"} | closed


def hosted(provider, key, messages, schema):
    """One JSON reply from a listed provider, in the same form as `chat`."""
    known = PROVIDERS[provider]
    name = known["name"]
    if not re.fullmatch(r"[!-~]{16,300}", key):  # a stray line break would end up in an error
        raise Unavailable("That does not look like an API key.")
    text = "".join(m["content"] for m in messages)
    plain = sum(c.isascii() for c in text)
    # A token is at least one byte, so other alphabets are counted by the byte: never too low.
    if plain / CHARS + len(text.encode()) - plain > CONTEXT - REPLY:
        raise Unavailable("This invoice is too long to send.")
    body = {"model": known["model"], "messages": messages, "reasoning_effort": "low",
            "max_completion_tokens": HOSTED_REPLY, "response_format": {
                "type": "json_schema", "json_schema": {
                    "name": "answer", "strict": True, "schema": _strict(schema)}},
            **known.get("extra", {})}
    request = urllib.request.Request(known["url"], json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": f"Bearer {key}",
        "User-Agent": "ap-exception-desk"})
    # `from None` and fixed sentences: a provider's own error can repeat the key.
    try:
        with OPENER.open(request, timeout=60) as response:
            choice = json.loads(response.read(1_000_000))["choices"][0]
            content, ending = choice["message"]["content"], choice.get("finish_reason")
    except urllib.error.HTTPError as error:
        error.close()
        raise Unavailable({
            400: f"{name} refused the request. The key may be wrong.",
            401: f"{name} refused the key.", 403: f"{name} refused the key.",
            402: f"{name} says the account has no credit.",
            413: f"This invoice is over the size limit of your {name} plan.",
            429: f"You have reached the limit of your {name} plan. Wait a little, then ask again.",
        }.get(error.code, f"{name} answered with error {error.code}. Try again later.")) from None
    except (OSError, http.client.HTTPException):
        raise Unavailable(f"Could not reach {name}. Try again later.") from None
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        raise Unavailable(f"{name} sent an answer we could not read.") from None
    if ending == "length":
        raise Unavailable(f"The answer from {name} was cut off. Ask again.")
    if not isinstance(content, str) or not content:
        raise Unavailable(f"{name} gave no answer.")
    return {"content": content}


def try_key(provider, key):
    """Raises Unavailable unless the key works for the kind of question we ask."""
    hosted(provider, key, [{"role": "user", "content": "Reply with ok set to true."}],
           {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]})
