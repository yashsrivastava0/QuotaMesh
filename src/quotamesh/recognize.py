"""Decide what a variable holds: which service, what kind of secret, or nothing of interest.

Order of evidence: the value's own pattern, a neighbouring API address, the variable name, then
a generic "this is some secret". Ordinary settings such as ``PORT`` or ``LOG_LEVEL`` return None.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from quotamesh.envfile import is_placeholder
from quotamesh.services import Service, services

TOKEN_PREFIX = "sk-qm-"  # a project's own QuotaMesh token, never a secret to import

# Sign-in tokens of a Claude subscription. Anthropic does not allow other tools to collect or
# store them, so they are never imported.
SUBSCRIPTION = re.compile(r"sk-ant-(?:oat|ort|sid)\d*-\S+")
AWS_ID = re.compile(r"(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}")
AWS_SECRET = re.compile(r"[A-Za-z0-9/+=]{40}")

FRAMEWORK_PREFIXES = (
    "NEXT_PUBLIC_",
    "REACT_APP_",
    "EXPO_PUBLIC_",
    "NUXT_PUBLIC_",
    "VITE_",
    "PUBLIC_",
)
SECRET_WORDS = frozenset(
    [
        "KEY",
        "KEYS",
        "APIKEY",
        "TOKEN",
        "TOKENS",
        "SECRET",
        "SECRETS",
        "CREDENTIAL",
        "CREDENTIALS",
        "PAT",
        "WEBHOOK",
        "DSN",
    ]
)
PASSWORD_WORDS = frozenset(["PASSWORD", "PASSWD", "PASS", "PWD", "PASSPHRASE", "PASSCODE", "PIN"])
APP_WORDS = frozenset(
    [
        "JWT",
        "SESSION",
        "COOKIE",
        "COOKIES",
        "NEXTAUTH",
        "AUTH",
        "AUTHJS",
        "ENCRYPTION",
        "ENCRYPT",
        "SIGNING",
        "SIGNATURE",
        "CSRF",
        "DJANGO",
        "FLASK",
        "LARAVEL",
        "RAILS",
        "APP",
        "SALT",
        "HASH",
        "PEPPER",
        "CRON",
        "REVALIDATE",
        "NUXT",
        "BETTER",
    ]
)
# A variable that describes a secret rather than holding one.
PLAIN_WORDS = frozenset(
    [
        "MODEL",
        "MODELS",
        "URL",
        "URI",
        "HOST",
        "PORT",
        "REGION",
        "VERSION",
        "ENDPOINT",
        "PATH",
        "FILE",
        "DIR",
        "FOLDER",
        "ID",
        "IDS",
        "NAME",
        "USER",
        "USERNAME",
        "EMAIL",
        "LENGTH",
        "LIMIT",
        "TTL",
        "EXPIRY",
        "EXPIRES",
        "EXPIRE",
        "EXPIRATION",
        "MINUTES",
        "HOURS",
        "DAYS",
        "SECONDS",
        "ALGORITHM",
        "ALG",
        "ENABLED",
        "DISABLED",
        "PUBLISHABLE",
        "PREFIX",
        "HEADER",
        "TYPE",
        "COUNT",
        "MAX",
        "MIN",
        "SIZE",
        "TIMEOUT",
        "PUBLIC",
        "ROTATION",
        "ISSUER",
        "AUDIENCE",
        "SCOPE",
        "SCOPES",
        "PROVIDER",
        "BUDGET",
        "SOURCE",
        "FORMAT",
    ]
)
DATABASES = [
    "postgres",
    "postgresql",
    "mysql",
    "mariadb",
    "mongodb",
    "redis",
    "rediss",
    "amqp",
    "amqps",
    "mssql",
    "sqlserver",
    "clickhouse",
    "cockroachdb",
    "neo4j",
    "bolt",
    "couchbase",
]
TRIVIAL = frozenset(
    [
        "password",
        "passwd",
        "pass",
        "admin",
        "root",
        "postgres",
        "postgresql",
        "mysql",
        "mongo",
        "mongodb",
        "redis",
        "guest",
        "user",
        "test",
        "testing",
        "dev",
        "development",
        "local",
        "localhost",
        "secret",
        "example",
        "demo",
        "default",
        "toor",
        "123456",
        "12345678",
        "1234",
        "password123",
        "admin123",
        "root123",
        "true",
        "false",
        "yes",
        "no",
        "on",
        "off",
        "none",
        "null",
    ]
)
FAKE = re.compile(
    r"(?i)(?:^|[^a-z])(?:your|my|the|insert|enter|add|paste|put|replace)[\w\- ]*"
    r"(?:key|token|secret|password|here|value)(?:$|[^a-z])|xxxx|placeholder|change[_-]?(?:me|this|it)"
    r"|dummy|<[^>]+>|\*{4,}|\.\.\.|_here$|-here$"
)
REFERENCE = re.compile(
    r"^\$\{?[A-Za-z_]|\$\{[A-Za-z_]|^\{\{.*\}\}$|^op://|^\$\(|^vault:|^encrypted:"
)


@dataclass(frozen=True)
class Match:
    service: str
    kind: str
    certain: bool  # the value itself proves the service


def entropy(text: str) -> float:
    """Shannon entropy in bits per character."""
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def looks_fake(value: str) -> bool:
    text = value.strip()
    return (
        is_placeholder(text)
        or bool(REFERENCE.search(text))
        or bool(FAKE.search(text))
        or len(set(text)) <= 2
    )


def words(name: str) -> tuple[str, ...]:
    """Upper-case words of a variable name, without framework prefixes. ``apiKey`` splits too."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).upper()
    for prefix in FRAMEWORK_PREFIXES:
        if text.startswith(prefix) and text != "PUBLIC_KEY":
            text = text[len(prefix) :]
            break
    return tuple(part for part in text.split("_") if part)


