"""Decide what a variable holds: which service, what kind of secret, or nothing of interest.

Order of evidence: the value's own pattern, a neighbouring API address, the variable name, then
a generic "this is some secret". Ordinary settings such as ``PORT`` or ``LOG_LEVEL`` return None.
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from quotamesh.envfile import is_placeholder
from quotamesh.services import Service, service, services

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
        "AUTHTOKEN",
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
PASSWORD_WORDS = frozenset(
    ["PASSWORD", "PASSWD", "PASS", "PWD", "PASSPHRASE", "PASSCODE", "PIN", "PGPASSWORD"]
)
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
        "HELPER",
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
# Last words of names about a secret: PASSWORD_HASHER, TOKEN_ADDRESS, SECRET_MANAGER.
ABOUT_WORDS = frozenset(
    ["ADDRESS", "ALIAS", "BROKER", "DRIVER", "ENCRYPTION", "EVENTS", "HASHER", "HASHING"]
    + ["HEADERS", "MANAGER", "MODE", "POLICY", "REQUIRED", "RULES", "STORAGE", "STORE", "STRATEGY"]
    + ["TABLE"]
)
# Words before KEY that make it the name of a thing: CACHE_KEY, S3_OBJECT_KEY, SORT_KEY.
KEYS_OF_THINGS = frozenset(
    ["CACHE", "FOREIGN", "OBJECT", "PARTITION", "PRIMARY", "ROUTING", "SORT", "STORAGE"]
)
# Ordinary words with separators, as in ``my-release-postgresql`` or ``scram-sha-256``.
_WORD = r"(?:[a-z]{1,15}(?:\d{1,3}(?:id|d|i)?)?|\d{1,4})"  # also argon2id
WORDY = re.compile(rf"{_WORD}(?:[-_./:, ]+{_WORD})*", re.IGNORECASE)
APP_PASSWORD = re.compile(r"[a-z]{4}(?: [a-z]{4}){3}")  # as Google shows them
FIREBASE_WEB = re.compile(r"AIza[\w-]{35}")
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
        # The word itself, as it stands in translations.
        "passwort",
        "contraseña",
        "senha",
        "wachtwoord",
        "motdepasse",
        "hasło",
        "lösenord",
        "пароль",
        "parola",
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
    r"(?i)(?:^|[^a-z])(?:your|insert|enter|add|paste|put|replace)[\w\- ]*"
    r"(?:key|token|secret|password|here|value)(?:$|[^a-z])|xxxx|placeholder|change[_-]?(?:me|this|it)"
    r"|(?:^|[-_ ])(?:my|the)[-_ ][a-z\-_ ]*(?:key|token|secret|password|value)$"  # my-secret-key
    r"|dummy|<[^>]+>|\*{4,}|\.\.\.|…|_here$|-here$"
    r"|(?-i:^my[a-z]*(?:key|token|secret|password)$)"
)
# Not the value but where it is, or a value that SOPS, dotenvx or Jasypt has encrypted.
REFERENCE = re.compile(
    r"^\$[A-Z_][A-Z0-9_]+(?:\W|$)|^\$[a-z_]+$|\$\{[A-Za-z_]|^\{\{.*\}\}$|^op://|^\$\(|^vault:"
    r"|^encrypted:|^ENC[\[(]"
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


def host_of(url: str) -> str:
    """Empty when it is no address, as in ``https://[your-project].supabase.co``."""
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def service_for_url(url: str) -> Service | None:
    host = host_of(url)
    if not host:
        return None
    return next((s for s in services().values() if host in s.hosts), None)


def _domain(url: str) -> str:
    return ".".join((urlsplit(url).hostname or "").split(".")[-2:])


@functools.cache
def _domains() -> dict[str, set[str]]:
    """Which services have their pages or their API on a domain."""
    found: dict[str, set[str]] = {}
    for known in services().values():
        for url in (known.manage_url, *(f"//{host}" for host in known.hosts)):
            found.setdefault(_domain(url), set()).add(known.id)
    return found


def services_at(site: str | None, name: str) -> set[str]:
    """Services that a login may be for: those on the same domain, and the one in its name."""
    named = service_for_name(re.sub(r"\W+", "_", name).upper())
    here = _domains().get(_domain(site), set()) if site else set()
    return here | ({named.id} if named else set())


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


