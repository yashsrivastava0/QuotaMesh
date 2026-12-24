"""Read ``NAME = value`` pairs out of files that are not ``.env`` files.

Settings in YAML, JSON, INI, properties, Terraform and property lists, plus keys written straight
into code. Everything is read as text: nothing is executed, expanded or followed. Problems are
silent, because these files are not written for QuotaMesh.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterable, Iterator
from itertools import islice
from urllib.parse import unquote, urlsplit

from quotamesh.envfile import MAX_VALUE
from quotamesh.services import fixed_start, services

Row = tuple[str, str, int, bool]  # variable, value, line, commented out

MAX_PAIRS = 5000


def _name(text: str) -> str:
    return re.sub(r"\W+", "_", text).strip("_")


def _joined(parents: list[str], key: str) -> str:
    """``stripe: secret_key:`` is about Stripe; an upper-case name already says everything."""
    if re.fullmatch(r"[A-Z][A-Z0-9_]*", key) and "_" in key:
        return key
    return "_".join(filter(None, (_name(part) for part in [*parents[-2:], key])))


def _clean(value: str) -> str:
    """A value without quotes, a trailing comma or a comment."""
    value = value.strip()
    if value[:1] in {'"', "'"}:
        end = value.find(value[0], 1)
        return value[1:end] if end > 0 else ""
    return re.split(r"\s+[#;]|\s+//", value)[0].rstrip(", ")


LINE = re.compile(
    r"^(?P<indent>\s*)(?P<item>-\s+)?:?(?P<quote>[\"']?)(?P<key>[@/\w][\w.@/:$-]*?)(?P=quote)"
    r"\s*(?P<sign>:(?=\s|$)|=)\s*(?P<value>.*)$"
)


def lines(text: str) -> Iterator[Row]:
    """YAML, INI, ``.properties``, ``.tfvars``, ``.npmrc`` and similar: one pair per line.

    Indentation gives nested YAML keys their context, which is enough to name a service.
    """
    parents: list[tuple[int, str]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        # ``//registry.npmjs.org/:_authToken=`` in .npmrc is a setting, not a comment.
        if stripped.startswith(("#", ";")) or re.match(r"//(?!\S+/:)|$", stripped):
            continue
        if section := re.fullmatch(r"\[+\s*\"?([\w .:/-]+?)\"?\s*\]+", stripped):
            parents = [(-1, section[1])]
            continue
        found = LINE.match(re.sub(r"^(\s*-\s+)([\"'])(\w+=.*)\2\s*$", r"\1\3", raw))
        if not found:
            continue
        indent = len(found["indent"]) + len(found["item"] or "")
        while parents and parents[-1][0] >= indent:
            parents.pop()
        value = found["value"].strip()
        if found["sign"] == ":" and not value:
            parents.append((indent, found["key"]))
        elif value[:1] not in {"{", "[", "|", ">", "&", "*", "!"}:
            key = found["key"].rsplit(":", 1)[-1] if "/" in found["key"] else found["key"]
            yield _joined([p for _, p in parents], key), _clean(value), number, False


def _line(text: str, value: str) -> int:
    position = text.find(value)
    if position < 0:
        position = max(text.find(json.dumps(value)[1:-1]), 0)
    return text.count("\n", 0, position) + 1


def _flat(data, parents: list[str]) -> Iterator[tuple[str, str]]:
    if isinstance(data, list):
        for item in data[:500]:
            yield from _flat(item, parents)
        return
    if not isinstance(data, dict):
        return
    label, value = data.get("name", data.get("key")), data.get("value")
    if isinstance(label, str) and isinstance(value, str):  # [{"name": "X", "value": "…"}]
        yield _name(label), value
    for key, item in data.items():
        if isinstance(item, str):
            yield _joined(parents, str(key)), item
        else:
            yield from _flat(item, [*parents, str(key)])


def tree(text: str) -> Iterator[Row]:
    """JSON, also with comments: then only ``"key": "value"`` pairs, without their context."""
    try:
        pairs: Iterable[tuple[str, str]] = list(islice(_flat(json.loads(text), []), MAX_PAIRS))
    except (ValueError, RecursionError):
        found = re.finditer(r'"([\w.$:/@-]+)"\s*:\s*"((?:[^"\\\n]|\\.)*)"', text)
        pairs = ((_name(m[1]), m[2]) for m in found)
    for name, value in islice(pairs, MAX_PAIRS):
        if not re.search(r"[\ud800-\udfff]", name + value):  # half a character, which is no text
            yield name, value, _line(text, value), False


def plist(text: str) -> Iterator[Row]:
    for found in re.finditer(r"<key>([^<]+)</key>\s*<string>([^<]*)</string>", text):
        yield _name(found[1]), found[2], text.count("\n", 0, found.start(2)) + 1, False


def shell(text: str) -> Iterator[Row]:
    """Only ``export NAME=value`` and its relatives: a profile also holds ordinary commands."""
    pattern = re.compile(
        r"^\s*(?:export\s+|set\s+-\S*x\S*\s+|\$env:|setx?\s+)([A-Za-z_]\w*)(?:\s*=\s*|\s+)(.+)$",
        re.IGNORECASE,
    )
    for number, raw in enumerate(text.splitlines(), start=1):
        if found := pattern.match(raw):
            yield found[1], _clean(found[2]), number, False


NOTE = re.compile(r"\s*(?:[-*•]\s+)?(?:export\s+)?([^\W\d][\w .()/-]{0,60}?)\s*[:=]\s*(\S.*)")


def note(text: str) -> Iterator[Row]:
    """``API key: …`` or ``NAME=value`` on a line of its own, as people write it into a note."""
    for number, raw in enumerate(text.splitlines(), start=1):
        if found := NOTE.match(raw):
            yield spoken(found[1]), _clean(found[2]), number, False


def spoken(text: str) -> str:
    """A name as people say it, as a variable: "OpenAI API key" is about OPENAI, not OPEN_AI."""
    return _name(text).upper()


# --- Files of single tools -------------------------------------------------------------------

LINKS = {
    # (folder, file): {field: variable}
    (".vercel", "project.json"): {"projectId": "VERCEL_PROJECT_ID", "orgId": "VERCEL_TEAM_ID"},
    (".netlify", "state.json"): {"siteId": "NETLIFY_SITE_ID"},
    ("", ".firebaserc"): {"default": "FIREBASE_PROJECT_ID"},
    ("", "wrangler.toml"): {"account_id": "CLOUDFLARE_ACCOUNT_ID"},
    ("", "wrangler.json"): {"account_id": "CLOUDFLARE_ACCOUNT_ID"},
    ("", "wrangler.jsonc"): {"account_id": "CLOUDFLARE_ACCOUNT_ID"},
    ("supabase", "config.toml"): {"project_id": "SUPABASE_PROJECT_ID"},
}


def link(text: str, fields: dict[str, str]) -> Iterator[Row]:
    """The project and team IDs a hosting tool leaves in a folder it was linked to."""
    for field, variable in fields.items():
        pattern = rf'^(?!\s*(?:#|//))(?:.*[\s{{,])?"?{field}"?\s*[:=]\s*"([^"]+)"'
        found = re.search(pattern, text, re.MULTILINE)
        if found:
            yield variable, found[1], text.count("\n", 0, found.start(1)) + 1, False


def git_credentials(text: str) -> Iterator[Row]:
    """``https://user:token@host`` lines, as Git's own store writes them."""
    for number, raw in enumerate(text.splitlines(), start=1):
        try:
            url = urlsplit(raw.strip())
            if url.password and url.hostname:
                name = url.hostname.split(".")[-2] if "." in url.hostname else url.hostname
                yield f"{_name(name).upper()}_TOKEN", unquote(url.password), number, False
                yield f"{_name(name).upper()}_USERNAME", unquote(url.username or ""), number, False
        except (ValueError, IndexError):
            continue


