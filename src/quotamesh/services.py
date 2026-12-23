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
    "search": "Search",
    "cloud": "Cloud",
    "database": "Databases",
    "payments": "Payments",
    "messaging": "Messaging",
    "developer": "Developer",
    "password": "Passwords",
    "app": "App secrets",
    "other": "Other",
}
CHECK_KINDS = {"read", "generate", "aws"}
UNITS = {"usd", "credits", "searches", "characters", "emails"}


@dataclass(frozen=True)
class Check:
    """How to test one key. Evidence for each endpoint is its ``docs`` link and date."""

    kind: str
    url: str
    auth: str
    docs: str
    verified: str
    headers: Mapping[str, str] = field(default_factory=dict)
    generate_url: str = ""
    models: tuple[str, ...] = ()
    remaining: str = ""
    used: str = ""
    limit: str = ""
    resets: str = ""
    unit: str = ""
    unit_field: str = ""
    accepted: tuple[str, ...] = ()

    @property
    def reports_balance(self) -> bool:
        return bool(self.remaining or (self.used and self.limit))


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
    needs_name: bool = False
    names: tuple[tuple[str, ...], ...] = ()
    hosts: tuple[str, ...] = ()
    username: str = ""
    manage_url: str = ""
    free_tier: bool = False
    check: Check | None = None
    proxy: Proxy | None = None


def _service(key: str, row: dict[str, Any]) -> Service:
    check, proxy = row.pop("check", None), row.pop("proxy", None)
    if check:
        for name in ("models", "accepted"):
            check[name] = tuple(check.get(name, ()))
        check = Check(**check)
        if check.kind not in CHECK_KINDS or (check.reports_balance and check.unit not in UNITS):
            raise ValueError(f"Invalid check for {key}")
        if not check.url.startswith("https://"):
            raise ValueError(f"Checks must use HTTPS: {key}")
    if row["category"] not in CATEGORIES:
        raise ValueError(f"Unknown category for {key}")
    return Service(
        id=key,
        values=tuple(re.compile(pattern) for pattern in row.pop("value", ())),
        names=tuple(tuple(name.split("_")) for name in row.pop("names", ())),
        hosts=tuple(row.pop("hosts", ())),
        check=check,
        proxy=Proxy(**proxy) if proxy else None,
        **row,
    )


@functools.cache
def services() -> Mapping[str, Service]:
    path = Path(__file__).parent / "registry" / "services.toml"
    rows = tomllib.loads(path.read_text(encoding="utf-8"))["services"]
    return MappingProxyType({key: _service(key, row) for key, row in rows.items()})


def service(identifier: str) -> Service:
    """The catalogue entry, or a stand-in for ids that are no longer (or not yet) listed."""
    known = services().get(identifier)
    if known:
        return known
    return Service(id=identifier, name=identifier.replace("_", " ").title(), category="other")
