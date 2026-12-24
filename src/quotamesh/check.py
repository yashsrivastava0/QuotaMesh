"""Find out whether a saved key works, and what is left on it.

Only the documented endpoint named in ``registry/services.toml`` is contacted, with that key and
nothing else. Replies are read in memory for the status and balance, then dropped.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx

from quotamesh.engine.classify import classify, extract_error
from quotamesh.services import Check, Service

MAX_REPLY = 4 * 1024 * 1024
TIMEOUT = 20
NOT_CHAT = re.compile(
    r"embed|tts|image|audio|realtime|transcribe|moderation|search|codex", re.IGNORECASE
)

# When to look again. An empty key is retried often because a recharge should be noticed soon.
AGAIN = {
    "no_credit": timedelta(minutes=30),
    "limited": timedelta(minutes=30),
    "rejected": timedelta(hours=24),
    "blocked": timedelta(hours=24),
    "unknown": timedelta(minutes=15),
}
BALANCE_AGAIN = timedelta(hours=6)
WORKING_AGAIN = timedelta(hours=24)


@dataclass(frozen=True)
class Result:
    """``unknown`` means the check itself failed, so nothing about the key changes."""

    state: str
    reason: str | None = None
    balance: dict[str, Any] | None = None

    def next_check(self, now: datetime) -> str:
        if self.state == "working":
            return (now + (BALANCE_AGAIN if self.balance else WORKING_AGAIN)).isoformat()
        return (now + AGAIN[self.state]).isoformat()


STATES = {"INVALID": "rejected", "UNUSABLE": "no_credit"}


def judge(service: str, status: int, headers: Mapping[str, str], body: bytes, now) -> Result:
    """Turn one reply into a state. Anything unclear stays ``unknown``."""
    if not 200 <= status < 300 and status < 400:
        return Result("unknown", "redirect")  # Redirects are never followed with a key.
    outcome = classify(service, status, headers, body, now)
    if outcome.kind == "ok":
        return Result("working")
    if outcome.kind == "region_blocked":
        return Result("blocked", outcome.kind)
    if outcome.state in STATES:
        return Result(STATES[outcome.state], outcome.kind)
    if outcome.scope == "quota":
        return Result("limited", outcome.kind)
    return Result("unknown", outcome.kind)


def dig(data: Any, path: str) -> Any:
    """Follow ``a.0.b`` through parsed JSON; None when any part is missing."""
    for part in path.split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def balance(check: Check, data: Any, now: datetime) -> dict[str, Any] | None:
    """Read what the service reports, in its own unit."""
    limit = _number(dig(data, check.limit)) if check.limit else None
    remaining = _number(dig(data, check.remaining)) if check.remaining else None
    if check.used and limit is not None:
        used = _number(dig(data, check.used))
        remaining = None if used is None else limit - used
    if remaining is None:
        return None
    unit = check.unit
    if check.unit_field:
        currency = dig(data, check.unit_field)
        if isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency):
            unit = "usd" if currency == "USD" else currency
    report = {"remaining": round(remaining, 6), "limit": limit, "unit": unit, "at": now.isoformat()}
    resets = _number(dig(data, check.resets)) if check.resets else None
    if resets and 0 < resets < 4_102_444_800:  # year 2100
        report["resets"] = datetime.fromtimestamp(resets, UTC).isoformat()
    return report


def authenticate(auth: str, secret: str, url: str) -> tuple[dict[str, str], str]:
    """Headers and address for a service's own way of passing a key."""
    if auth == "bearer":
        return {"Authorization": "Bearer " + secret}, url
    if auth.startswith("query:"):
        return {}, url + ("&" if "?" in url else "?") + urlencode({auth[6:]: secret})
    return {auth: secret}, url