def netrc(text: str) -> Iterator[Row]:
    host = login = ""
    for found in re.finditer(r"\b(machine|login|password)\s+(\S+)", text):
        kind, value = found.groups()
        number = text.count("\n", 0, found.start()) + 1
        if kind == "machine":
            host, login = _name(value.removeprefix("api.").split(".")[0]).upper(), ""
        elif kind == "login":
            login = value
            yield f"{host}_USERNAME", login, number, False
        else:
            yield f"{host}_TOKEN", value, number, False


def docker(text: str) -> Iterator[Row]:
    """Registry logins in Docker's ``config.json``; most computers use a credential store."""
    try:
        registries = json.loads(text).get("auths", {})
        for host, entry in registries.items():
            user, _, password = base64.b64decode(entry.get("auth", "")).decode().partition(":")
            if password:
                name = "DOCKER" if "docker.io" in host else _name(host).upper()
                yield f"{name}_USERNAME", user, _line(text, host), False
                yield f"{name}_TOKEN", password, _line(text, host), False
    except (ValueError, AttributeError, TypeError, binascii.Error):
        return


def pgpass(text: str) -> Iterator[Row]:
    for number, raw in enumerate(text.splitlines(), start=1):
        parts = re.split(r"(?<!\\):", raw.strip())
        if len(parts) == 5 and not raw.startswith("#"):
            host, port, name, user, password = parts
            port = port if port.isdigit() else "5432"
            address = f"postgresql://{user}:{password}@{host}:{port}/{name.replace('*', '')}"
            yield "DATABASE_URL", address, number, False


