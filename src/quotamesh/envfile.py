"""Safe, minimal ``.env`` parsing.

Values are wrapped in :class:`Secret` and never appear in warnings, errors or reprs.
There is no interpolation or command substitution, so a file can never execute or expand
anything. Quoted values and PEM blocks may span lines.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

MAX_BYTES = 64 * 1024
MAX_LINES = 1000
MAX_VALUE = 16384
MAX_JOINED_LINES = 100  # a quoted value or PEM block never spans more than this

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PLACEHOLDER = re.compile(
    r"(?i)^(?:your[_\-\s].*|<.*>|\[.*\]|changeme|change[_\-]me|replace[_\-]?me.*|x{3,}"
    r"|\.{3,}|todo|placeholder|none|null|empty|sk-\.\.\.|sk-x+)$"
)

# Provider key names recognised for import. Numbered suffixes (GEMINI_API_KEY_2) let
# one provider contribute several keys to a pool.
PROVIDER_PREFIXES = {
    "OPENAI": "openai",
    "GEMINI": "gemini",
    "GOOGLE": "gemini",
    "GROQ": "groq",
    "NVIDIA": "nim",
    "ANTHROPIC": "anthropic",
    "XAI": "xai",
    "OPENROUTER": "openrouter",
    "CEREBRAS": "cerebras",
    "MISTRAL": "mistral",
}
_PROVIDER_NAME = re.compile(r"^(" + "|".join(PROVIDER_PREFIXES) + r")_API_KEY(?:_([1-9][0-9]?))?$")

# Suggestions only: the user confirms each plan. Paid and unknown plans stay blocked
# until a profile explicitly allows paid use.
SUGGESTED_PLANS = {
    "openai": "PAID",
    "gemini": "FREE",
    "groq": "FREE",
    "nim": "TRIAL_CREDIT",
}


class EnvFileError(ValueError):
    """Unreadable input. Messages never include file content."""


NOT_A_FILE = (
    "Not an ordinary file, so it was not opened. Password managers such as 1Password make these."
)


def contents(path: Path, limit: int = MAX_BYTES) -> bytes:
    """The bytes of an ordinary file. Opening a named pipe would wait until somebody writes."""
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise EnvFileError(NOT_A_FILE)
    if info.st_size > limit:
        raise EnvFileError(f"Larger than {limit // 1024} KiB, so it was skipped")
    return path.read_bytes()


WINDOWS = "an old Windows encoding"


def decoded(content: bytes) -> tuple[str, str | None]:
    """The text of a file, and its encoding when that is not UTF-8.

    ``>`` in Windows PowerShell writes UTF-16, and old editors write accents as single bytes.
    """
    wide = content[:2] in {b"\xff\xfe", b"\xfe\xff"}
    try:
        text, encoding = content.decode("utf-16" if wide else "utf-8"), "UTF-16" if wide else None
    except UnicodeDecodeError:
        text, encoding = "\0" if wide else content.decode("cp1252", "replace"), WINDOWS
    if encoding and re.search(r"[\0-\x08\x0e-\x1f\x7f]", text):
        raise EnvFileError("Not readable text")
    return text, encoding


def text_of(path: Path, limit: int = MAX_BYTES) -> str:
    """The text of an ordinary file in whatever encoding it has, without a byte order mark."""
    return decoded(contents(path, limit))[0].removeprefix("\ufeff")


class Secret:
    """A value that does not print itself."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        self._value = value

    def reveal(self) -> str:
        return self._value

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self._value.encode()).hexdigest()[:8]

    def __len__(self) -> int:
        return len(self._value)

    def __repr__(self) -> str:
        return f"Secret(len={len(self._value)}, fp={self.fingerprint})"

    __str__ = __repr__


@dataclass(frozen=True)
class EnvEntry:
    name: str
    value: Secret
    line: int


@dataclass(frozen=True)
class Assignment:
    """One ``NAME=value`` in file order, including commented-out and repeated ones."""

    name: str
    value: Secret | None
    line: int
    end_line: int
    commented: bool = False
    problem: str | None = None


@dataclass(frozen=True)
class ParsedEnv:
    entries: dict[str, EnvEntry] = field(default_factory=dict)
    warnings: list[tuple[int, str]] = field(default_factory=list)


def provider_for(name: str) -> str | None:
    """Return the provider id for a recognised key variable name."""
    match = _PROVIDER_NAME.fullmatch(name)
    return PROVIDER_PREFIXES[match.group(1)] if match else None


def suggested_plan(provider_id: str | None) -> str:
    return SUGGESTED_PLANS.get(provider_id or "", "UNKNOWN")


def is_placeholder(value: str) -> bool:
    text = value.strip()
    return not text or bool(_PLACEHOLDER.fullmatch(text))


