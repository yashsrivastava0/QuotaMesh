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
import tomllib
from collections.abc import Callable, Iterable, Iterator
from itertools import chain, islice
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

from quotamesh.envfile import MAX_VALUE
from quotamesh.recognize import AWS_ID, DATABASES, entropy, recognize, service_for_url, words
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
        data = json.loads(text)
        rows = chain(_flat(data, []), _allowed(data))
        pairs: Iterable[tuple[str, str]] = list(islice(rows, MAX_PAIRS))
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
# Where a format takes any characters, in code it still ends at a quote or a placeholder.
BOUND = r"[^\s\"'`<>\\{}$]"
BOUND_EDGE = r"(?<![\w-])(?:{})(?![\w-]|/?[{{$<])"
# What a key can be made of. No format is shorter than 14 characters, and looking only in runs
# of these is several times faster than looking through whole files.
RUN_BYTES = bytes(
    byte if re.fullmatch(r"[\w.,:/|~%=@*+-]", chr(byte), re.ASCII) else 32 for byte in range(256)
)

# Formats that start with nothing fixed: parts of which one must be there, and a pattern that
# must match before the whole file is read for the format.
SIGNS: dict[str, tuple[tuple[bytes, ...], bytes | None]] = {
    "ably": ((), rb":(?<=[\w-]{6}\.[\w-]{6}:)[\w-]{43}"),
    "asana": ((), rb"/\d{10}"),
    "axiom": ((b"xaat-", b"xapt-"), None),
    "azure": ((b"8Q~",), None),
    "cloudflare": ((b"cfut_", b"cfat_"), None),
    "cursor": ((b"key_", b"crsr_"), rb"_[a-f0-9]{64}"),
    "deepl": ((b":fx",), None),
    "deno_deploy": ((b"ddp_", b"ddo_", b"ddw_"), None),
    "digitalocean": ((b"doo_v1_", b"dop_v1_", b"dor_v1_"), None),
    "discord": ((), rb"\.[\w-]{6}\.[\w-]{27}"),
    "discord_webhook": ((b"/api/webhooks/",), None),
    "fal": ((), rb":(?<=-[a-f0-9]{12}:)[a-f0-9]{32}"),
    "fly": ((b"fm1_", b"fm1a_", b"fm1r_", b"fm2_", b"fm2a_", b"fm2r_"), None),
    "ghost": ((), rb":(?<=[a-f0-9]{24}:)[a-f0-9]{64}"),
    "gitlab": ((b"gldt-", b"glrt-", b"glcbt-", b"glptt-", b"glagent-"), None),
    "launchdarkly": ((b"api-", b"sdk-", b"mob-"), rb"-[a-f0-9]{8}-[a-f0-9-]{27}"),
    "mailchimp": ((b"-us",), rb"-us(?<=[a-f0-9]{32}-us)\d"),
    "mailgun": ((), rb"-(?<=[a-f0-9]{32}-)[a-f0-9]{8}-[a-f0-9]{8}"),
    "make": ((b".make.com/",), None),
    "mollie": ((b"live_", b"test_"), rb"(?:live|test)_[A-Za-z0-9]{30}"),
    "netlify": ((b"nfp_", b"nfc_", b"nfu_"), None),
    "slack": ((b"hooks.slack.com/services/",), None),
    "sonar": ((b"squ_", b"sqp_", b"sqa_"), None),
    "teams": ((b".webhook.office.com/webhookb2/",), None),
    "telegram": ((), rb":(?<=\d{8}:)[\w-]{35}"),
    "terraform": ((b".atlasv1.",), None),
    "twitter": ((b"A" * 20,), None),
    "vercel": ((b"vcp_", b"vci_", b"vca_"), None),
    "wallet": ((b"0x",), rb"0x[a-fA-F0-9]{64}"),
    "woocommerce": ((b"ck_", b"cs_"), None),
    "zai": ((), rb"\.(?<=[a-f0-9]{32}\.)[A-Za-z0-9]{16}"),
    "zapier": ((b"hooks.zapier.com/hooks/catch/",), None),
}


def _mixed(text: str) -> bool:
    """Small and capital letters and digits, as random characters have and names rarely do."""
    return all(re.search(kind, text) for kind in ("[a-z]", "[A-Z]", r"\d"))