# --- Keys written into code --------------------------------------------------------------------

EDGE = r"(?<![\w-])(?:{})(?![\w-])"


def _searches() -> list[tuple[bytes, re.Pattern[str]]]:
    """Every format with a fixed beginning, so most files are done after a plain text search."""
    found: dict[str, list[str]] = {}
    for service in services().values():
        for pattern in service.values:
            prefix = fixed_start(pattern.pattern)
            if len(prefix) >= 3 and not prefix.startswith("http") and "\\s" not in pattern.pattern:
                found.setdefault(prefix, []).append(pattern.pattern)
    return [
        (prefix.encode(), re.compile(EDGE.format("|".join(patterns))))
        for prefix, patterns in found.items()
    ]


SEARCHES: list[tuple[bytes, re.Pattern[str]]] = []
# The name before a value: ``name = "``, ``name: "``, ``env["NAME"] = "`` or ``set("NAME", "``.
ASSIGNED = re.compile(
    r"([A-Za-z_$][\w$]*)\\?[\"']?\]?\s*(?::\s*[\w.<>\[\]]+\s*)?(?::|=|=>|,)\s*[\w.(]*$"
)

# ``re_escape_dash_sequences`` starts like a Resend key and is a variable.
ONLY_WORDS = re.compile(r"[a-z]+(?:[_-][a-z]+)+|[A-Z]+(?:_[A-Z]+)+")


def _in_data(text: str, start: int, end: int) -> bool:
    """Inside a certificate or a picture as base64, where any few letters turn up by chance."""
    if not re.fullmatch(r"[A-Za-z0-9+/=]+", text[start:end]):
        return False
    before = re.search(r"[A-Za-z0-9+/=\r\n]*$", text[max(start - 200, 0) : start]).group()
    after = re.match(r"[A-Za-z0-9+/=\r\n]*", text[end : end + 200]).group()
    return len(before) + len(after) > 100


FIREBASE = re.compile(r"authDomain|messagingSenderId|firebaseapp\.com")


def code(content: bytes) -> Iterator[Row]:
    """Only values whose format proves what they are; a name alone is not enough here."""
    if not SEARCHES:
        SEARCHES.extend(_searches())
    text = None
    for prefix, pattern in SEARCHES:
        if prefix not in content:
            continue
        if text is None:
            text = content.decode("utf-8", "replace")
        for found in pattern.finditer(text):
            if len(found.group()) > MAX_VALUE or ONLY_WORDS.fullmatch(found.group()):
                continue
            if _in_data(text, *found.span()):
                continue
            start = text.rfind("\n", 0, found.start()) + 1
            before = text[start : found.start()].rstrip("\"'`\\ b")
            named = ASSIGNED.search(before[-200:])
            around = text[max(0, found.start() - 400) : found.end() + 400]
            if prefix == b"AIza" and FIREBASE.search(around):
                named = {1: "firebase_apiKey"}  # the web app's own settings, which are public
            comment = before.lstrip().startswith(("#", "//", "*"))
            number = text.count("\n", 0, found.start()) + 1
            yield (named[1] if named else "in code"), found.group(), number, comment