def _value(raw: str, breaks: bool = False) -> tuple[str | None, str | None]:
    """Parse the text after ``=``. Returns (value, problem)."""
    if quoted := re.fullmatch(r"`([^`]*)`\s*(?:#.*)?", raw):
        return quoted[1], None
    if raw[:1] == '"':
        chars, escaped = [], False
        for index, char in enumerate(raw[1:], start=1):
            if escaped:
                kept = char if char in '"\\' else "\\" + char
                chars.append({"n": "\n", "r": "\r"}.get(char, kept) if breaks else kept)
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                rest = raw[index + 1 :]
                break
            else:
                chars.append(char)
        else:
            return None, "Unterminated double-quoted value"
        value = "".join(chars)
    elif raw[:1] == "'":
        end = raw.find("'", 1)
        if end < 0:
            return None, "Unterminated single-quoted value"
        value, rest = raw[1:end], raw[end + 1 :]
    else:
        match = re.search(r"\s#", raw)
        return (raw[: match.start()] if match else raw).rstrip(), None
    if rest.strip() and not re.match(r"\s*(?:;\s*)?(?:#|$)|;\s+export\s", rest):
        return None, "Unexpected text after a quoted value"
    return value, None


def decode(content: str | bytes) -> str:
    """Return bounded text. Raises :class:`EnvFileError` for unreadable input."""
    if isinstance(content, bytes):
        if len(content) > MAX_BYTES:
            raise EnvFileError("The file is larger than 64 KiB")
        try:
            content = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise EnvFileError("The file is not UTF-8 text") from None
    elif len(content.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise EnvFileError("The file is larger than 64 KiB")
    content = content.removeprefix("\ufeff")
    if len(content.splitlines()) > MAX_LINES:
        raise EnvFileError("The file has more than 1000 lines")
    return content


def _joined(lines: list[str], index: int, raw: str, breaks: bool) -> tuple[str | None, int]:
    """Extend a quoted value or PEM block over the following lines, when it really closes."""
    following = lines[index + 1 : index + 1 + MAX_JOINED_LINES]
    if raw[:1] in {'"', "'"}:
        text = raw
        for offset, line in enumerate(following, start=1):
            text += "\n" + line
            if raw[0] in line:
                value, problem = _value(text, breaks)
                # Any problem means the quote was simply left open; keep lines separate.
                return (None if problem else value), index + offset
    elif raw.startswith("-----BEGIN") and "-----END" not in raw:
        text = raw
        for offset, line in enumerate(following, start=1):
            text += "\n" + line.strip()
            if line.strip().startswith("-----END"):
                return text, index + offset
    return None, index


def assignments(content: str | bytes, *, breaks: bool = False) -> Iterator[Assignment]:
    """Yield every assignment with its line span; commented-out ones are flagged.

    With ``breaks``, ``\\n`` in double quotes becomes a line break, as it does in a program.
    """
    lines = decode(content).splitlines()
    index = -1
    while (index := index + 1) < len(lines):
        number, text = index + 1, lines[index].strip()
        if not text:
            continue
        commented = text.startswith("#")
        if commented:
            text = text.lstrip("#").lstrip()
        if text.startswith(("export ", "export\t")):
            text = text[7:].lstrip()
            if "'" not in text and '"' not in text:  # a shell reads this, so ``;`` ends the value
                text = re.split(r";\s*(?:$|#|export\s)", text)[0]
        name, separator, raw = text.partition("=")
        # In ``KEY= # where to get it`` the value is empty.
        name, raw = name.strip(), "" if re.match(r"\s+#", raw) else raw.strip()
        if commented:
            # Prose in comments is ignored; only something shaped like NAME=value counts.
            if separator and _NAME.fullmatch(name) and raw:
                value, problem = _value(raw)
                if not problem and len(value) <= MAX_VALUE and value.isprintable():
                    yield Assignment(name, Secret(value), number, number, commented=True)
            continue
        if not separator:
            yield Assignment("", None, number, number, problem="Expected NAME=value")
            continue
        if not _NAME.fullmatch(name):
            yield Assignment("", None, number, number, problem="Invalid variable name")
            continue
        value, problem = _value(raw, breaks)
        end = index
        if problem or raw.startswith("-----BEGIN"):
            joined, end = _joined(lines, index, raw, breaks)
            if joined is None:
                end = index
            else:
                value, problem = joined, None
        if problem is None and any(
            ord(char) == 127
            or ord(char) < 32
            and not (char in "\n\t" and end > index or char in "\n\r\t" and breaks)
            for char in value
        ):
            problem = "Value contains control characters"
        elif problem is None and len(value) > MAX_VALUE:
            problem = "Value is too long"
        yield Assignment(name, None if problem else Secret(value), number, end + 1, problem=problem)
        index = end


def loaded(content: str | bytes) -> dict[str, str]:
    """What a program gets from this file. Nothing is expanded, so ``$`` stays ``$``."""
    return {
        item.name: item.value.reveal()
        for item in assignments(content, breaks=True)
        if item.value is not None and not item.commented
    }


def parse_env(content: str | bytes) -> ParsedEnv:
    """Parse ``.env`` text. Raises :class:`EnvFileError` only for unreadable input."""
    parsed = ParsedEnv()
    for item in assignments(content):
        if item.commented:
            continue
        if item.problem:
            parsed.warnings.append((item.line, item.problem + "; line ignored"))
            continue
        if item.name in parsed.entries:
            previous = parsed.entries[item.name].line
            parsed.warnings.append(
                (item.line, f"Duplicate of line {previous}; the later value is used")
            )
        parsed.entries[item.name] = EnvEntry(item.name, item.value, item.line)
    return parsed