def _bot_token(value: str, text: str) -> bool:
    """The first part of a Discord bot's token is its number, written as base64."""
    first = value.split(".")[0]
    try:
        return base64.b64decode(first + "=" * (-len(first) % 4), validate=True).isdigit()
    except binascii.Error:
        return False


def _telegram(value: str, text: str) -> bool:
    secret = value.split(":", 1)[1]
    ours = secret.startswith("AA") or "telegram" in text.lower()
    return ours and not re.fullmatch(r"[a-f0-9]+|[a-z_-]+", secret)


def _says(words: str) -> Callable[[str, str], bool]:
    """Whether the file names the service somewhere, as code that uses its key does."""
    pattern = re.compile(words)
    return lambda value, text: bool(pattern.search(text))


_zai = _says(r"(?i)(?<![a-z])(?:z\.ai|zai|zhipu|bigmodel)")
_cursor = _says(r"CURSOR_|cursor\.com|(?i:cursor[_-]?(?:api[_-]?key|sdk|agent))")


# Formats that other things look like, such as hashes, so code has to show a little more.
PROVES: dict[str, Callable[[str, str], bool]] = {
    "ably": _says(r"(?i)(?<![a-z])ably"),
    "asana": _says(r"(?i)asana"),
    "cursor": lambda value, text: value.startswith("crsr_") or _cursor(value, text),
    "fal": _says(r"(?i)@fal-ai|(?<![a-z])(?:fal[_-]|falai|fal\.(?:ai|run)(?![a-z]))"),
    "ghost": _says(r"(?i)ghost"),
    "mailchimp": _says(r"(?i)mailchimp|mandrill|list-manage|(?<![a-z])mc_api"),
    "mailgun": _says(r"(?i)mailgun"),
    "discord": _bot_token,
    "launchdarkly": lambda value, text: bool(re.search("(?i)launchdarkly|ldclient|ld_sdk", text)),
    "mollie": lambda value, text: _mixed(value[5:]),
    "telegram": _telegram,
    # Pictures as base64 are full of A: a real token is encoded for addresses, or named.
    "twitter": lambda value, text: (
        len(set(value[20:])) >= 10 and bool(re.search("%|(?i:twitter|bearer)", value + text))
    ),
    "zai": lambda value, text: (
        _zai(value, text) and bool(re.search(r"\d|[a-z].*[A-Z]|[A-Z].*[a-z]", value[33:]))
    ),
}


class Search(NamedTuple):
    parts: tuple[bytes, ...]  # one of these is in the file; none means every file is read
    probe: re.Pattern[bytes] | None  # must match a run before the whole file is read
    proves: Callable[[str, str], bool] | None
    open_ended: bool  # the value takes any characters, so its end is cut with care
    pattern: re.Pattern[str]


def _searches() -> list[Search]:
    """Every value format, so most files are done after a plain text search."""
    found: dict[tuple, list[str]] = {}
    for service in services().values():
        if service.id == "private_key":
            continue  # spread over lines, so it is read by itself
        for pattern in (p.pattern for p in service.values):
            start = fixed_start(pattern)
            if len(start) >= 3 and not start.startswith("http"):
                parts, probe = (start.encode(),), None
            else:
                parts, probe = SIGNS.get(service.id, ((), None))
            proves = PROVES.get(service.id)
            bounded, open_ended = re.subn(r"\\S|(?<!\\)\.(?=\*)", lambda _: BOUND, pattern)
            found.setdefault((parts, probe, proves, bool(open_ended)), []).append(bounded)
    searches = []
    for (parts, probe, proves, open_ended), patterns in found.items():
        joined = "|".join(patterns)
        if probe is None and not open_ended:
            probe = joined.encode()  # a value of these has no other characters than a run
        edged = (BOUND_EDGE if open_ended else EDGE).format(joined)
        searches.append(
            Search(parts, probe and re.compile(probe), proves, open_ended, re.compile(edged))
        )
    return searches


SEARCHES: list[Search] = []

# No "-----" lies between the two lines, so a file of first lines alone takes no time.
PRIVATE_KEY = re.compile(
    r"-----BEGIN ([A-Z ]*PRIVATE KEY)-----((?:(?!-----)[\s\S]){0,16000}?)-----END \1-----"
)


