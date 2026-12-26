"""The local model, through Ollama. Nothing leaves this computer."""

import json
import urllib.request

MODEL = "qwen3.5:4b-q4_K_M"
CONTEXT = 8192  # tokens for the prompt and the reply together
REPLY = 700
URL = "http://127.0.0.1:11434/api/"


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
