"""Local configuration and dated provider registry."""

from __future__ import annotations

import functools
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

STREAM_USAGE_MODES = {"passthrough", "inject"}
RESET_RULES = {"", "midnight_pt"}


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    last_verified: str
    # Explicit, evidence-backed quirk flags (docs/live-provider-notes.md). The defaults are
    # plain OpenAI-compatible behaviour, so unverified presets change nothing.
    stream_usage: str = "passthrough"  # "inject": request stream usage for local accounting
    reset_rule: str = ""  # "midnight_pt": daily quota evidence resets at Pacific midnight

    def __post_init__(self) -> None:
        if self.stream_usage not in STREAM_USAGE_MODES:
            raise ValueError(f"Unknown stream_usage mode for {self.id}")
        if self.reset_rule not in RESET_RULES:
            raise ValueError(f"Unknown reset_rule for {self.id}")


@functools.cache
def registry() -> Mapping[str, Provider]:
    """Return the bundled provider registry (read-only, parsed once per process)."""
    path = Path(__file__).parent / "registry" / "providers.toml"
    rows = tomllib.loads(path.read_text(encoding="utf-8"))["providers"]
    return MappingProxyType({key: Provider(key, **value) for key, value in rows.items()})


def data_directory() -> Path:
    override = os.environ.get("QUOTAMESH_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "QuotaMesh"
    return Path.home() / ".local" / "share" / "quotamesh"