def sign_aws(
    method: str,
    url: str,
    body: bytes,
    key_id: str,
    secret: str,
    now: datetime,
    *,
    region: str = "us-east-1",
    name: str = "sts",
    headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """AWS Signature Version 4 for one request.

    https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_sigv-create-signed-request.html
    """
    address = urlsplit(url)
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    signed = {"host": address.netloc, "x-amz-date": stamp}
    signed |= {k.lower(): v for k, v in (headers or {}).items()}
    names = ";".join(sorted(signed))
    query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
        for k, v in sorted(parse_qsl(address.query, keep_blank_values=True))
    )
    canonical = "\n".join(
        [
            method,
            quote(address.path or "/", safe="/-_.~"),
            query,
            *(f"{k}:{signed[k]}" for k in sorted(signed)),
            "",
            names,
            hashlib.sha256(body).hexdigest(),
        ]
    )
    scope = f"{day}/{region}/{name}/aws4_request"
    text = "\n".join(
        ["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = ("AWS4" + secret).encode()
    for part in (day, region, name, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
    return {k: v for k, v in signed.items() if k != "host"} | {
        "authorization": f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, "
        f"SignedHeaders={names}, Signature={signature}"
    }


async def _send(client, method: str, url: str, headers, body: bytes | None = None):
    """One bounded request. Returns (status, headers, body)."""
    async with (
        asyncio.timeout(TIMEOUT),
        client.stream(
            method, url, headers={"Accept": "application/json", **headers}, content=body
        ) as response,
    ):
        content = bytearray()
        async for chunk in response.aiter_bytes():
            content.extend(chunk)
            if len(content) > MAX_REPLY:
                raise ValueError("Reply too large")
        return response.status_code, response.headers, bytes(content)


async def _check_aws(client, check: Check, key_id: str | None, secret: str, now) -> Result:
    if not key_id or not key_id.startswith("AKIA"):
        return Result("unknown", "incomplete")  # Temporary keys also need a session token.
    body = b"Action=GetCallerIdentity&Version=2011-06-15"
    content = {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
    headers = sign_aws("POST", check.url, body, key_id, secret, now, headers=content)
    status, _, reply = await _send(client, "POST", check.url, headers, body)
    if status == 200:
        return Result("working")
    if any(code in reply for code in (b"InvalidClientTokenId", b"SignatureDoesNotMatch")):
        return Result("rejected", "auth")
    return Result("unknown")


def cheapest(check: Check, listing: Any) -> list[str]:
    """Up to three listed models to try, cheapest family first as named in the catalogue."""
    rows = listing.get("data") if isinstance(listing, dict) else None
    ids = [row.get("id") for row in rows or [] if isinstance(row, dict)]
    ids = [i for i in ids if isinstance(i, str) and len(i) <= 200 and not NOT_CHAT.search(i)]
    ordered = [i for family in check.models for i in ids if family in i]
    return list(dict.fromkeys(ordered))[:3]


async def _generate(client, service: Service, headers, models: list[str], now) -> Result:
    """Ask for one token, because only a generation shows an empty balance."""
    limit = "max_tokens" if service.id == "anthropic" else "max_completion_tokens"
    for model in models:
        message = {"model": model, limit: 1, "messages": [{"role": "user", "content": "Hi"}]}
        status, reply_headers, body = await _send(
            client,
            "POST",
            service.check.generate_url,
            {**headers, "Content-Type": "application/json"},
            json.dumps(message).encode(),
        )
        result = judge(service.id, status, reply_headers, body, now)
        if result.state != "unknown":
            return result
        # The model is unavailable or dislikes the request; another one may answer.
    return Result("working")  # The key was accepted; its credit stays unproven.


async def check_key(
    client: httpx.AsyncClient,
    service: Service,
    secret: str,
    username: str | None = None,
    *,
    generate: bool = False,
    now: datetime | None = None,
) -> Result:
    """Check one key. ``generate`` allows the one-token request for services that need it."""
    now = now or datetime.now(UTC)
    check = service.check
    if check is None or not secret.isprintable() or not secret.isascii():
        return Result("unknown", "unsupported")
    try:
        if check.kind == "aws":
            return await _check_aws(client, check, username, secret, now)
        headers, url = authenticate(check.auth, secret, check.url)
        headers = {**check.headers, **headers}
        status, reply_headers, body = await _send(client, "GET", url, headers)
        if check.accepted and status >= 400:
            text = body[:4096].decode("utf-8", "replace")
            if any(code in text for code in check.accepted):
                return Result("working")
        result = judge(service.id, status, reply_headers, body, now)
        if result.state != "working":
            return result
        data = json.loads(body)
        if isinstance(data, dict) and extract_error(body)["error"]:
            return Result("unknown")
        if check.kind == "generate" and generate:
            return await _generate(client, service, headers, cheapest(check, data), now)
        report = balance(check, data, now) if check.reports_balance else None
        if report and report["remaining"] <= 0:
            return Result("no_credit", "balance", report)
        return Result("working", None, report)
    except (TimeoutError, httpx.HTTPError):
        return Result("unknown", "network")
    except ValueError:
        return Result("unknown", "unexpected_reply")


# --- Running checks ------------------------------------------------------------------------


async def run_check(app, identifier: int, *, manual: bool = False) -> Result | None:
    """Check one saved key and record what was learned. None when there is nothing to check."""
    library, running = app.state.library, app.state.checking
    if identifier in running:
        return None
    running.add(identifier)
    app.state.activity.changed()
    try:
        async with app.state.check_slots:
            found = await asyncio.to_thread(library.prepare_check, identifier, manual)
            if found is None:
                return None
            service, secret, username, generate, revision = found
            result = await check_key(app.state.client, service, secret, username, generate=generate)
            await asyncio.to_thread(library.record_check, identifier, revision, result)
            return result
    finally:
        running.discard(identifier)
        app.state.activity.changed()


async def run_all(app, identifiers: list[int], *, manual: bool = False) -> None:
    checks = (run_check(app, i, manual=manual) for i in identifiers)
    await asyncio.gather(*checks, return_exceptions=True)