def in_browser(name: str) -> bool:
    """True when a framework ships this variable to every visitor's browser."""
    return name.upper().startswith(FRAMEWORK_PREFIXES)


def _contains(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    size = len(needle)
    return any(haystack[i : i + size] == needle for i in range(len(haystack) - size + 1))


def service_for_name(name: str) -> Service | None:
    """The service whose longest listed name appears in the variable name."""
    parts = words(name)
    best, length = None, 0
    for candidate in services().values():
        for sequence in candidate.names:
            if len("".join(sequence)) > length and _contains(parts, sequence):
                best, length = candidate, len("".join(sequence))
    return best


def service_for_url(url: str) -> Service | None:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    if not host:
        return None
    return next((s for s in services().values() if host in s.hosts), None)


ADDRESS_WORDS = frozenset(["BASE", "API", "URL", "URI", "ENDPOINT", "HOST", "SERVER"])


def _stem(name: str, stop: frozenset[str]) -> tuple[str, ...]:
    parts = []
    for part in words(name):
        if part in stop:
            break
        parts.append(part)
    return tuple(parts)


def addresses(variables: Iterable[tuple[str, str]]) -> dict[tuple[str, ...], str]:
    """API addresses in one file by name stem: ``LLM_BASE_URL`` is found under ``("LLM",)``."""
    found = {}
    for name, value in variables:
        parts = words(name)
        if parts and parts[-1] in ADDRESS_WORDS and value.startswith(("http://", "https://")):
            found[_stem(name, ADDRESS_WORDS)] = value
    return found


def _connection_string(value: str) -> Match | None:
    """``scheme://user:password@host`` holds a password even when the name does not say so."""
    if not re.match(r"[a-z][a-z0-9+.-]*://[^/\s]*:[^@\s]+@", value, re.IGNORECASE):
        return None
    try:
        url = urlsplit(value)
        password, host = url.password or "", url.hostname or ""
    except ValueError:
        return None
    if password.lower() in TRIVIAL or looks_fake(password):
        return None  # postgres:postgres@localhost is a default, not a secret
    scheme = url.scheme.lower().split("+")[0]
    if scheme in DATABASES:
        return Match("database", "database", True)
    return Match("unknown", "other", False) if host else None


def _by_value(name: str, value: str) -> Match | None:
    parts = words(name)
    for candidate in services().values():
        if any(pattern.fullmatch(value) for pattern in candidate.values):
            if candidate.needs_name and not any(_contains(parts, n) for n in candidate.names):
                continue
            return Match(candidate.id, candidate.category, True)
    return None


def recognize(
    name: str, value: str, nearby: Mapping[tuple[str, ...], str] | None = None
) -> Match | None:
    """Classify one variable. ``nearby`` is the result of :func:`addresses` for the same file."""
    value = value.strip()
    if (
        not value
        or value.startswith(TOKEN_PREFIX)
        or SUBSCRIPTION.fullmatch(value)
        or AWS_ID.fullmatch(value)  # an identifier; it is saved with its secret
        or looks_fake(value)
    ):
        return None
    if found := _by_value(name, value) or _connection_string(value):
        return found

    parts = words(name)
    wordset = set(parts)
    if value.lower() in TRIVIAL or value.isdigit() and not wordset & PASSWORD_WORDS:
        return None
    if value.startswith(("http://", "https://", "/", "./", "~/")) or re.match(
        r"[A-Za-z]:\\", value
    ):
        return None
    if wordset & PLAIN_WORDS:
        return None
    if wordset & PASSWORD_WORDS:
        return Match("password", "password", False) if len(value) >= 4 else None
    if not wordset & SECRET_WORDS or any(char.isspace() for char in value):
        return None
    if len(value) < 12 or entropy(value) < 2.5:
        return None

    stem = _stem(name, SECRET_WORDS | {"API", "ACCESS"})
    if nearby and stem in nearby and (known := service_for_url(nearby[stem])):
        return Match(known.id, known.category, False)
    if named := service_for_name(name):
        if named.id == "aws" and not AWS_SECRET.fullmatch(value):
            return None
        return Match(named.id, named.category, False)
    if "API" not in wordset and ("SECRET" in wordset or wordset & APP_WORDS):
        return Match("app_secret", "app", False)
    return Match("unknown", "other", False)


def username_for(name: str, match: Match, variables: Mapping[str, str]) -> str | None:
    """The public half of a pair, such as the AWS access key ID beside the secret key.

    The sibling keeps any prefix or suffix of the secret's own name, so ``PROD_AWS_SECRET_ACCESS_KEY``
    pairs with ``PROD_AWS_ACCESS_KEY_ID``.
    """
    sibling = services()[match.service].username if match.service in services() else ""
    if not sibling:
        return None
    if match.service == "aws":
        paired = name.replace("SECRET_ACCESS_KEY", "ACCESS_KEY_ID").replace(
            "SECRET_KEY", "ACCESS_KEY"
        )
        value = variables.get(paired) or variables.get(sibling)
        return value if value and AWS_ID.fullmatch(value) else None
    value = variables.get(sibling)
    return value if value and not looks_fake(value) else None


GENERIC = SECRET_WORDS | PASSWORD_WORDS | {"API", "ACCESS", "SECRET", "DEFAULT"}


def label_for(name: str, match: Match) -> str:
    """A readable first name: the service plus whatever else the variable says.

    ``COMPANY_ANTHROPIC_KEY`` becomes "Claude · Company"; secrets without a service keep the
    variable name, because nothing describes them better.
    """
    if match.service in {"unknown", "app_secret", "password", "database", "private_key"}:
        return name[:100]
    known = services()[match.service]
    own = {word for sequence in known.names for word in sequence}
    extra = [w for w in words(name) if w not in GENERIC and w not in own and not w.isdigit()]
    return " · ".join(filter(None, (known.name, " ".join(w.capitalize() for w in extra))))[:100]
