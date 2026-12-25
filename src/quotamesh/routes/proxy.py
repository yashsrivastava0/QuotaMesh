"""Give connected projects a working key: ``/px/<service>/<path>``.

A project sends its local token. QuotaMesh swaps it for one of the project owner's keys and
forwards the call to that service unchanged, so any API the service has keeps working. When a key
turns out to be empty, limited or rejected, the next one is tried, but only before a single byte
of the answer has been passed on.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from quotamesh.check import Result, judge
from quotamesh.config import registry
from quotamesh.engine.classify import Outcome, classify, error_status
from quotamesh.engine.select import quota_key
from quotamesh.lifecycle import until_disconnected
from quotamesh.metering import Meter, reservation
from quotamesh.recognize import TOKEN_PREFIX
from quotamesh.routes.gateway import _record_attempt, _sse_end, safe_header
from quotamesh.services import Service, services
from quotamesh.store import utc_now

router = APIRouter()
MAX_BODY = 64 * 1024 * 1024
MAX_ERROR = 1024 * 1024
MAX_FIRST_EVENT = 256 * 1024
MAX_JSON_COPY = 32 * 1024 * 1024
PROBE_EVERY = 60  # seconds before a key that is known to be blocked may be tried again
PROBES = 2  # such tries in one request
STREAM_IDLE = 600  # seconds a reply may send nothing before it is given up
BUSY_AGAIN = 5  # seconds, when running calls may use up a spending limit
ANSWER_TOKENS = 4096  # assumed for a call that does not say how long its answer may be
BLOB_TOKENS = 2000  # about what one attached picture or file costs
# A long run of base64 is an attached file, which is not billed by its letters.
BLOB = re.compile(rb"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{4000,}")
KEY_HEADERS = ("x-api-key", "x-goog-api-key", "api-key")
HOP_BY_HOP = frozenset(
    [
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    ]
)
# Cookies and origin headers belong to the local page, never to the service.
NOT_SENT = HOP_BY_HOP | {
    "host",
    "content-length",
    "accept-encoding",
    "authorization",
    "cookie",
    "expect",
    "origin",
    "referer",
    *KEY_HEADERS,
}
NOT_RETURNED = HOP_BY_HOP | {"content-encoding", "content-length", "set-cookie", "date", "server"}
# What another key may solve. Anything else is about the request or the service itself.
KEY_PROBLEMS = {
    "auth",
    "funds_or_account",
    "region_blocked",
    "rate_limit",
    "daily_quota",
    "model_access",
}
ERROR_TYPES = {  # status: (Claude, Gemini, everybody else)
    401: ("authentication_error", "UNAUTHENTICATED", "invalid_api_key"),
    402: ("billing_error", "FAILED_PRECONDITION", "insufficient_quota"),
    404: ("not_found_error", "NOT_FOUND", "not_found"),
    413: ("request_too_large", "INVALID_ARGUMENT", "request_too_large"),
    429: ("rate_limit_error", "RESOURCE_EXHAUSTED", "rate_limit_exceeded"),
    502: ("api_error", "UNAVAILABLE", "upstream_error"),
}


def problem(service: str, status: int, message: str, retry_after: float | None = None) -> Response:
    """An error in the shape the service's own SDK understands."""
    claude, gemini, other = ERROR_TYPES[status]
    if service == "anthropic":
        body = {"type": "error", "error": {"type": claude, "message": message}}
    elif service == "gemini":
        body = {"error": {"code": status, "message": message, "status": gemini}}
    else:
        body = {"error": {"message": message, "type": other, "param": None, "code": other}}
    soon = status == 502 or (retry_after is not None and retry_after <= 60)
    headers = {"x-should-retry": str(soon).lower()}
    if retry_after is not None:
        headers["retry-after"] = str(max(1, math.ceil(retry_after)))
    return JSONResponse(body, status_code=status, headers=headers)


