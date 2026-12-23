"""Run the official SDKs, unchanged, in a connected project against stand-in services.

The sample app below loads its `.env` like any other app. The first key of every service is
empty, limited or out of quota, so each call works only if QuotaMesh switches to the second.

    python -m pip install openai anthropic google-genai python-dotenv
    python scripts/integration_smoke.py

--python names another interpreter that has the SDKs.
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn

os.environ["QUOTAMESH_KEYCHAIN"] = "off"

from quotamesh import wiring
from quotamesh.app import create_app
from quotamesh.demo import made_up
from quotamesh.scan import read_pasted
from quotamesh.store import utc_now

APP = """
import asyncio
from dotenv import load_dotenv
load_dotenv()
import anthropic, openai
from google import genai

HI = [{"role": "user", "content": "Hi"}]
claude, gpt, gemini = anthropic.Anthropic(), openai.OpenAI(), genai.Client()
ask = dict(model="claude-haiku-4-5", max_tokens=9, messages=HI)

def claude_stream():
    with claude.messages.stream(**ask) as stream:
        return "".join(stream.text_stream)

def chat_stream():
    chunks = list(gpt.chat.completions.create(model="gpt-4o-mini", messages=HI, stream=True))
    assert all(chunk.choices for chunk in chunks), "an event the app did not ask for"
    return "".join(chunk.choices[0].delta.content or "" for chunk in chunks)

def responses_stream():
    events = gpt.responses.create(model="gpt-4o-mini", input="Hi", stream=True)
    return "".join(e.delta for e in events if e.type == "response.output_text.delta")

async def many():
    client = anthropic.AsyncAnthropic()
    replies = await asyncio.gather(*(client.messages.create(**ask) for _ in range(20)))
    return replies[-1].content[0].text if len(replies) == 20 else ""

G = dict(model="gemini-3.5-flash", contents="Hi")
for name, call in {
    "Claude": lambda: claude.messages.create(**ask).content[0].text,
    "Claude, streamed": claude_stream,
    "Claude, 20 at once": lambda: asyncio.run(many()),
    "OpenAI chat": lambda: gpt.chat.completions.create(
        model="gpt-4o-mini", messages=HI).choices[0].message.content,
    "OpenAI chat, streamed": chat_stream,
    "OpenAI responses": lambda: gpt.responses.create(model="gpt-4o-mini", input="Hi").output_text,
    "OpenAI responses, streamed": responses_stream,
    "Gemini": lambda: gemini.models.generate_content(**G).text,
    "Gemini, streamed": lambda: "".join(
        c.text for c in gemini.models.generate_content_stream(**G)),
}.items():
    assert call() == "Hello", name
    print(name, flush=True)