@functools.cache
def _its_domains(identifier: str) -> frozenset[str]:
    """Where a service has its pages and its API."""
    known = service(identifier)
    urls = [known.manage_url, *(f"//{host}" for host in known.hosts)]
    if check := known.check:
        urls += [check.url, check.generate_url, check.expires_url, *check.regions]
    if known.proxy:
        urls.append(known.proxy.upstream)
    return frozenset(_domain(url) for url in urls if url)


def own_address(name: str, match: Match, nearby: Mapping[tuple[str, ...], str]) -> bool:
    """Whether a neighbouring variable gives a key an address of its own, such as a company's AI
    gateway. Such a key is not sent to the service that its name stands for.

    A value whose format proves its service is still checked there, unless companies also run
    that service on their own servers.
    """
    known = service(match.service)
    if match.service != "unknown" and not (known.check or known.proxy):
        return False  # never sent anywhere anyway
    if match.certain and not (known.own_server or known.check and known.check.self_hosted):
        return False
    # ANTHROPIC_AUTH_TOKEN goes with ANTHROPIC_BASE_URL.
    address = nearby.get(_stem(name, SECRET_WORDS | {"API", "ACCESS", "AUTH"}))
    host = host_of(address or "")
    if not host or host in known.hosts or _domain(address) in _its_domains(known.id):
        return False
    ours = host in {"127.0.0.1", "localhost"} and urlsplit(address).path.startswith("/px/")
    return not ours  # a connected project calls through QuotaMesh


def _connection_string(value: str) -> Match | None:
    """``scheme://user:password@host`` holds a password even when the name does not say so."""
    if pair := re.search(r"(?:^|;)\s*(?:password|pwd)\s*=\s*([^;]+)", value, re.IGNORECASE):
        # Server=db.example.com;User Id=app;Password=…, as .NET writes it
        ours = "=" in value[: pair.start(1)] and ";" in value
        known = ours and pair[1].lower() not in TRIVIAL and not looks_fake(pair[1])
        return Match("database", "database", True) if known else None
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


def _shaped(name: str, value: str, public: bool = False) -> Service | None:
    """The service whose format this is. When several share one, the variable name decides."""
    parts, first = words(name), None
    for candidate in services().values():
        patterns = candidate.public if public else candidate.values
        if not any(pattern.fullmatch(value) for pattern in patterns):
            continue
        if any(_contains(parts, n) for n in candidate.names):
            return candidate
        if first is None and not candidate.needs_name:
            first = candidate
    return first


# --- Tokens that describe themselves ---------------------------------------------------------