# --- Reading the request -------------------------------------------------------------------


def find_token(request: Request) -> tuple[str, str] | None:
    """The project's token and where it was: a header name, or ``query``."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and value.strip().startswith(TOKEN_PREFIX):
        return value.strip(), "authorization"
    for name in KEY_HEADERS:
        if request.headers.get(name, "").startswith(TOKEN_PREFIX):
            return request.headers[name], name
    if request.query_params.get("key", "").startswith(TOKEN_PREFIX):
        return request.query_params["key"], "query"
    return None


def key_headers(place: str, secret: str) -> dict[str, str]:
    if place == "authorization":
        return {"authorization": "Bearer " + secret}
    # Only Google accepts keys in the address; its header does the same without exposing the key.
    return {"x-goog-api-key" if place == "query" else place: secret}


def upstream_url(request: Request, service: Service) -> str | None:
    """The same path and query on the service, byte for byte apart from a token in the query.

    None unless the address names the service plainly and the result still leads to the service.
    The path stays percent-encoded here, so an encoded character in the name would shift where it
    is cut and could move the rest of it into the host, and the key with it.
    """
    raw = request.scope.get("raw_path") or request.url.path.encode()
    path, prefix = raw.decode("latin-1").split("?")[0], "/px/" + service.id
    if path != prefix and not path.startswith(prefix + "/"):
        return None
    path = path[len(prefix) :] or "/"
    if service.id == "anthropic" and not path.startswith("/v1"):
        path = "/v1" + path  # Some clients expect the version to be part of the base address.
    query = "&".join(
        part
        for part in request.url.query.split("&")
        if part and not part.startswith("key=" + TOKEN_PREFIX)
    )
    url = service.proxy.upstream + path + ("?" + query if query else "")
    try:
        wanted, made = httpx.URL(service.proxy.upstream), httpx.URL(url)
    except httpx.InvalidURL:
        return None
    same = (made.scheme, made.host, made.port, made.userinfo) == (
        wanted.scheme,
        wanted.host,
        wanted.port,
        wanted.userinfo,
    )
    return url if same else None


@dataclass(frozen=True)
class Call:
    """One incoming request, ready to be sent with any key."""

    url: str
    headers: dict[str, str]
    body: bytes
    model: str
    streamed: bool
    counted: bool  # usage was requested on the client's behalf, so its event is taken out again
    billable: bool
    answer_tokens: int  # the longest answer the call allows, over all its choices


def answer_tokens(payload: dict[str, Any]) -> int:
    config = payload.get("generationConfig")
    config = config if isinstance(config, dict) else {}

    def count(value, most: int) -> int:
        return min(value, most) if type(value) is int and value > 0 else 0

    names = ("max_tokens", "max_completion_tokens", "max_output_tokens")
    asked = [payload.get(name) for name in names] + [config.get("maxOutputTokens")]
    longest = max(count(value, 10_000_000) for value in asked) or ANSWER_TOKENS
    return longest * (count(payload.get("n") or config.get("candidateCount"), 128) or 1)


def input_tokens(body: bytes) -> int:
    """A rough count, four letters to a token, for money that is set aside."""
    text, blobs = BLOB.subn(b"", body)
    return len(text) // 4 + blobs * BLOB_TOKENS


async def read_call(request: Request, service: Service, url: str) -> Call | None:
    """None when the body is too large."""
    buffer = bytearray()
    async for chunk in request.stream():
        buffer.extend(chunk)
        if len(buffer) > MAX_BODY:
            return None
    body, payload = bytes(buffer), None
    if body and "json" in request.headers.get("content-type", ""):
        try:
            payload = (
                await run_in_threadpool(json.loads, body)
                if len(body) > 1_000_000
                else json.loads(body)
            )
        except (ValueError, RecursionError):
            payload = None  # The service explains what is wrong with it.
    payload = payload if isinstance(payload, dict) else {}
    path = request.url.path
    named = re.search(r"/models/([^/:?]+)", path)
    model = payload.get("model") if isinstance(payload.get("model"), str) else ""
    model = (model or (unquote(named.group(1)) if named else "")).removeprefix("models/")[:200]
    # OpenAI reports the usage of a streamed chat only when asked, and credit tracking needs it.
    # The request is otherwise left exactly as it was written.
    legacy = registry().get(service.id)
    counted = (
        path.endswith("/chat/completions")
        and payload.get("stream") is True
        and "stream_options" not in payload
        and legacy is not None
        and legacy.stream_usage == "inject"
        and body.lstrip()[:1] == b"{"
    )
    if counted:
        body = body.lstrip().replace(b"{", b'{"stream_options":{"include_usage":true},', 1)
    headers = {k: v for k, v in request.headers.items() if k not in NOT_SENT}
    headers["accept-encoding"] = "identity"
    return Call(
        url=url,
        headers=headers,
        body=body,
        model=model,
        streamed=payload.get("stream") is True or ":streamGenerateContent" in path,
        counted=counted,
        billable=request.method == "POST"
        and not path.endswith(("/count_tokens", ":countTokens", "/files")),
        answer_tokens=answer_tokens(payload),
    )


# --- Choosing a key ------------------------------------------------------------------------


@dataclass
class Choice:
    key: dict[str, Any]
    blocked: str | None = None  # limited, no_credit, rejected or blocked
    until: datetime | None = None
    daily: bool = False


ORDER = {"limited": 0, "no_credit": 1, "blocked": 2, "rejected": 3}


def choices(app, project: dict[str, Any], service: Service, model: str) -> list[Choice]:
    """Every key this project may use, with what is known to be wrong with it right now."""
    library, now = app.state.library, datetime.now(UTC)
    keys = library.keys_for(project, service.id)
    limits = library.limits([quota_key(key) for key in keys], model, now)
    result = []
    for key in keys:
        limit = limits.get(quota_key(key))
        if key["status"] == "INVALID":
            result.append(Choice(key, "rejected"))
        elif key["status"] != "ACTIVE":
            region = key["status_reason"] == "region_blocked"
            result.append(Choice(key, "blocked" if region else "no_credit"))
        elif limit:
            until = datetime.fromisoformat(limit["until"])
            result.append(Choice(key, "limited", until, limit["reason"] == "daily_quota"))
        else:
            result.append(Choice(key))
    return result


def attempt_order(app, options: list[Choice], model: str) -> list[Choice]:
    """Usable keys, then a few blocked ones whose last try was long enough ago.

    The second part means a recharge or an early reset is noticed by the next request instead of
    the next check. A lone key is always tried, so connecting it never makes things worse.
    """
    refused, probed, clock = app.state.refused, app.state.probed, time.monotonic()
    usable = [c for c in options if not c.blocked]
    usable.sort(key=lambda c: refused.get((c.key["id"], model), 0) > clock)
    waiting = [
        c
        for c in options
        if c.blocked
        and (len(options) == 1 or clock - probed.get((c.key["id"], model), -math.inf) > PROBE_EVERY)
    ]
    waiting.sort(key=lambda c: (ORDER[c.blocked], c.until or datetime.max.replace(tzinfo=UTC)))
    return usable + waiting[:PROBES]


def learn(app, choice: Choice, model: str, outcome: Outcome, reply: Reply) -> None:
    """Remember what a reply says about the key, for the next request and for the dashboard."""
    library, key, now = app.state.library, choice.key, datetime.now(UTC)
    target = {"quota_group": quota_key(key), "model": model}
    if outcome.kind == "ok":
        if choice.blocked == "limited":
            library.clear_limit(target["quota_group"], model)
        elif choice.blocked:
            library.record_check(key["id"], key["digest"], Result("working"))
        else:
            library.store.apply_outcome(target, outcome, now)
        return
    app.state.probed[(key["id"], model)] = time.monotonic()
    if outcome.scope == "quota":
        library.store.apply_outcome(target, outcome, now)
    elif outcome.scope == "credential":
        found = judge(key["provider_id"], reply.status, reply.headers, reply.content, now)
        library.record_check(key["id"], key["digest"], found)
    else:
        app.state.refused[(key["id"], model)] = time.monotonic() + 600


def note_switch(app, project, service: Service, options: list[Choice], used: Choice, tried) -> None:
    """Tell the user when a project moved on because its key ran out or was rejected."""
    library, place = app.state.library, (project["id"], service.id)
    before = app.state.in_use.get(place) or library.key_in_use(*place)
    app.state.in_use[place] = used.key["id"]
    if before is None:
        before = options[0].key["id"]  # the project's own key, which it used until it was connected
    if before == used.key["id"]:
        return
    left = next((c for c in options if c.key["id"] == before), None)
    lasting = left is None or (left.blocked and (left.blocked != "limited" or left.daily))
    if lasting or tried.get(before) in {
        "auth",
        "funds_or_account",
        "region_blocked",
        "daily_quota",
    }:
        library.event("switched", used.key["id"], project["id"], service.name)


# --- Sending -------------------------------------------------------------------------------


@dataclass
class Reply:
    """An upstream answer before anything has been passed on."""

    status: int
    headers: httpx.Headers
    content: bytes = b""  # the whole body of an error, or the start of an event stream
    events: bool = False
    upstream: httpx.Response | None = None
    chunks: AsyncIterator[bytes] | None = None


async def steady(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """The same chunks, given up when none arrives for ``STREAM_IDLE`` seconds."""
    while True:
        try:
            async with asyncio.timeout(STREAM_IDLE):
                chunk = await anext(chunks)
        except StopAsyncIteration:
            return
        except TimeoutError:
            raise httpx.ReadTimeout("The reply stopped arriving.") from None
        yield chunk


async def send(client: httpx.AsyncClient, method: str, call: Call, headers) -> Reply:
    request = client.build_request(
        method, call.url, headers={**call.headers, **headers}, content=call.body or None
    )
    upstream = await client.send(request, stream=True)
    try:
        kind = upstream.headers.get("content-type", "").split(";")[0].strip().lower()
        reply = Reply(upstream.status_code, upstream.headers, upstream=upstream)
        reply.chunks = steady(upstream.aiter_bytes())
        if reply.status >= 400:
            async for chunk in reply.chunks:
                reply.content += chunk
                if len(reply.content) > MAX_ERROR:
                    break
            await upstream.aclose()
        elif kind == "text/event-stream":
            # A stream can start with an error; until it is known not to, nothing is passed on.
            reply.events = True
            async for chunk in reply.chunks:
                reply.content += chunk
                if _sse_end(reply.content) >= 0 or len(reply.content) > MAX_FIRST_EVENT:
                    break
        return reply
    except BaseException:
        await upstream.aclose()
        raise


def first_error(content: bytes) -> dict[str, Any] | None:
    """The error object when an event stream begins with one."""
    end = _sse_end(content)
    lines = [
        line[5:].strip()
        for line in content[: end if end >= 0 else None].splitlines()
        if line.startswith(b"data:")
    ]
    try:
        data = json.loads(b"\n".join(lines)) if lines else None
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and data.get("error") else None


def outcome_of(service: Service, reply: Reply) -> Outcome:
    now = datetime.now(UTC)
    if reply.events:
        error = first_error(reply.content)
        if error is None:
            return Outcome("ok", False)
        status = error_status(error["error"])
        found = classify(service.id, status, reply.headers, json.dumps(error).encode(), now)
        if found.kind in KEY_PROBLEMS:
            # From here on this is an ordinary refused request.
            reply.status, reply.content, reply.events = status, json.dumps(error).encode(), False
        return found
    if reply.status < 400:
        return Outcome("ok", False)
    return classify(service.id, reply.status, reply.headers, reply.content, now)


def reply_headers(request: Request, service: Service, headers: httpx.Headers) -> dict[str, str]:
    """The service's own headers, with addresses that lead back to it kept on this route."""
    here = f"{str(request.base_url).rstrip('/')}/px/{service.id}"
    return {
        name: here + value[len(service.proxy.upstream) :]
        if value.startswith(service.proxy.upstream + "/")
        else value
        for name, value in headers.items()
        if name not in NOT_RETURNED
    }


