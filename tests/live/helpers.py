"""Budget, privacy and protocol helpers for the opt-in live suite.

Nothing here logs or prints request bodies, response bodies, headers or key material.
Failure messages carry only statuses, error codes and short descriptions. Real keys travel as
``Secret`` objects, so a traceback that shows arguments shows no value.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import re
import shutil
import tempfile
import threading
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from quotamesh.envfile import Secret

PROVIDER_HOSTS = {"api.openai.com": "openai", "generativelanguage.googleapis.com": "gemini"}
# The only requests that may spend: everything else must be a free model listing.
GENERATION_PATHS = {
    "openai": re.compile(r"/v1/chat/completions$"),
    "gemini": re.compile(r"/v1beta/models/[^/:]+:(generateContent|streamGenerateContent)$"),
}
# Largest output-token cap the suite may send; every generation must carry one.
TOKEN_LIMITS = {"openai": 64, "gemini": 256}
GEMINI_SPACING_S = 5.0
PROMPT_TEXT = "Reply with the single word OK."
# The provider answered, but has nothing left to give right now.
NO_CAPACITY = {402, 429, 503, 529}


class BudgetExceeded(RuntimeError):
    """The suite tried to exceed its call budget or send an uncapped generation request.

    Deliberately not an OSError or httpx error, so QuotaMesh can never mistake it for a
    network failure and carry on with another request.
    """


class LiveBudget:
    """Session-wide generation budget shared by every app the suite creates."""

    def __init__(self, limits: dict[str, int]):
        self.limits = dict(limits)
        self.posts = dict.fromkeys(limits, 0)
        self.listings = dict.fromkeys(limits, 0)
        self.statuses: dict[str, dict[int, int]] = {provider: {} for provider in limits}
        self._next_gemini = 0.0
        self._lock = threading.Lock()

    def reserve(self, provider: str) -> float:
        """Count one generation and return how long to wait before sending it."""
        with self._lock:
            if self.posts[provider] >= self.limits[provider]:
                raise BudgetExceeded(
                    f"{provider} live budget of {self.limits[provider]} generations is spent"
                )
            self.posts[provider] += 1
            if provider != "gemini":
                return 0.0
            now = time.monotonic()
            slot = max(now, self._next_gemini)
            self._next_gemini = slot + GEMINI_SPACING_S
            return slot - now

    def record(self, provider: str, status: int) -> None:
        with self._lock:
            self.statuses[provider][status] = self.statuses[provider].get(status, 0) + 1

    def listing(self, provider: str) -> None:
        with self._lock:
            self.listings[provider] += 1

    def summary(self) -> str:
        with self._lock:
            parts = []
            for provider, limit in self.limits.items():
                statuses = ", ".join(
                    f"{status}x{count}" for status, count in sorted(self.statuses[provider].items())
                )
                parts.append(
                    f"{provider}: {self.posts[provider]}/{limit} generations"
                    f" [{statuses or 'none'}], {self.listings[provider]} model listings"
                )
            return "; ".join(parts)


def check_token_cap(provider: str, body: bytes) -> None:
    """Refuse a generation request that does not cap its output tokens."""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise BudgetExceeded("generation request body is not JSON") from None
    if provider == "gemini":
        config = payload.get("generationConfig") or {}
        caps = [config["maxOutputTokens"]] if "maxOutputTokens" in config else []
    else:
        names = ("max_completion_tokens", "max_tokens")
        caps = [payload[name] for name in names if name in payload]
    limit = TOKEN_LIMITS[provider]
    if not caps or not all(
        isinstance(cap, int) and not isinstance(cap, bool) and 0 < cap <= limit for cap in caps
    ):
        raise BudgetExceeded(f"{provider} generations must cap their output at {limit} tokens")


class CountingTransport(httpx.AsyncBaseTransport):
    """Upstream transport for live apps: budgets, caps and paces real provider calls."""

    def __init__(self, inner: httpx.AsyncBaseTransport, budget: LiveBudget):
        self.inner = inner
        self.budget = budget
        self.posts = 0  # generations sent by this app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        provider = PROVIDER_HOSTS.get(request.url.host or "")
        if provider is None:
            raise BudgetExceeded("the live suite only contacts OpenAI and Gemini")
        path = request.url.path
        if request.method == "GET" and path.endswith("/models"):
            self.budget.listing(provider)
            return await self.inner.handle_async_request(request)
        if request.method != "POST" or not GENERATION_PATHS[provider].search(path):
            raise BudgetExceeded("the live suite sends only model listings and capped generations")
        check_token_cap(provider, request.content)
        wait = self.budget.reserve(provider)
        self.posts += 1
        if wait > 0:
            await asyncio.sleep(wait)
        response = await self.inner.handle_async_request(request)
        self.budget.record(provider, response.status_code)
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


class ProviderHealth:
    """Remembers providers that ran out of capacity so later tests skip instead of spending."""

    def __init__(self) -> None:
        self.reasons: dict[str, str] = {}

    def require(self, provider: str) -> None:
        if reason := self.reasons.get(provider):
            pytest.skip(reason)

    def disable(self, provider: str, reason: str) -> None:
        self.reasons[provider] = reason
        pytest.skip(reason)


class Checks:
    """Soft assertions: one expensive live run reports every unmet expectation at once.

    Conditions are evaluated before the call, so a failure never prints what was compared.
    """

    def __init__(self) -> None:
        self.failed: list[str] = []

    def __call__(self, condition: Any, description: str) -> bool:
        if not condition:
            self.failed.append(description)
        return bool(condition)

    def verify(self) -> None:
        assert not self.failed, "Unmet expectations:\n- " + "\n- ".join(self.failed)


@dataclass
class ServerSentEvents:
    chunks: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    done: bool = False

    @property
    def text(self) -> str:
        """The reply text of an OpenAI chat stream."""
        return "".join(
            (choice.get("delta") or {}).get("content") or ""
            for chunk in self.chunks
            for choice in chunk.get("choices") or []
        )


def parse_sse(text: str) -> ServerSentEvents:
    result = ServerSentEvents()
    for block in re.split(r"\r?\n\r?\n", text):
        lines = block.splitlines()
        data = "\n".join(line[5:].lstrip() for line in lines if line.startswith("data:"))
        event = next((line[6:].strip() for line in lines if line.startswith("event:")), None)
        if not data:
            continue
        if data == "[DONE]":
            result.done = True
            continue
        try:
            payload = json.loads(data)
        except ValueError:
            result.errors.append("malformed event")
            continue
        if event == "error" or (isinstance(payload, dict) and "error" in payload):
            error = payload.get("error") if isinstance(payload, dict) else None
            result.errors.append(str((error or {}).get("type", "error")))
            continue
        if isinstance(payload, dict):
            result.chunks.append(payload)
    return result


def error_code(response: httpx.Response) -> str | None:
    """Return an error code from an OpenAI or Gemini error body."""
    try:
        body = response.json()
    except ValueError:
        return None
    if isinstance(body, list) and body and isinstance(body[0], dict):
        body = body[0]
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return None
    code = error.get("code") or error.get("status") or error.get("type")
    return None if code is None else str(code)


def contains_any(text: str, values: list[str]) -> bool:
    return any(value and value in text for value in values)


def files_contain(directory: Path, values: list[str]) -> bool:
    """True when any file below directory contains one of the values (bytes compare)."""
    needles = [value.encode() for value in values if len(value) >= 8]
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if any(needle in data for needle in needles):
            return True
    return False


def openai_extra(model: str) -> dict[str, str]:
    """GPT-5 models spend output tokens on reasoning unless asked not to."""
    return {"reasoning_effort": "minimal"} if model.startswith("gpt-5") else {}


def choose_openai_model(ids: list[str]) -> str | None:
    return next((m for m in ("gpt-4.1-nano", "gpt-4o-mini", "gpt-5-nano") if m in ids), None)


GEMINI_SKIP = re.compile(
    r"image|tts|live|audio|embedding|veo|imagen|exp|robotics|computer|thinking"
)


def _gemini_version(name: str) -> float:
    match = re.match(r"gemini-(\d+(?:\.\d+)?)", name)
    return float(match.group(1)) if match else 0.0


def choose_gemini_model(ids: list[str]) -> str | None:
    """Newest non-preview flash-lite, then flash; preview builds only as a last resort."""
    bare = sorted({identifier.removeprefix("models/") for identifier in ids})
    for preview in (False, True):
        for family in ("flash-lite", "flash"):
            pool = [
                name
                for name in bare
                if name.startswith("gemini-")
                and family in name
                and (family != "flash" or "flash-lite" not in name)
                and not GEMINI_SKIP.search(name)
                and ("preview" in name) == preview
            ]
            if pool:
                return max(pool, key=lambda name: (_gemini_version(name), -len(name)))
    return None


def list_models(provider: str, secret: Secret) -> list[str]:
    """One free model listing directly from the provider, to pick an inexpensive model."""
    if provider == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000"
        headers = {"x-goog-api-key": secret.reveal().strip()}
    else:
        url = "https://api.openai.com/v1/models"
        headers = {"Authorization": "Bearer " + secret.reveal().strip()}
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
        response = client.get(url, headers=headers)
    if response.status_code != 200:
        pytest.skip(f"{provider} model listing failed with HTTP {response.status_code}")
    body = response.json()
    rows = body.get("models" if provider == "gemini" else "data") or []
    key = "name" if provider == "gemini" else "id"
    return [row[key] for row in rows if isinstance(row, dict) and isinstance(row.get(key), str)]


def is_quotamesh_checkout(directory: Path) -> bool:
    try:
        return 'name = "quotamesh"' in (directory / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return False


def worktree_main_root(directory: Path) -> Path | None:
    """For a linked git worktree, return the main checkout that owns it."""
    marker = directory / ".git"
    if not marker.is_file():
        return None
    try:
        text = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    gitdir = Path(text[len("gitdir:") :].strip())
    if not gitdir.is_absolute():
        gitdir = (directory / gitdir).resolve()
    # <main checkout>/.git/worktrees/<name>
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
        return gitdir.parent.parent.parent
    return None


def find_env_file(start: Path) -> Path | None:
    """QM_ENV_FILE, else the .env of the enclosing QuotaMesh checkout or its main worktree."""
    override = os.environ.get("QM_ENV_FILE")
    if override:
        return Path(override).expanduser()
    for directory in (start, *start.parents):
        if not is_quotamesh_checkout(directory):
            continue
        if (directory / ".env").is_file():
            return directory / ".env"
        main = worktree_main_root(directory)
        if main is not None and (main / ".env").is_file():
            return main / ".env"
    return None


def remove_data_dir(path: Path) -> None:
    """Delete a temporary data directory, retrying while Windows releases file handles."""
    for _ in range(25):
        gc.collect()  # unreachable connections release their files when collected
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.2)
    warnings.warn(f"could not delete live data directory {path}; delete it manually", stacklevel=2)


@contextmanager
def live_data_dir() -> Iterator[Path]:
    """A temporary QuotaMesh data directory that is deleted afterwards (or reported)."""
    path = Path(tempfile.mkdtemp(prefix="quotamesh-live-"))
    try:
        yield path
    finally:
        remove_data_dir(path)


class LiveGateway:
    """An in-process QuotaMesh driven through httpx.ASGITransport."""

    def __init__(self, app, client: httpx.AsyncClient, transport: CountingTransport, data_dir):
        self.app = app
        self.client = client
        self.transport = transport
        self.data_dir = Path(data_dir)
        self.auth = {"Authorization": "Bearer " + app.state.cli_key}
        self.replies: list[str] = []  # everything QuotaMesh sent back, for the leak check

    def _keep(self, response: httpx.Response) -> httpx.Response:
        self.replies.append(str(response.headers.multi_items()) + response.text)
        return response

    async def api(self, method: str, path: str, *, json=None) -> Any:
        """A dashboard request, signed with the command line's key."""
        response = self._keep(
            await self.client.request(method, path, json=json, headers=self.auth)
        )
        assert response.status_code in (200, 201), (
            f"{method} {path} returned HTTP {response.status_code} ({error_code(response)})"
        )
        return response.json()

    async def state(self) -> dict[str, Any]:
        return await self.api("GET", "/api/state")

    async def paste(self, variable: str, secret: Secret, owner: str) -> int:
        """Save a real key the way a user pastes it. It is stored only in the encrypted vault."""
        response = self._keep(
            await self.client.post(
                "/api/keys",
                json={"text": f"{variable}={secret.reveal().strip()}", "owner": owner},
                headers=self.auth,
            )
        )
        assert response.status_code == 201, f"pasting a key returned HTTP {response.status_code}"
        added = response.json()["added"]
        assert len(added) == 1, "the pasted line was not saved as one new key"
        return added[0]

    async def call(self, path: str, headers: dict[str, str], body: dict) -> httpx.Response:
        """A request from a connected app."""
        return self._keep(await self.client.post(path, json=body, headers=headers))


def require_answer(response: httpx.Response, provider: str, health: ProviderHealth) -> None:
    """Pass on success; skip the provider when it has no capacity; fail otherwise."""
    if response.status_code < 400:
        return
    code = error_code(response)
    if response.status_code in NO_CAPACITY:
        health.disable(
            provider,
            f"{provider} has no capacity now (HTTP {response.status_code}, {code}); "
            "its remaining tests are skipped",
        )
    pytest.fail(f"{provider} call was not answered: HTTP {response.status_code} ({code})")
