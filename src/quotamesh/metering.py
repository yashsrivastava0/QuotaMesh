"""Read token usage from service replies, and turn it into dollars where a price is known.

Only counts, the model name and a reported cost are kept; text never leaves this module.
"""

from __future__ import annotations

import functools
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

MAX_EVENT = 4 * 1024 * 1024  # the closing event of the Responses API repeats the whole reply
MAX_JSON = 32 * 1024 * 1024
MILLION = 1_000_000
BLANK_LINE = re.compile(rb"\r\n\r\n|\n\n|\r\r")
DATED = re.compile(r"-(?:\d{8}|\d{4}-\d{2}-\d{2})$")
LAST_EVENTS = {"message_stop", "response.completed", "response.incomplete", "response.failed"}
USUAL_TIERS = {"", "default", "standard", "auto", "on_demand"}


@dataclass(frozen=True)
class Usage:
    """Tokens of one reply. ``fresh`` is input that was neither read from nor written to a cache."""

    fresh: int = 0
    cached: int = 0
    written: int = 0
    written_hour: int = 0
    output: int = 0
    cost_usd: float | None = None  # when the service reports it
    unusual: bool = False  # billed by other rules, such as a priority tier
    factor: float = 1.0
    extra_usd: float = 0  # tools with a price of their own

    @property
    def input(self) -> int:
        return self.fresh + self.cached + self.written + self.written_hour


@dataclass(frozen=True)
class Price:
    """Dollars per million tokens."""

    input: float
    output: float
    cached: float | None = None
    written: float | None = None
    written_hour: float | None = None
    above: int | None = None  # with more input than this, ``long`` applies to the whole request
    long: Price | None = None
    changes: str | None = None  # from this day (YYYY-MM-DD) ``then`` applies
    then: Price | None = None


@functools.cache
def prices() -> Mapping[str, Mapping[str, Price]]:
    path = Path(__file__).parent / "registry" / "prices.toml"
    rows = tomllib.loads(path.read_text(encoding="utf-8"))["prices"]
    result = {}
    for service, models in rows.items():
        result[service] = {}
        for names, row in models.items():
            nested = {k: Price(**row.pop(k)) for k in ("long", "then") if k in row}
            price = Price(**row, **nested)
            for name in names.split():
                result[service][name] = price
    return MappingProxyType(result)


def price_for(service: str, model: str, day: str) -> Price | None:
    """The listed price, also for a dated snapshot of a listed model. Never a guess."""
    listed = prices().get(service, {})
    name = model.lower().rsplit("/", 1)[-1]
    price = listed.get(name) or listed.get(DATED.sub("", name))
    return price.then if price and price.changes and day >= price.changes else price


def cost(service: str, model: str, usage: Usage, day: str | None = None) -> float | None:
    """Estimated dollars, or None when the model or the way it was billed has no known price."""
    price = price_for(service, model, day or datetime.now(UTC).date().isoformat())
    if price is None or usage.unusual:
        return None
    if price.long and usage.input > price.above:
        price = price.long
    parts = [
        (usage.fresh, price.input),
        (usage.cached, price.cached),
        (usage.written, price.written),
        (usage.written_hour, price.written_hour),
        (usage.output, price.output),
    ]
    if any(tokens and rate is None for tokens, rate in parts):
        return None
    tokens_usd = sum(tokens * rate for tokens, rate in parts if tokens) / MILLION
    return tokens_usd * usage.factor + usage.extra_usd


# --- Spending limits -----------------------------------------------------------------------
# A limit has to hold before a price is certain, so here a figure that is too high is the safe one.


def ceiling(service: str, usage: Usage, day: str | None = None) -> float | None:
    """Dollars at the dearest prices listed for the service, or None when it has no price list."""
    day = day or datetime.now(UTC).date().isoformat()
    tokens = (usage.fresh, usage.cached, usage.written, usage.written_hour, usage.output)

    def at(price: Price) -> float:
        if price.changes and day >= price.changes:
            price = price.then
        if price.long and usage.input > price.above:
            price = price.long
        rates = (price.input, price.cached, price.written, price.written_hour, price.output)
        # A cache price that is not listed counts as ordinary input.
        return sum(
            n * (price.input if r is None else r) for n, r in zip(tokens, rates, strict=True)
        )

    listed = prices().get(service)
    if not listed:
        return None
    return max(map(at, listed.values())) / MILLION * usage.factor + usage.extra_usd


def reservation(service: str, model: str, input_tokens: int, output_tokens: int) -> float:
    """What to set aside for a call while it runs. 0 when its cost could never be counted."""
    usage = Usage(fresh=input_tokens, output=output_tokens)
    found = cost(service, model, usage)
    if service == "openrouter":  # It reports what a call cost, so its calls do count.
        vendor = model.partition("/")[0]
        found = cost("gemini" if vendor == "google" else vendor, model, usage)
        if found is None:
            found = max(ceiling(name, usage) for name in prices())
    if found is None:
        found = ceiling(service, usage)
    return found or 0.0


# --- Reading usage -------------------------------------------------------------------------


def _count(source: Any, *path: str) -> int:
    for name in path:
        source = source.get(name) if isinstance(source, dict) else None
    ok = isinstance(source, int) and not isinstance(source, bool) and 0 <= source < 2**53
    return source if ok else 0


def _dollars(value: Any) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(value) if ok and 0 <= value <= 1_000_000 else None


