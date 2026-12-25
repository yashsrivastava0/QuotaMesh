"""Find out whether a saved key works, and what is left on it.

Only the documented endpoint named in ``registry/services.toml`` is contacted, with that key and
nothing else. Replies are read in memory for the status and balance, then dropped.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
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
    account: Mapping[str, str] | None = None  # name, email and ID the service reports
    expires: str | None = None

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

    def amount(path: str) -> float | None:
        number = _number(dig(data, path)) if path else None
        return None if number is None else number / check.divide

    limit, remaining = amount(check.limit), amount(check.remaining)
    if check.used and limit is not None:
        used = amount(check.used)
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


def _text(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return "".join(c for c in str(value).strip() if c.isprintable())[:200]


def account(check: Check, data: Any) -> dict[str, str] | None:
    """Whose key it is, as far as the service tells: an email address and account names."""
    found = {}
    if (email := _text(dig(data, check.email) if check.email else None)) and "@" in email:
        found["email"] = email
    names = [_text(dig(data, path)) for path in check.account]
    if name := " · ".join(dict.fromkeys(n for n in names if n and n != email)):
        found["name"] = name[:200]
    return found or None


def organization(check: Check, headers: Mapping[str, str]) -> dict[str, str] | None:
    """The organisation's ID, where a service tells no name. The same ID is the same account."""
    found = _text(headers.get(check.organization)) if check.organization else ""
    # An ID made of random letters is long; its end is enough to tell two apart.
    short = found[-8:] if re.fullmatch(r"[0-9a-f-]{36}", found) else found
    return {"id": found, "name": f"Organisation {short}"} if found else None


def moment(value: Any) -> str | None:
    """An end date in any form the services use: ISO text, seconds, milliseconds or GitHub's."""
    if (number := _number(value)) is not None:
        number = number / 1000 if number > 100_000_000_000 else number
        if not 1_000_000_000 < number < 4_102_444_800:  # 2001 to 2100
            return None
        return datetime.fromtimestamp(number, UTC).isoformat()
    if not isinstance(value, str):
        return None
    text = re.sub(r" UTC$", "+00:00", value.strip())
    text = re.sub(r" ([+-]\d\d):?(\d\d)$", r"\1:\2", text)
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    if not 2001 < found.year < 2100:
        return None  # 9999-12-31 and 0001-01-01 both mean "never"
    return (found if found.tzinfo else found.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def authenticate(
    auth: str, secret: str, url: str, username: str | None = None
) -> tuple[dict[str, str], str]:
    """Headers and address for a service's own way of passing a key."""
    if auth == "none":  # the key is part of the address
        return {}, url
    if auth == "bearer":
        return {"Authorization": "Bearer " + secret}, url
    if auth.startswith("query:"):
        return {}, url + ("&" if "?" in url else "?") + urlencode({auth[6:]: secret})
    if auth.startswith("basic"):
        pair = f"{auth[6:] or username}:{secret}"
        return {"Authorization": "Basic " + base64.b64encode(pair.encode()).decode()}, url
    header, _, prefix = auth.partition(":")
    return {header: f"{prefix} {secret}" if prefix else secret}, url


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
        try:
            who = json.loads(reply)["GetCallerIdentityResponse"]["GetCallerIdentityResult"]
        except (ValueError, KeyError, TypeError):
            who = {}
        found = re.search(rb"<Account>(\d{12})</Account>", reply)
        number = _text(dig(who, "Account")) or (found[1].decode() if found else "")
        user = re.search(rb"(?:user|assumed-role)/([\w+=,.@/-]{1,100})", reply)
        name = " · ".join(filter(None, (number, user and user[1].decode())))
        return Result("working", account={"name": name} if name else None)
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


def verdict(service: Service, status: int, headers, body: bytes, now: datetime) -> Result:
    """What the first reply says about the key itself, in the service's own words."""
    check, text = service.check, body[:4096].decode("utf-8", "replace")
    if status >= 400:
        if any(words in text for words in check.accepted):
            return Result("working")
        # A key that may do only some things is refused here, but it was recognised.
        if status in check.accepted_status and not any(words in text for words in check.refused):
            json.loads(body)  # a proxy or firewall answers with a page instead
            return Result("working")
    if status in check.refused_status or any(words in text for words in check.refused):
        return Result("rejected", "auth")
    result = judge(service.id, status, headers, body, now)
    if result.state != "working":
        return result
    data = json.loads(body)
    if check.ok:
        # These services answer 200 even to a wrong key.
        return result if dig(data, check.ok) else Result("unknown", "unexpected_reply")
    if isinstance(data, dict) and extract_error(body)["error"]:
        return Result("unknown")
    if any(dig(data, path) is True for path in check.blocked):
        return Result("blocked", "switched_off")
    return result


async def _end_date(client, check: Check, headers, now: datetime) -> str | None:
    """Ask for the end date when the first reply does not have it. Failing here means nothing."""
    try:
        status, _, body = await _send(client, "GET", check.expires_url, headers)
        return moment(dig(json.loads(body), check.expires)) if status == 200 else None
    except (TimeoutError, httpx.HTTPError, ValueError):
        return None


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
    if check is None or not secret.isprintable() or not secret.isascii() or not check.fits(secret):
        return Result("unknown", "unsupported")
    try:
        if check.kind == "aws":
            return await _check_aws(client, check, username, secret, now)
        paired = check.auth == "basic" or "{username}" in check.url
        if paired and not re.fullmatch(r"[\w.@+-]{1,200}", username or ""):
            return Result("unknown", "incomplete")
        parts = check.only.fullmatch(secret).groupdict() if check.only else {}
        result = None
        for address in (check.url, *check.regions):
            address = re.sub(r"\{(\w+)\}", lambda m: parts.get(m[1]) or username or "", address)
            headers, url = authenticate(check.auth, secret, address, username)
            headers = {**check.headers, **headers}
            content = check.body.encode() or None
            if content:
                headers["Content-Type"] = "application/json"
            status, reply_headers, body = await _send(client, check.method, url, headers, content)
            said = verdict(service, status, reply_headers, body, now)
            # A key belongs to one region and the others refuse it. It counts as rejected only
            # when every region clearly says so.
            result = said if result is None or said.state != "rejected" else result
            if said.state not in {"rejected", "unknown"}:
                break
        if result.state == "rejected" and check.self_hosted:
            return Result("unknown", "other_server")
        if result.state != "working" or status >= 400:
            return result
        data = json.loads(body)
        known = account(check, data) or organization(check, reply_headers)
        if check.kind == "generate" and generate:
            said = await _generate(client, service, headers, cheapest(check, data), now)
            return replace(said, account=known)
        ends = moment(dig(data, check.expires)) if check.expires else None
        if check.expires_header:
            ends = moment(reply_headers.get(check.expires_header))
        if not ends and check.expires_url:
            ends = await _end_date(client, check, headers, now)
        report = balance(check, data, now) if check.reports_balance else None
        facts = {"balance": report, "account": known, "expires": ends}
        if report and report["remaining"] <= 0:
            return Result("no_credit", "balance", **facts)
        return Result("working", **facts)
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