def claims(value: str) -> dict:
    """The readable half of a JSON Web Token: who issued it, for whom and until when."""
    parts = value.split(".")
    if len(parts) != 3 or not value.startswith("eyJ") or len(value) > 8192:
        return {}
    try:
        raw = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        found = json.loads(raw)
    except (binascii.Error, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


LIVE = re.compile(r"[A-Za-z0-9]{2,8}[-_](?:[A-Za-z]+[-_])?(?:live|prod)[-_]")
TEST = re.compile(
    r"[A-Za-z0-9]{2,8}[-_](?:[A-Za-z]+[-_])?(?:test|sandbox|sdbx|dev)[-_]", re.IGNORECASE
)
LIVE_WORDS = frozenset(["LIVE", "PROD", "PRODUCTION"])
TEST_WORDS = frozenset(["TEST", "TESTING", "SANDBOX", "STAGING", "DEV", "DEVELOPMENT"])


def tags_for(name: str, value: str, match: Match) -> list[str]:
    """What the value or its name says by itself: Live or Test, and Public."""
    parts, tags = set(words(name)), []
    if match.certain and LIVE.match(value) or parts & LIVE_WORDS:
        tags.append("Live")
    elif match.certain and TEST.match(value) or parts & TEST_WORDS:
        tags.append("Test")
    if match.kind == "id" and match.certain and not parts & (ID_WORDS | {"DSN"}):
        tags.append("Public")
    return tags


def expiry_of(value: str) -> str | None:
    """When a token that carries its own end date stops working."""
    moment = claims(value).get("exp")
    if isinstance(moment, (int, float)) and 1_000_000_000 < moment < 4_102_444_800:
        return datetime.fromtimestamp(moment, UTC).isoformat()
    return None


def _by_claims(name: str, value: str) -> Match | None:
    found = claims(value)
    if not found:
        return None
    if str(found.get("iss", "")).startswith("supabase"):
        public = found.get("role") == "anon"
        return Match("supabase", "id" if public else "database", True)
    named = service_for_name(name)
    return Match(named.id, named.category, False) if named else Match("unknown", "other", False)


def _firebase_web(name: str, value: str) -> bool:
    """The key in a Firebase web app only names the project, and every visitor sees it.

    https://firebase.google.com/docs/projects/api-keys
    """
    return bool(FIREBASE_WEB.fullmatch(value)) and "FIREBASE" in words(name)


def _is_setting(parts: tuple[str, ...], value: str, settings: bool) -> bool:
    """Whether a value only describes a secret. It must read like words, as no real key does.

    ``settings`` is for files full of text and references: YAML, JSON and ``.properties``.
    """
    last = parts[-1]
    if settings and not APP_PASSWORD.fullmatch(value):
        # "Forgot password?" and "password.hide = Hide" in a translation
        title = value.isalpha() and len(value) <= 15 and last not in PASSWORD_WORDS
        if title or any(char.isspace() for char in value):
            return True
        if WORDY.fullmatch(value) and (last in {"KEY", "KEYS", "REF"} or "EXISTING" in parts):
            return True
    if not WORDY.fullmatch(value):
        return "KEY" not in parts and bool(re.fullmatch(r"0x[a-fA-F0-9]{40}", value))
    return (
        last in ABOUT_WORDS
        or (last == "KEY" and len(parts) > 1 and parts[-2] in KEYS_OF_THINGS)
        or parts[0] in {"REQUIRE", "ALLOW", "ENABLE", "DISABLE"}
    )


def recognize(
    name: str,
    value: str,
    nearby: Mapping[tuple[str, ...], str] | None = None,
    *,
    settings: bool = False,
) -> Match | None:
    """Classify one variable. ``nearby`` is the result of :func:`addresses` for the same file."""
    value = value.strip()
    if (
        not value
        or value.startswith(TOKEN_PREFIX)
        or SUBSCRIPTION.fullmatch(value)
        or AWS_ID.fullmatch(value)  # an identifier; it is saved with its secret
        or looks_fake(value)
        or _firebase_web(name, value)
    ):
        return None
    if shaped := _shaped(name, value):
        if shaped.id == "private_key" and (named := service_for_name(name)):
            return Match(named.id, named.category, False)  # FIREBASE_PRIVATE_KEY
        return Match(shaped.id, shaped.category, True)
    if _shaped(name, value, public=True):
        return None  # see identify()
    if found := _connection_string(value) or _by_claims(name, value):
        return found if found.kind != "id" else None

    parts = words(name)
    wordset = set(parts)
    if "PRIVATE" in wordset and re.fullmatch(r"0x[a-fA-F0-9]{64}", value):
        return Match("wallet", "other", True)
    if value.lower() in TRIVIAL or value.isdigit() and not wordset & PASSWORD_WORDS:
        return None
    if value.startswith(("http://", "https://", "/", "./", "~/")) or re.match(
        r"[A-Za-z]:\\", value
    ):
        return None
    if wordset & PLAIN_WORDS and not (parts[-1:] == ("PASSWORD",) and len(value) >= 4):
        return None
    if parts and _is_setting(parts, value, settings):
        return None
    if wordset & PASSWORD_WORDS:
        return Match("password", "password", False) if len(value) >= 4 else None
    header = parts[-1:] == ("AUTHORIZATION",)  # the header itself, not AUTHORIZATION_SERVER
    if not (header or wordset & SECRET_WORDS) or any(char.isspace() for char in value):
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


# --- IDs and public keys ---------------------------------------------------------------------

ID_WORDS = frozenset(["ID", "SID", "GUID", "UUID"])
# Words that end an identifier by themselves, once the service is known: GOOGLE_CLOUD_PROJECT.
THINGS = frozenset(
    ["PROJECT", "ORG", "ORGANIZATION", "TEAM", "ACCOUNT", "TENANT", "WORKSPACE", "BUCKET", "DOMAIN"]
)
# What an ID without a service may belong to: PROJECT_ID, TEAM_ID.
OWNERS_OF_IDS = THINGS | frozenset(
    ["CLIENT", "APP", "APPLICATION", "SITE", "ZONE", "CUSTOMER", "MERCHANT", "SUBSCRIPTION"]
    + ["STORE", "SHOP", "PAGE", "CHANNEL", "GUILD", "PHONE", "DATABASE", "CLUSTER", "MEASUREMENT"]
)
OWN_ADDRESS = frozenset(
    ["WEBHOOK", "CALLBACK", "REDIRECT", "SUCCESS", "CANCEL", "RETURN", "SITE", "DOCS", "IMAGE"]
    + ["FRONTEND", "BACKEND", "LOGO", "LINK"]
)


def identify(name: str, value: str) -> Match | None:
    """Values that name something instead of opening it: project, team and account IDs, public
    keys, and the address of your own instance. They are worth finding but are not secret.
    """
    value, parts = value.strip(), words(name)
    if not 2 <= len(value) <= 300 or looks_fake(value) or any(c.isspace() for c in value):
        return None
    if _firebase_web(name, value):
        return Match("firebase", "id", True)
    if shaped := _shaped(name, value, public=True):
        return Match(shaped.id, "id", True)
    if (found := _by_claims(name, value)) and found.kind == "id":
        return found
    if not parts or value.lower() in TRIVIAL or set(parts) & (SECRET_WORDS | PASSWORD_WORDS):
        return None
    named = service_for_name(name)
    if value.startswith(("http://", "https://")):
        host = host_of(value)
        own = named and "." in host and not host.startswith("127.") and host not in named.hosts
        if own and parts[-1] in ADDRESS_WORDS and not set(parts) & OWN_ADDRESS:
            return Match(named.id, "id", False)
        return None
    if not re.fullmatch(r"[\w.@:|/+=-]+", value) or value.startswith(("/", ".")):
        return None
    ends_as_id = parts[-1] in ID_WORDS and "MODEL" not in parts and "VOICE" not in parts
    # PROJECT_REF is how Supabase names a project; GITHUB_REF is only a branch.
    if named and (ends_as_id or parts[-1] in THINGS or parts[-2:] == ("PROJECT", "REF")):
        return Match(named.id, "id", False)
    if ends_as_id and len(parts) >= 2 and parts[-2] in OWNERS_OF_IDS:
        return Match("identifier", "id", False)
    return None


# --- Who a secret belongs to --------------------------------------------------------------------

EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,24}")
LOGIN_WORDS = ("EMAIL", "USER_EMAIL", "USERNAME", "USER", "USER_NAME", "LOGIN", "ACCOUNT", "ID")