def usage_only(event: bytes) -> bool:
    """OpenAI's extra closing event, which carries usage and no choices."""
    lines = [line[5:].strip() for line in event.splitlines() if line.startswith(b"data:")]
    try:
        data = json.loads(b"\n".join(lines)) if lines else None
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(data, dict) and data.get("choices") == [] and isinstance(data.get("usage"), dict)
    )


async def without_usage(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Pass events on unchanged, minus the usage event the client did not ask for."""
    buffer = b""
    async for chunk in chunks:
        buffer += chunk
        ready = []
        while (end := _sse_end(buffer)) >= 0:
            event, buffer = buffer[:end], buffer[end:]
            if not usage_only(event):
                ready.append(event)
        if ready:
            yield b"".join(ready)
    if buffer:
        yield buffer


def interrupted(service: Service) -> bytes:
    body = problem(service.id, 502, f"The connection to {service.name} was interrupted.").body
    return b"\n\nevent: error\ndata: " + body + b"\n\n"


async def relay(
    request, service: Service, call: Call, reply: Reply, record
) -> AsyncIterator[bytes]:
    """Pass a successful answer on as it arrives, and count its usage on the way."""
    meter = Meter(service.id, call.model)
    is_json = "json" in reply.headers.get("content-type", "")
    copy: bytearray | None = bytearray() if is_json else None
    outcome, error, finished = "OK", None, False

    async def metered() -> AsyncIterator[bytes]:
        nonlocal copy
        if reply.content:
            meter.feed(reply.content)
            yield reply.content
        async for chunk in reply.chunks:
            if reply.events:
                meter.feed(chunk)
            elif copy is not None:
                copy += chunk
                if len(copy) > MAX_JSON_COPY:
                    copy = None
            yield chunk

    try:
        stream = metered()
        async for chunk in without_usage(stream) if call.counted and reply.events else stream:
            yield chunk
        finished = True
    except (asyncio.CancelledError, GeneratorExit):
        # SDKs hang up as soon as they have read the last event; that is not a cancelled call.
        if not meter.done:
            outcome, error = "CLIENT_CANCELLED", "cancelled"
        raise
    except httpx.HTTPError:
        if not meter.done:
            outcome, error = "MID_STREAM_FAILURE", "stream"
            if not reply.events:
                raise  # Closing the connection early is how a plain body reports a failure.
            yield interrupted(service)
    finally:
        try:
            meter.finish()
            if finished and copy:
                meter.body(bytes(copy))
            if finished and meter.failed:
                outcome, error = "MID_STREAM_FAILURE", "stream"
            # Synchronous, before any await, so cancellation cannot skip the record.
            record(outcome, error, reply.status, meter)
        finally:
            await reply.upstream.aclose()


class Relayed(StreamingResponse):
    """A streamed answer that is recorded and closed even when nobody reads it to the end."""

    def __init__(self, content, status_code: int, headers, abandon):
        super().__init__(content, status_code, headers)
        self.abandon = abandon

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()  # a stream that began records itself here
            finally:
                await self.abandon()  # one that never began is recorded here


# --- The route -----------------------------------------------------------------------------


def summary(service: Service, project, options: list[Choice], site: str) -> str:
    words = {
        "limited": "at a rate limit",
        "no_credit": "without credit",
        "rejected": "rejected",
        "blocked": "blocked in your location",
    }
    states = Counter(choice.blocked for choice in options if choice.blocked)
    detail = ", ".join(f"{count} {words[state]}" for state, count in states.items())
    owner = project["owner"] or "nobody"
    return (
        f"QuotaMesh has no working {service.name} key for {project['name']} "
        f"(paid by {owner}): {detail or 'none saved'}. Details: {site}"
    )


def unavailable(request, service: Service, project, options: list[Choice], reason="") -> Response:
    """No key could answer. Say why, and when it is worth trying again."""
    message = reason or summary(service, project, options, str(request.base_url))
    waits = [
        (c.until - datetime.now(UTC)).total_seconds()
        for c in options
        if c.blocked == "limited" and c.until
    ]
    if waits and not reason:
        return problem(service.id, 429, message, max(1, min(waits)))
    funded = reason or any(c.blocked in {"no_credit", "blocked"} for c in options)
    return problem(service.id, 402 if funded else 401, message)


def limits_of(project) -> list[tuple[str, float]]:
    pairs = (("daily", "paid_daily_cap_usd"), ("monthly", "paid_monthly_cap_usd"))
    return [(period, project[name]) for period, name in pairs if project[name] is not None]


def spending_limit(app, project, running: bool) -> tuple[str, int | None] | None:
    """Why no paid call may start now: the message, and when to try again if waiting helps.

    ``running`` also counts what is set aside for calls that have not finished.
    """
    limits = limits_of(project)
    if not limits:
        return None
    spent = app.state.library.spent(project["id"])
    for period, limit in limits:
        if spent[period] >= limit:
            text = f"The {period} spending limit of ${limit:g} for {project['name']} is reached."
            return text, None
    held = sum(app.state.reserved.get(project["id"], {}).values()) if running else 0
    for period, limit in limits:
        if held and spent[period] + held >= limit:
            text = (
                f"Calls that are still running may use up the {period} spending limit of "
                f"${limit:g} for {project['name']}. Try again shortly."
            )
            return text, BUSY_AGAIN
    return None


def reserve(app, project_id: int, amount: float):
    """Set money aside for a running call. The returned function gives it back, once."""
    held, ticket = app.state.reserved.setdefault(project_id, {}), object()
    held[ticket] = amount
    return lambda: held.pop(ticket, None)


@router.api_route("/px/{service_id}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(request: Request, service_id: str) -> Response:
    service, app = services().get(service_id), request.app
    if service is None or service.proxy is None:
        return problem(service_id, 404, "QuotaMesh does not know this service.")
    token = find_token(request)
    project = app.state.library.project_for_token(token[0]) if token else None
    if project is None:
        return problem(service_id, 401, "This is not a project token from QuotaMesh.")
    url = upstream_url(request, service)
    if url is None:
        return problem(service_id, 404, "QuotaMesh does not know this address.")
    call = await read_call(request, service, url)
    if call is None:
        return problem(service_id, 413, "QuotaMesh accepts requests of up to 64 MB.")
    app.state.library.touch_project(project["id"])
    options = choices(app, project, service, call.model)
    order = attempt_order(app, options, call.model)
    limited, amount = bool(limits_of(project)), 0.0
    if limited and call.billable:
        amount = reservation(service.id, call.model, input_tokens(call.body), call.answer_tokens)
    request_id, tried, refused = uuid.uuid4().hex, {}, None
    asked, over = False, None
    for index, choice in enumerate(order, start=1):
        key = choice.key
        secret = app.state.store.reveal(key["id"]) or os.environ.get(key["env_name"] or "", "")
        if not secret:
            continue
        release = lambda: None
        if limited and key["plan_type"] != "FREE":
            full = spending_limit(app, project, running=call.billable)
            if full:
                over = full
                continue
            # Nothing is awaited from the check to here, so calls that arrive together see
            # each other's money.
            release = reserve(app, project["id"], amount)
        asked, started = True, time.monotonic()
        details = {
            "ts": utc_now(),
            "request_id": request_id,
            "profile_id": project["id"],
            "profile_slug": project["slug"],
            "attempt_idx": index,
            "provider_id": service.id,
            "credential_id": key["id"],
            "credential_label": key["label"],
            "plan_type": key["plan_type"],
            "paid": int(key["plan_type"] != "FREE"),
            "streamed": int(call.streamed),
        }
        recorded = []  # one line in the history for each call, however it ends

        def record(
            outcome,
            error,
            status,
            meter=None,
            *,
            started=started,
            details=details,
            release=release,
            recorded=recorded,
        ):
            if recorded:
                return
            recorded.append(True)
            free = details["plan_type"] == "FREE"
            # A refused request costs nothing; a lost connection leaves the cost unknown.
            costs = (
                meter.record(free=free, billable=call.billable, limited=limited)
                if meter
                else {"estimated_cost_usd": 0 if status or free or not call.billable else None}
            )
            _record_attempt(
                request,
                **details,
                **costs,
                model=(meter.model if meter else "") or call.model,
                outcome=outcome,
                error_class=error,
                http_status=status,
                latency_ms=int((time.monotonic() - started) * 1000),
            )
            release()  # only now, when the history has the cost

        relayed = False  # a streamed answer keeps its money set aside until it ends
        try:
            try:
                reply = await until_disconnected(
                    request,
                    send(app.state.client, request.method, call, key_headers(token[1], secret)),
                )
            except httpx.HTTPError:
                record("UPSTREAM_ERROR", "network", None)
                return problem(service_id, 502, f"QuotaMesh could not reach {service.name}.")
            if reply is None:
                record("CLIENT_CANCELLED", "cancelled", None)
                return Response(status_code=499)
            details["ttfb_ms"] = int((time.monotonic() - started) * 1000)
            outcome = outcome_of(service, reply)
            if outcome.kind in KEY_PROBLEMS:
                await reply.upstream.aclose()
                learn(app, choice, call.model, outcome, reply)
                tried[key["id"]] = outcome.kind
                record("UPSTREAM_ERROR", outcome.kind, reply.status)
                if outcome.kind == "model_access" or len(options) == 1:
                    refused = refused or (reply, key)
                continue
            if outcome.kind == "ok":
                learn(app, choice, call.model, outcome, reply)
                note_switch(app, project, service, options, choice, tried)
            headers = reply_headers(request, service, reply.headers)
            headers["x-quotamesh-key"] = safe_header(key["label"])
            if reply.status >= 400 or reply.status in {204, 304}:
                await reply.upstream.aclose()
                result = "OK" if reply.status < 400 else "UPSTREAM_ERROR"
                record(result, _class(outcome), reply.status)
                return Response(reply.content, reply.status, headers)
            length = reply.headers.get("content-length")
            if length and "content-encoding" not in reply.headers and not call.counted:
                headers["content-length"] = length

            async def abandon(reply=reply, record=record):
                meter = Meter(service.id, call.model)
                record("CLIENT_CANCELLED", "cancelled", reply.status, meter)
                await reply.upstream.aclose()

            body = relay(request, service, call, reply, record)
            answer = Relayed(body, reply.status, headers, abandon)
            relayed = True
            return answer
        finally:
            if not relayed:
                release()
    if over and not asked:
        message, wait = over
        if wait:
            return problem(service_id, 429, message, wait)
        return unavailable(request, service, project, options, message)
    if refused:
        # The request itself, or the only key there is: the service's own words say it best.
        reply, key = refused
        headers = reply_headers(request, service, reply.headers)
        headers["x-quotamesh-key"] = safe_header(key["label"])
        return Response(reply.content, reply.status, headers)
    return unavailable(request, service, project, choices(app, project, service, call.model))


def _class(outcome: Outcome) -> str | None:
    return None if outcome.kind == "ok" else outcome.kind