def _private_key(label: str, inner: str) -> str | None:
    """The key between its first and last line, however a program writes it. None without one."""
    inner = re.sub(r"\\[rn]", "\n", inner)
    inner = re.sub(r"[\"'`]\s*[+,.]?\s*\\?\s*[\"'`]", "\n", inner)  # "…" + "…"
    rows, length = [], 0
    for row in inner.split("\n"):
        row = re.sub(r"^(?:#|//(?=\s)|\*(?=\s))\s*", "", row.strip(" \t\r\\\"'`,"))
        if re.match(r"(?:Proc-Type|DEK-Info|Comment): ", row):
            rows.append(row)
            continue
        for word in row.split():
            if len(word) < 4 or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", word):
                return None  # a sentence, a placeholder or a variable
            rows.append(word)
            length += len(word)
    if length < 48:
        return None
    return "\n".join([f"-----BEGIN {label}-----", *rows, f"-----END {label}-----"])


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


def _found(content: bytes) -> Iterator[tuple[int, int, str]]:
    """(start, end, value) of everything in a file whose format proves what it is."""
    if not SEARCHES:
        SEARCHES.extend(_searches())
    words = content.translate(RUN_BYTES).split()
    runs = b"\n".join({word for word in words if len(word) >= 14})
    text = None
    for parts, probe, proves, open_ended, pattern in SEARCHES:
        if parts:
            for part in parts:
                if part in runs:
                    break
            else:
                continue
        if probe and not probe.search(runs):
            continue
        if text is None:
            text = content.decode("utf-8", "replace")
        for match in pattern.finditer(text):
            value = match.group().rstrip(".,;:)]*") if open_ended else match.group()
            if ONLY_WORDS.fullmatch(value) or _in_data(text, *match.span()):
                continue
            if proves is None or proves(value, text):
                yield *match.span(), value
    if b"PRIVATE KEY-----" in content:
        for match in PRIVATE_KEY.finditer(content.decode("utf-8", "replace")):
            if value := _private_key(*match.groups()):
                yield *match.span(), value


def code(content: bytes) -> Iterator[Row]:
    """Only values whose format proves what they are; a name alone is not enough here."""
    hits = sorted(_found(content))
    text = content.decode("utf-8", "replace") if hits else ""
    for first, end, value in hits:
        if len(value) > MAX_VALUE:
            continue
        start = text.rfind("\n", 0, first) + 1
        before = text[start:first].rstrip("\"'`\\ b")
        named = ASSIGNED.search(before[-200:])
        around = text[max(0, first - 400) : end + 400]
        if value.startswith("AIza") and FIREBASE.search(around):
            named = {1: "firebase_apiKey"}  # the web app's own settings, which are public
        if value.startswith("-----"):
            named = None  # what a key is called does not change that it is one
        comment = before.lstrip().startswith(("#", "//", "*"))
        number = text.count("\n", 0, first) + 1
        yield (named[1] if named else "in code"), value, number, comment


# --- Settings of AI assistants -------------------------------------------------------------------


def _table(data, name: str) -> dict:
    found = data.get(name) if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def codex(text: str) -> Iterator[Row]:
    """``.codex/config.toml``: only variables and headers. Beside them are names of variables,
    such as ``bearer_token_env_var``, which would look like keys.

    https://developers.openai.com/codex/config-reference
    """
    data = tomllib.loads(text)
    tables = [("", _table(_table(data, "shell_environment_policy"), "set"))]
    for section in ("mcp_servers", "model_providers"):
        for name, entry in _table(data, section).items():
            tables += [(name, _table(entry, part)) for part in ("env", "http_headers")]
    for parent, table in tables:
        for name, value in table.items():
            if isinstance(value, str):
                yield _joined([parent], name), value, _line(text, value), False