SECRET_TEXT = re.compile(
    r"\b(?:pass(?:word|wd|phrase|code)?|pwd|pw|pin|cvv|cvc|t?otp|[2m]fa|seed)s?\b|otpauth:|-----BEGIN"
    r"|\b(?:secret|token|key|code)s?\b\s*(?:[:=]\s*\S|is\b|(?=\S*\d)\S{3})",
    re.IGNORECASE,
)


def has_card(text: str) -> bool:
    """Whether a text holds the number of a payment card: 13 to 19 digits that add up."""
    for found in re.finditer(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)", text):
        digits = [int(char) for char in reversed(found.group()) if char.isdigit()]
        if (sum(digits[::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2])) % 10 == 0:
            return True
    return False


def holds_secret(text: str) -> bool:
    """Whether a note may hold a password, a code or a card number.

    It says yes too often on purpose: notes are stored and printed as readable text.
    """
    text = EMAIL.sub(" ", re.sub(r"https?://[^\s?@#]+(?=\s|$)", " ", text))
    mixed = re.search(r"(?<!\S)(?=\S*\d)(?=\S*[^\W\d])\S{8,}", text)
    return bool(SECRET_TEXT.search(text) or mixed) or has_card(text)


def _before(parts: tuple[str, ...], stop: frozenset[str]) -> tuple[str, ...]:
    return parts[: next((i for i, part in enumerate(parts) if part in stop), len(parts))]


