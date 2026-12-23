"""Live user stories against real Gemini and OpenAI (opt-in, budgeted).

Each test maps to a story in docs/user-stories.md and runs once per provider whose key is in
``.env``. A project file only ever holds a made-up key, which the real service rejects; the
real key is pasted into the vault, so QuotaMesh has to switch to it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

import pytest

from quotamesh.demo import made_up
from quotamesh.store import utc_now

from .helpers import (
    PROMPT_TEXT,
    Checks,
    contains_any,
    files_contain,
    openai_extra,
    parse_sse,
    require_answer,
)

pytestmark = pytest.mark.live

OWNER = "Live"


@dataclass(frozen=True)
class Kind:
    """How a project of one provider names things."""

    variable: str
    address_variable: str
    address_path: str
    made_up_prefix: str
    made_up_length: int


KINDS = {
    "gemini": Kind("GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL", "/px/gemini", "AI" + "za", 35),
    "openai": Kind("OPENAI_API_KEY", "OPENAI_BASE_URL", "/px/openai/v1", "sk-" + "proj-", 100),
}


def request_for(provider: str, model: str, token: str, *, stream: bool):
    """(path, headers, body) as the service's own SDK would send it, with a small output cap."""
    if provider == "gemini":
        method = "streamGenerateContent?alt=sse" if stream else "generateContent"
        body = {
            "contents": [{"role": "user", "parts": [{"text": PROMPT_TEXT}]}],
            "generationConfig": {"maxOutputTokens": 256},
        }
        return f"/px/gemini/v1beta/models/{model}:{method}", {"x-goog-api-key": token}, body
    body = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT_TEXT}],
        "max_completion_tokens": 64,
        **openai_extra(model),
    }
    if stream:
        body["stream"] = True
    return "/px/openai/v1/chat/completions", {"Authorization": "Bearer " + token}, body


async def test_a_real_key_checks_as_working(gateway, provider, real_key, provider_health):
    """A pasted key is checked and reported as working.

    Provider calls: one free listing; OpenAI also answers one one-token request.
    """
    provider_health.require(provider)
    identifier = await gateway.paste(KINDS[provider].variable, real_key, OWNER)
    result = await gateway.api("POST", f"/api/keys/{identifier}/check")
    if result["state"] in {"no_credit", "limited"}:
        provider_health.disable(provider, f"{provider} reports the key as {result['state']}")
    assert result["state"] == "working", f"the check said {result['state']} ({result['reason']})"
    checks = Checks()
    [key] = (await gateway.state())["keys"]
    checks(key["service"] == provider, f"the key was recognised as {provider}")
    checks(key["state"] == "working" and key["checked_at"], "the dashboard shows it as working")
    paid = 1 if provider == "openai" else 0
    checks(gateway.transport.posts == paid, f"the check made {paid} paid requests")
    checks.verify()


async def test_a_connected_project_moves_to_the_real_key(
    gateway, provider, real_key, model, provider_health, tmp_path, caplog
):
    """Connect a project, let its own key fail, be served by the same owner's key, then Undo.

    Provider calls: three generations, the first of them refused (made-up key).
    """
    provider_health.require(provider)
    caplog.set_level(logging.DEBUG)
    kind, checks = KINDS[provider], Checks()
    own = made_up(kind.made_up_prefix, kind.made_up_length)
    env = tmp_path / "work" / "acme-shop" / ".env"
    env.parent.mkdir(parents=True)
    original = f"# Acme shop\nPORT=3000\n{kind.variable}={own}\n".encode()
    env.write_bytes(original)

    await gateway.api("POST", "/api/folders", json={"paths": [str(tmp_path / "work")]})
    [project] = (await gateway.state())["projects"]
    address = f"/api/projects/{project['id']}"
    await gateway.api("PATCH", address, json={"owner": OWNER})
    real = await gateway.paste(kind.variable, real_key, OWNER)
    # Connect asks for a recovery file, which only a signed-in browser can make.
    gateway.app.state.store.set_setting("recovery_saved_at", utc_now())
    plan = await gateway.api("GET", address + "/connect")
    await gateway.api("POST", address + "/connect", json={"version": plan["version"]})

    connected = env.read_text(encoding="utf-8")
    lines = dict(line.split("=", 1) for line in connected.splitlines() if "=" in line)
    token = lines[kind.variable]
    checks(token.startswith("sk-qm-"), "the file holds a project token")
    checks(
        lines.get(kind.address_variable, "").endswith(kind.address_path),
        f"{kind.address_variable} points to QuotaMesh",
    )
    checks(own not in connected, "the file no longer holds its own key")
    checks(not contains_any(connected, [real_key.reveal().strip()]), "no real key in the file")

    plain = await gateway.call(*request_for(provider, model, token, stream=False))
    require_answer(plain, provider, provider_health)
    reply = plain.json()
    checks(reply.get("candidates" if provider == "gemini" else "choices"), "a reply came back")
    state = await gateway.state()
    keys = {key["id"]: key for key in state["keys"]}
    label = keys[real]["label"]
    checks(plain.headers.get("x-quotamesh-key") == label, "the pasted key answered")
    checks(
        [key["state"] for identifier, key in keys.items() if identifier != real] == ["rejected"],
        "the made-up key is marked rejected",
    )
    switched = [event for event in state["events"] if event["kind"] == "switched"]
    checks([event["label"] for event in switched] == [label], "Home reports the switch")
    checks(gateway.transport.posts == 2, "one refused and one answered generation")

    streamed = await gateway.call(*request_for(provider, model, token, stream=True))
    require_answer(streamed, provider, provider_health)
    events = parse_sse(streamed.text)
    checks(not events.errors, "the stream carried no error event")
    if provider == "gemini":
        checks(any(chunk.get("candidates") for chunk in events.chunks), "the stream had a reply")
    else:
        checks(events.done, "the stream ended with [DONE]")
        checks(events.text, "the stream delivered text")
        checks(
            all(chunk.get("choices") for chunk in events.chunks),
            "the usage event QuotaMesh asked for is taken out again",
        )
    checks(gateway.transport.posts == 3, "the rejected key was not tried again")

    [project] = (await gateway.state())["projects"]
    usage = project["usage"] or {}
    checks(usage.get("requests") == 3, "usage counts all three attempts")
    checks((usage.get("input_tokens") or 0) > 0, "input tokens were recorded")
    checks((usage.get("output_tokens") or 0) > 0, "output tokens were recorded")

    await gateway.api("POST", address + "/disconnect")
    checks(env.read_bytes() == original, "Undo gives back the identical file")

    secrets = [real_key.reveal().strip()]
    said = json.dumps(plan) + "".join(gateway.replies)
    checks(not contains_any(said, secrets), "no reply holds the real key")
    checks(not contains_any(caplog.text, secrets), "no log line holds the real key")
    checks(not files_contain(gateway.data_dir, secrets), "no data file holds the real key")
    checks(not files_contain(tmp_path / "work", secrets), "no project file holds the real key")
    checks(not files_contain(gateway.data_dir, [PROMPT_TEXT]), "no prompt is stored")
    checks.verify()