# "Yes, and don't ask again" saves the whole command, with the key that was in it.
# https://code.claude.com/docs/en/permissions
RULE = re.compile(r"(?:Bash|PowerShell)\((.*?)(?::\*)?\)?", re.DOTALL)
SET = re.compile(  # NAME=value, NAME="value" and, in PowerShell, $env:NAME = "value"
    r"(?:\$env:([A-Za-z_]\w*)\s*=\s*|(?<![\w$.?&/:%-])([A-Za-z_]\w*)=)"
    r"(?:(\\?[\"'])([^\"'\n]*?)\3|([^\s\"'`;&|<>()\\]+))"
)
HEADER = re.compile(
    r"(?:-H|--header)[\s=]*(\\?[\"'])\s*(?:[Xx]-)?([A-Za-z][\w-]*)\s*:\s*([^\"'\n]+?)\s*\1"
)
SCHEME = re.compile(r"(?:Bearer|Token|Bot|Key|ApiKey)\s+", re.IGNORECASE)
ADDRESS = re.compile(r"\b[a-z][a-z0-9+]{1,20}://[^\s\"'`<>\\]+")
THIS_COMPUTER = re.compile(r"\blocalhost\b|\b127\.0\.0\.1\b|\b0\.0\.0\.0\b|\[::1\]|\.internal\b")
ORDINARY = re.compile(
    r"(?i)test|example|dummy|fake|sample|local|secret|passw|change|demo|mock|your|admin|root"
    r"|postgres|1234|abcd"
)
# Headers and variables that are called key or token and open nothing.
PASSING = frozenset(
    [
        "IDEMPOTENCY",
        "WEBSOCKET",
        "SOCKET",
        "CSRF",
        "XSRF",
        "CACHE",
        "SORT",
        "PAGE",
        "NEXT",
        "CONTINUATION",
    ]
)


def _allowed(data) -> Iterator[tuple[str, str]]:
    """Keys in the commands that an assistant may run without asking."""
    rules = _table(data, "permissions")
    for kind in ("allow", "ask", "deny"):
        for rule in rules[kind] if isinstance(rules.get(kind), list) else ():
            if isinstance(rule, str) and (command := RULE.fullmatch(rule)):
                yield from _command(command[1])


def _command(text: str) -> Iterator[tuple[str, str]]:
    """Only what is a key beyond doubt: most commands set harmless things, or test something."""
    here, seen = bool(THIS_COMPUTER.search(text)), set()
    urls = ADDRESS.findall(text)
    pairs = [(m[1] or m[2], m[4] or m[5] or "") for m in SET.finditer(text)]
    known = list({s.names[0] for url in urls if (s := service_for_url(url)) and s.names})
    for m in HEADER.finditer(text):
        name = _name(m[2])
        if len(known) == 1 and {"KEY", "TOKEN", "AUTHORIZATION"} & set(words(name)):
            # https://api.mistral.ai says whose key is behind "Authorization: Bearer".
            name = "_".join((*known[0], "API_KEY"))
        pairs.append((name, SCHEME.sub("", m[3], count=1)))
    databases = [url for url in urls if re.split(r"[+:]", url)[0] in DATABASES]
    pairs += [("DATABASE_URL", url) for url in databases]
    for name, value in pairs:
        if value not in seen and (AWS_ID.fullmatch(value) or _is_key(name, value, here)):
            seen.add(value)
            yield name, value
    for name, value, _, _ in code(text.encode("utf-8", "replace")):
        if not any(value in other for other in seen):
            seen.add(value)
            yield "in code" if f"{name}:{value}@" in text else name, value  # https://me:key@host


def _is_key(name: str, value: str, here: bool) -> bool:
    if re.search(r"[\s$`*<>]", value) or not (match := recognize(name, value)):
        return False
    if match.certain:
        return not (here and match.service == "database")
    # A token that describes itself is mostly somebody's sign-in, which ends soon.
    if here or value.startswith("eyJ") or ORDINARY.search(value) or set(words(name)) & PASSING:
        return False
    if match.kind == "password":
        return len(value) >= 8
    if re.search(r"\.[a-z]\w{1,4}$", value):  # the name of a file
        return False
    longest = max(re.split(r"[^A-Za-z0-9]+", value), key=len)
    mixed = re.search(r"[0-9]", longest) and re.search(r"[A-Za-z]", longest)
    plain = re.fullmatch(r"[A-Za-z]+\d*|\d+[A-Za-z]*", longest)
    return bool(mixed) and not plain and len(longest) >= 12 and entropy(value) >= 3