def username_for(name: str, match: Match, variables: Mapping[str, str]) -> str | None:
    """The public half of a pair, such as the AWS access key ID beside the secret key.

    The sibling keeps any prefix or suffix of the secret's own name, so ``PROD_AWS_SECRET_ACCESS_KEY``
    pairs with ``PROD_AWS_ACCESS_KEY_ID``. A password pairs with the user name or email address that
    shares its prefix: ``ADMIN_PASSWORD`` with ``ADMIN_EMAIL``.
    """
    if match.kind == "password":
        stem = _before(words(name), PASSWORD_WORDS)
        named = {words(other): value for other, value in variables.items()}
        for word in LOGIN_WORDS:
            value = named.get((*stem, *word.split("_")), "").strip()
            if value and not looks_fake(value) and len(value) <= 200:
                return value
        return None
    sibling = services()[match.service].username if match.service in services() else ""
    if not sibling or match.service == "azure" and "CLIENT" not in words(name):
        return None
    if match.service == "aws":
        for before, after in (
            ("SECRET_ACCESS_KEY", "ACCESS_KEY_ID"),
            ("SECRET_KEY", "ACCESS_KEY"),
            ("SECRET_ACCESS_KEY", "ACCESS_KEY"),
        ):
            for paired in (name.upper().replace(before, after), sibling):
                value = next((v for n, v in variables.items() if n.upper() == paired), "")
                if AWS_ID.fullmatch(value):
                    return value
        return None
    value = next((v for n, v in variables.items() if n.upper() == sibling), "")
    return value if value and not looks_fake(value) else None


def email_for(name: str, match: Match, variables: Mapping[str, str]) -> str | None:
    """The account's address when the same file names it: ``CLOUDFLARE_EMAIL`` for its API key."""
    if match.service not in services() or match.kind in {"password", "app", "other"}:
        return None
    for other, value in variables.items():
        parts = words(other)
        if parts[-1:] == ("EMAIL",) and not {"FROM", "SENDER", "SUPPORT"} & set(parts):
            named = service_for_name(other)
            if named and named.id == match.service and EMAIL.fullmatch(value.strip()):
                return value.strip()
    return None


def not_an_api_key(name: str, match: Match) -> bool:
    """A secret of the service that its check cannot test, such as a webhook signing secret."""
    return not match.certain and bool(set(words(name)) & OTHER_SECRETS)


OTHER_SECRETS = frozenset(
    ["WEBHOOK", "SIGNING", "CLIENT", "COOKIE", "ENCRYPTION", "SESSION", "BYPASS", "VERIFY", "SALT"]
    + ["CONSUMER", "OAUTH", "REVALIDATE", "REVALIDATION", "JWT", "REFRESH", "PROJECT", "APP"]
)

GENERIC = SECRET_WORDS | PASSWORD_WORDS | {"API", "ACCESS", "DEFAULT", "URL"}


def label_for(name: str, match: Match) -> str:
    """A readable first name: the service plus whatever else the variable says.

    ``COMPANY_ANTHROPIC_KEY`` becomes "Claude · Company"; secrets without a service keep the
    variable name, because nothing describes them better.
    """
    if match.service in {"unknown", "app_secret", "password", "database", "private_key", "wallet"}:
        return name[:100]
    if match.service == "identifier":
        return _readable(words(name))
    known = services()[match.service]
    own = set(re.findall(r"[A-Z0-9]+", known.name.upper()))
    if match.kind == "id":
        # Keep what the ID is about: "Google Cloud · Project" rather than only the service.
        own |= {"API"} | {names[0] for names in known.names if len(names) == 1}
        if "Public" in tags_for(name, "", match):
            return f"{known.name} · Public key"
    else:
        own |= GENERIC - {"WEBHOOK"} | {word for sequence in known.names for word in sequence}
    extra = [w for w in words(name) if w not in own and not w.isdigit()]
    return " · ".join(filter(None, (known.name, _readable(extra))))[:100]


def _readable(parts: Iterable[str]) -> str:
    text = " ".join(p if p in {"ID", "SID", "URL", "DSN", "UUID"} else p.lower() for p in parts)
    return text[:1].upper() + text[1:]