"""
EMPTY = {
    "anthropic": (400, {"type": "invalid_request_error", "message": "credit balance is too low"}),
    "openai": (429, {"code": "insufficient_quota", "message": "You exceeded your current quota"}),
    "gemini": (429, {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota"}),
}


class Pieces(httpx.AsyncByteStream):
    """A streamed reply that arrives in pieces which ignore the borders between events."""

    def __init__(self, body):
        self.body = body

    async def __aiter__(self):
        for start in range(0, len(self.body), 50):
            yield self.body[start : start + 50]


def stream(*events, done=False):
    body = b""
    for event in events:
        if "type" in event:
            body += b"event: " + event["type"].encode() + b"\n"
        body += b"data: " + json.dumps(event).encode() + b"\n\n"
    body += b"data: [DONE]\n\n" if done else b""
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Pieces(body))


def claude(body):
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": body["model"],
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }
    text = {"type": "text", "text": "Hello"}
    if not body.get("stream"):
        return httpx.Response(200, json=message | {"content": [text], "stop_reason": "end_turn"})
    return stream(
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": text | {"text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Hello"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    )


def chat(body):
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    common = {"id": "c", "created": 1, "model": body["model"]}
    if not body.get("stream"):
        choice = {"index": 0, "finish_reason": "stop"}
        choice["message"] = {"role": "assistant", "content": "Hello"}
        reply = common | {"object": "chat.completion", "choices": [choice], "usage": usage}
        return httpx.Response(200, json=reply)
    common["object"] = "chat.completion.chunk"
    asked = (body.get("stream_options") or {}).get("include_usage")
    return stream(
        common | {"choices": [{"index": 0, "delta": {"content": "Hello"}, "finish_reason": None}]},
        common | {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        *([common | {"choices": [], "usage": usage}] if asked else []),
        done=True,
    )


def responses(body):
    content = {"type": "output_text", "text": "Hello", "annotations": []}
    item = {"id": "m", "type": "message", "role": "assistant", "status": "completed"}
    reply = {
        "id": "r",
        "object": "response",
        "created_at": 1,
        "model": body["model"],
        "status": "completed",
        "output": [item | {"content": [content]}],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    }
    if not body.get("stream"):
        return httpx.Response(200, json=reply)
    delta = {"type": "response.output_text.delta", "delta": "Hello", "item_id": "m"}
    delta |= {"output_index": 0, "content_index": 0, "sequence_number": 1, "logprobs": []}
    return stream(delta, {"type": "response.completed", "response": reply, "sequence_number": 2})


def gemini(streamed):
    content = {"role": "model", "parts": [{"text": "Hello"}]}
    reply = {
        "candidates": [{"content": content, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
    }
    return stream(reply) if streamed else httpx.Response(200, json=reply)


def services(empty):
    def answer(request):
        headers, path = request.headers, request.url.path
        key = (
            headers.get("authorization", "").removeprefix("Bearer ")
            or headers.get("x-api-key")
            or headers.get("x-goog-api-key")
        )
        if key in empty:
            status, error = EMPTY[empty[key]]
            return httpx.Response(status, json={"error": error})
        if "enerateContent" in path:
            return gemini("streamGenerateContent" in path)
        body = json.loads(request.content)
        return {"/v1/messages": claude, "/v1/chat/completions": chat, "/v1/responses": responses}[
            path
        ](body)

    return answer


def run(python, root):
    makers = {
        "ANTHROPIC_API_KEY": lambda: made_up("sk-ant-" + "api03-", 93) + "AA",
        "OPENAI_API_KEY": lambda: made_up("sk-" + "proj-", 100),
        "GEMINI_API_KEY": lambda: made_up("AQ" + ".", 50),
    }
    first = {name: make() for name, make in makers.items()}
    project = root / "work/bot"
    project.mkdir(parents=True)
    env = project / ".env"
    env.write_text("".join(f"{name}={value}\n" for name, value in first.items()), encoding="utf-8")
    (project / "app.py").write_text(APP, encoding="utf-8")
    original = env.read_bytes()
    empty = dict(zip(first.values(), EMPTY, strict=True))
    app = create_app(root / "data", httpx.MockTransport(services(empty)))
    config = uvicorn.Config(app, host="127.0.0.1", port=0, access_log=False, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive(), "The local server did not start"
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    site = f"http://127.0.0.1:{port}"
    try:
        library = app.state.library
        library.scan_folder(library.add_folder(str(root / "work"))["id"])
        identifier = library.projects()[0]["id"]
        library.update_project(identifier, {"owner": "Company"})
        for make in makers.values():
            library.add_pasted(read_pasted(make()), "Company")
        library.store.set_setting("recovery_saved_at", utc_now())
        plan = wiring.plan_connect(library, identifier, site)
        wiring.connect(library, identifier, site, plan.version(library))
        # Only the project's own file may configure the SDKs.
        words = ("ANTHROPIC", "OPENAI", "GEMINI", "GOOGLE")
        clean = {k: v for k, v in os.environ.items() if not any(word in k for word in words)}
        clean["PYTHONPATH"] = ""
        # Importing the three SDKs alone can take a minute on a busy computer.
        result = subprocess.run(
            [python, "app.py"],
            cwd=project,
            env=clean,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr[-3000:]
        calls = result.stdout.splitlines()
        states = sorted(key["state"] for key in library.all_keys())
        assert states == ["limited", "no_credit", "no_credit"] + ["working"] * 3, states
        switched = [e["label"] for e in library.events() if e["kind"] == "switched"]
        # A short rate limit, as with Gemini here, is not worth telling the user about.
        assert sorted(switched) == ["Claude (2)", "OpenAI (2)"], switched
        project_usage = library.projects()[0]["usage"]
        assert project_usage["requests"] >= 28 and not project_usage["unknown_cost"], project_usage
        wiring.disconnect(library, identifier)
        assert env.read_bytes() == original, "Undo must give back the identical file"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    return calls


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable)
    python = parser.parse_args().python
    with TemporaryDirectory(prefix="quotamesh-sdk-", ignore_cleanup_errors=True) as directory:
        for call in run(python, Path(directory).resolve()):
            print(f"{call}: passed")
    print("Switching for all three services, usage and undo: passed")


if __name__ == "__main__":
    main()