def _claude(usage: dict[str, Any]) -> Usage:
    written = _count(usage, "cache_creation_input_tokens")
    hour = min(written, _count(usage, "cache_creation", "ephemeral_1h_input_tokens"))
    tier, tools = usage.get("service_tier"), usage.get("server_tool_use")
    return Usage(
        fresh=_count(usage, "input_tokens"),
        cached=_count(usage, "cache_read_input_tokens"),
        written=written - hour,
        written_hour=hour,
        output=_count(usage, "output_tokens"),
        unusual=(isinstance(tier, str) and tier not in USUAL_TIERS) or usage.get("speed") == "fast",
        factor=1.1 if usage.get("inference_geo") == "us" else 1.0,
        extra_usd=_count(tools, "web_search_requests") * 0.01,  # $10 per 1,000 searches
    )


def _openai(usage: dict[str, Any], tier: Any, service: str) -> Usage:
    """Chat Completions (``prompt_tokens``) and Responses (``input_tokens``)."""
    chat = "prompt_tokens" in usage
    total_in = _count(usage, "prompt_tokens" if chat else "input_tokens")
    details = "prompt_tokens_details" if chat else "input_tokens_details"
    cached = min(total_in, _count(usage, details, "cached_tokens"))
    output = _count(usage, "completion_tokens" if chat else "output_tokens")
    if _count(usage, "total_tokens") > total_in + output:
        # Hidden reasoning ("thinking") tokens are billed as output (live notes D7).
        output = _count(usage, "total_tokens") - total_in
    return Usage(
        fresh=total_in - cached,
        cached=cached,
        output=output,
        # Documented in dollars for OpenRouter only.
        cost_usd=_dollars(usage.get("cost")) if service == "openrouter" else None,
        unusual=isinstance(tier, str) and tier not in USUAL_TIERS,
    )


def _gemini(usage: dict[str, Any]) -> Usage:
    total_in = _count(usage, "promptTokenCount") + _count(usage, "toolUsePromptTokenCount")
    cached = min(total_in, _count(usage, "cachedContentTokenCount"))
    return Usage(
        fresh=total_in - cached,
        cached=cached,
        output=_count(usage, "candidatesTokenCount") + _count(usage, "thoughtsTokenCount"),
    )


class Meter:
    """Collects usage while a reply passes through, without holding it up or changing it."""

    def __init__(self, service: str, model: str = ""):
        self.service, self.model = service, model
        self.usage: Usage | None = None
        self.failed = False  # the service reported an error inside a successful reply
        self.done = False  # the last event of a stream has passed
        self._claude: dict[str, Any] = {}
        self._buffer = bytearray()
        self._skipping = False

    def event(self, data: Any) -> None:
        """Take what one JSON reply or stream event says. Later totals replace earlier ones."""
        if isinstance(data, list):  # Gemini streams a JSON array unless asked for events
            for item in data:
                self.event(item)
            return
        if not isinstance(data, dict):
            return
        if data.get("error"):
            self.failed = True
        if data.get("type") in LAST_EVENTS:
            self.done = True
        # Claude's message_start and the Responses API wrap the reply in one more object.
        for name in ("message", "response"):
            if isinstance(data.get(name), dict):
                self.event(data[name])
        model = data.get("model") or data.get("modelVersion")
        if isinstance(model, str) and model:
            self.model = model.removeprefix("models/")[:200]
        usage, native = data.get("usage"), data.get("usageMetadata")
        if isinstance(native, dict):
            self.usage = _gemini(native)
        elif isinstance(usage, dict) and usage:
            if self.service == "anthropic" and "prompt_tokens" not in usage:
                # message_delta repeats only some totals, so the ones from message_start stay.
                self._claude |= {k: v for k, v in usage.items() if v is not None}
                self.usage = _claude(self._claude)
            else:
                self.usage = _openai(usage, data.get("service_tier"), self.service)

    def feed(self, chunk: bytes) -> None:
        """Take raw event-stream bytes, split anywhere."""
        self._buffer += chunk
        while match := BLANK_LINE.search(self._buffer):
            block = bytes(self._buffer[: match.start()])
            del self._buffer[: match.end()]
            if self._skipping:
                self._skipping = False
            else:
                self._block(block)
        if len(self._buffer) > MAX_EVENT:
            del self._buffer[:-3]  # keep enough to notice the blank line that ends it
            self._skipping = True

    def _block(self, block: bytes) -> None:
        lines = [line[5:].strip() for line in block.splitlines() if line.startswith(b"data:")]
        if lines == [b"[DONE]"]:
            self.done = True
        elif lines:
            try:
                self.event(json.loads(b"\n".join(lines)))
            except (ValueError, RecursionError):
                return

    def body(self, content: bytes) -> None:
        """Take a complete JSON reply."""
        try:
            self.event(json.loads(content))
        except (ValueError, RecursionError):
            return

    def finish(self) -> None:
        if self._buffer and not self._skipping:
            self._block(bytes(self._buffer))
        self._buffer.clear()

    def record(self, *, free: bool, billable: bool, limited: bool = False) -> dict[str, Any]:
        """Columns for the request history. An unknown cost stays None instead of zero.

        Under a spending limit, a call with no listed price counts at the service's dearest.
        """
        usage, free = self.usage, free or not billable
        if usage is None:
            return {"estimated_cost_usd": 0 if free else None}
        estimate = 0 if free else cost(self.service, self.model, usage)
        if estimate is None and limited:
            estimate = ceiling(self.service, usage)
        return {
            "input_tokens": usage.input,
            "output_tokens": usage.output,
            "provider_cost_usd": usage.cost_usd,
            "estimated_cost_usd": None if usage.cost_usd is not None else estimate,
        }
