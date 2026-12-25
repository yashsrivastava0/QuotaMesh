"""The service catalogue: loads ``registry/services.toml`` once and validates it."""

from __future__ import annotations

import functools
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

CATEGORIES = {
    "ai": "AI",
    "search": "Search and data",
    "cloud": "Cloud and hosting",
    "database": "Databases",
    "payments": "Payments",
    "messaging": "Messaging",
    "developer": "Developer",
    "password": "Passwords",
    "app": "App secrets",
    "other": "Other",
    "id": "IDs and public keys",
}
CHECK_KINDS = {"read", "generate", "aws"}
UNITS = {"usd", "credits", "searches", "characters", "emails", "requests", "minutes"}


@dataclass(frozen=True)
class Check:
    """How to test one key. Evidence for each endpoint is its ``docs`` link and date."""

    kind: str
    url: str
    auth: str
    docs: str
    verified: str
    regions: tuple[str, ...] = ()  # further addresses; a key belongs to one of them
    method: str = "GET"
    body: str = ""
    headers: Mapping[str, str] = field(default_factory=dict)
    only: re.Pattern[str] | None = None  # the check fits only values of this shape
    generate_url: str = ""
    models: tuple[str, ...] = ()
    # What a reply says. Paths look like ``data.0.name``.
    remaining: str = ""
    used: str = ""
    limit: str = ""
    resets: str = ""
    unit: str = ""
    unit_field: str = ""
    divide: float = 1
    email: str = ""
    account: tuple[str, ...] = ()
    organization: str = ""  # the reply header that names the organisation by its ID
    expires: str = ""
    expires_header: str = ""
    expires_url: str = ""  # a second free request, when the first reply has no end date
    # How it refuses. HTTP 401 always means refused; these are for services that differ.
    ok: str = ""  # a 200 reply counts only when this path is truthy
    refused: tuple[str, ...] = ()
    refused_status: tuple[int, ...] = ()
    accepted: tuple[str, ...] = ()
    accepted_status: tuple[int, ...] = ()
    blocked: tuple[str, ...] = ()  # paths that are true when the key was switched off
    self_hosted: bool = False  # refused may mean "another server's key", so it proves nothing

    @property
    def reports_balance(self) -> bool:
        return bool(self.remaining or (self.used and self.limit))

    def fits(self, value: str) -> bool:
        return self.only is None or bool(self.only.fullmatch(value))


@dataclass(frozen=True)
class Proxy:
    """How a connected project reaches the service through QuotaMesh."""

    upstream: str
    base_env: str = ""
    base_path: str = ""


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    category: str
    values: tuple[re.Pattern[str], ...] = ()
    public: tuple[re.Pattern[str], ...] = ()
    needs_name: bool = False
    names: tuple[tuple[str, ...], ...] = ()
    hosts: tuple[str, ...] = ()
    username: str = ""
    manage_url: str = ""  # see registry/pages.toml for this and the next ones
    billing_url: str = ""
    limits_url: str = ""  # where a person sets a spending limit
    credit_days: int = 0  # how long bought credit lasts
    free_tier: bool = False
    # Companies also run it on servers of their own, whose keys look like those of the service.
    own_server: bool = False
    check: Check | None = None
    proxy: Proxy | None = None


@dataclass(frozen=True)
class Notice:
    """A dated fact about a kind of key, or about models that a service switches off."""

    service: str
    source: str
    checked: str
    text: str = ""
    kind: str = "ends"  # or "power": this key can do more than one task needs
    starts: str = ""  # how the keys start that this is about
    models: tuple[str, ...] = ()
    ends: str = ""


def fixed_start(pattern: str) -> str:
    """The fixed text a pattern starts with, such as ``sk-ant-api`` for Claude."""
    text = re.match(r"(?:[\w:/ -]|\\[.\-/|])*", pattern).group()
    if pattern[len(text) :][:1] in {"{", "?", "*"}:  # belongs to the last character
        text = text[:-1]
    return text.replace("\\", "")


TUPLES = (
    "models",
    "accepted",
    "refused",
    "refused_status",
    "accepted_status",
    "account",
    "regions",
    "blocked",
)


def _check(key: str, row: dict[str, Any]) -> Check:
    for name in TUPLES:
        value = row.get(name, ())
        row[name] = (value,) if isinstance(value, str) else tuple(value)
    if "only" in row:
        row["only"] = re.compile(row["only"])
    check = Check(**row)
    known_unit = check.unit in UNITS or re.fullmatch(r"[A-Z]{3}", check.unit)
    if check.kind not in CHECK_KINDS or (check.reports_balance and not known_unit):
        raise ValueError(f"Invalid check for {key}")
    for url in filter(None, (check.url, *check.regions, check.expires_url)):
        # Only a part that the key's own format limits may change the address.
        fields = set(re.findall(r"\{(\w+)\}", url)) - {"username"}
        if not url.startswith("https://") or fields - set(check.only.groupindex if fields else ()):
            raise ValueError(f"Checks must use a fixed HTTPS address: {key}")
    return check


def _service(key: str, row: dict[str, Any]) -> Service:
    check, proxy = row.pop("check", None), row.pop("proxy", None)
    if row["category"] not in CATEGORIES:
        raise ValueError(f"Unknown category for {key}")
    return Service(
        id=key,
        values=tuple(re.compile(pattern) for pattern in row.pop("value", ())),
        public=tuple(re.compile(pattern) for pattern in row.pop("public", ())),
        names=tuple(tuple(name.split("_")) for name in row.pop("names", ())),
        hosts=tuple(row.pop("hosts", ())),
        check=_check(key, check) if check else None,
        proxy=Proxy(**proxy) if proxy else None,
        **row,
    )


def _registry(name: str) -> dict[str, Any]:
    path = Path(__file__).parent / "registry" / name
    return tomllib.loads(path.read_text(encoding="utf-8"))


@functools.cache
def notices() -> tuple[Notice, ...]:
    rows = _registry("pages.toml")["notices"]
    return tuple(Notice(**row | {"models": tuple(row.get("models", ()))}) for row in rows)


def notice_for(service: str, hint: str) -> dict[str, str] | None:
    """What to know about a key that starts like ``hint``."""
    for notice in notices():
        if notice.service == service and notice.text and hint.startswith(notice.starts):
            return {"kind": notice.kind, "text": notice.text, "source": notice.source}
    return None


@functools.cache
def services() -> Mapping[str, Service]:
    data = _registry("services.toml")
    if twice := data["services"].keys() & data["recognised"].keys():
        raise ValueError(f"Listed twice: {', '.join(sorted(twice))}")
    rows = data["services"] | data["recognised"]
    for key, page in _registry("pages.toml")["pages"].items():
        rows[key] |= {
            "manage_url": page["keys"],
            "billing_url": page.get("billing", ""),
            "limits_url": page.get("limits", ""),
            "credit_days": page.get("credit_days", 0),
        }
    return MappingProxyType({key: _service(key, row) for key, row in rows.items()})


def service(identifier: str) -> Service:
    """The catalogue entry, or a stand-in for ids that are no longer (or not yet) listed."""
    known = services().get(identifier)
    if known:
        return known
    return Service(id=identifier, name=identifier.replace("_", " ").title(), category="other")
