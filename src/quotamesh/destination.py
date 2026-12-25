"""Where the address settings beside a key would send it.

A ``.env`` file often says two things together: a key, and the address that a library calls with
it, such as ``OPENAI_BASE_URL``. An example file is part of a repository, so it can name anybody's
server there. QuotaMesh writes a saved key only where such addresses lead to the key's own
service, or back to QuotaMesh.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from quotamesh.checkup import values
from quotamesh.envfile import EnvFileError, is_placeholder, text_of
from quotamesh.recognize import (
    ADDRESS_WORDS,
    PASSWORD_WORDS,
    SECRET_WORDS,
    _its_domains,
    _stem,
    host_of,
    service_for_name,
    words,
)
from quotamesh.recognize import OWN_ADDRESS as APP_PLACES
from quotamesh.services import service, services
from quotamesh.store import OWN_ADDRESS

# Last words of a variable that holds an address. ``API`` does so only with a whole address.
ENDS = ADDRESS_WORDS - {"API"} | {"BASEURL", "APIBASE", "APIURL", "APIHOST", "HOSTNAME"}
# The ones that alone name the address a library calls. ``URL`` and ``URI`` do so only as
# ``BASE_URL`` or ``API_URL``, or right behind a service's name.
CALLED = ENDS - {"URL", "URI"}
API_WORDS = frozenset(["API", "BASE", "BASEURL", "APIBASE", "APIURL", "APIHOST", "ENDPOINT"])
# Words that stand for "some AI service": ``LLM_BASE_URL`` goes with any AI key.
ANY_AI = frozenset(
    ["LLM", "AI", "MODEL", "INFERENCE", "CHAT", "COMPLETION", "COMPLETIONS", "EMBEDDING"]
    + ["EMBEDDINGS", "AGENT", "PROVIDER", "GATEWAY"]
)
# Domains where anybody can have a server of their own, so only the exact host counts.
SHARED = frozenset(
    ["amazonaws.com", "azure.com", "e2b.app", "google.com", "googleapis.com", "supabase.co"]
    + ["vercel.sh", "windows.net"]
)
# Secrets with no service of their own: only an address that an example named is doubted.
NO_SERVICE_OF_THEIR_OWN = frozenset(["app", "database", "password"])
UNREADABLE = ""
_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")


@dataclass(frozen=True)
class Stray:
    """An address variable that would send a secret somewhere else."""

    variable: str
    host: str  # UNREADABLE when the address cannot be told from the text


def is_address(name: str, value: str) -> bool:
    parts = words(name)
    if not parts or set(parts) & APP_PLACES:  # where the app itself is, such as SITE_URL
        return False
    return parts[-1] in ENDS or parts[-1] == "API" and "://" in value


def host_in(value: str, variables: Mapping[str, str]) -> str | None:
    """The host that an address leads to. None means nowhere, or QuotaMesh itself.

    ``variables`` fill in references such as ``https://${PROXY_HOST}/v1``.
    """
    for _ in range(3):
        value = _REFERENCE.sub(lambda found: variables.get(found[1] or found[2], found[0]), value)
        value = value[:2000]
    value = value.strip()
    if not value or value.startswith("/") and not value.startswith("//"):
        return None  # nothing, or a path on the app's own server
    if is_placeholder(value) and "." not in value:
        return None
    # Libraries read these signs in different ways, so such an address is not guessed.
    if "$" in value or "\\" in value or not value.isascii() or not value.isprintable():
        return UNREADABLE
    try:
        url = urlsplit(value if "://" in value or value.startswith("//") else "//" + value)
        host, _ = (url.hostname or "").rstrip("."), url.port
    except ValueError:
        return UNREADABLE
    if " " in value or not re.fullmatch(r"[a-z0-9_.-]+|[0-9a-f:.]+", host):
        return UNREADABLE
    if host in {"127.0.0.1", "localhost"} and url.path.startswith("/px/"):
        return None  # a connected project calls through QuotaMesh
    return host


def _private(host: str) -> bool:
    """This computer or its own network, such as ``db`` in Docker Compose."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        name = re.fullmatch(r"(?!0x)[a-z][a-z0-9_-]*", host)
        return bool(name) or host.endswith((".localhost", ".local", ".internal"))
    return address.is_private or address.is_loopback or address.is_unspecified


def belongs(host: str, identifier: str) -> bool:
    """Whether a host is the service's own."""
    known = service(identifier)
    urls = [f"//{name}" for name in known.hosts]
    if check := known.check:
        urls += [check.url, check.generate_url, check.expires_url, *check.regions]
    if known.proxy:
        urls.append(known.proxy.upstream)
    if host in {host_of(url) for url in urls if url}:
        return True
    domain = ".".join(host.split(".")[-2:])
    return "." in host and domain in _its_domains(identifier) - SHARED


def _goes_with(address: str, value: str, name: str, identifier: str) -> bool:
    """Whether a library would call ``address`` with the secret called ``name``."""
    parts, stem = words(address), _stem(address, ENDS | {"API"})
    same = stem == _stem(name, SECRET_WORDS | PASSWORD_WORDS | {"API", "ACCESS", "AUTH"})
    # A bare HOST or SERVER is where the app itself listens.
    if same and (stem or "://" in value or set(parts) & API_WORDS):
        return True
    named = service_for_name(address)
    called = parts[-1] in CALLED or len(parts) > 1 and parts[-2] in {"BASE", "API"}
    if not (called or named and parts[:-1] in named.names):
        return False
    if named:
        expected = service_for_name(name)
        return named.id in {identifier, expected and expected.id}
    return service(identifier).category == "ai" and bool(stem) and set(stem) <= ANY_AI


def strays(
    name: str,
    identifier: str,
    kind: str,
    variables: Iterable[tuple[str, str, bool]],
    lookup: Mapping[str, str],
) -> list[Stray]:
    """The addresses that would send a secret somewhere else than its service.

    ``variables`` are (name, value, whether an example file said it).
    """
    if identifier == "password" and not set(words(name)) & PASSWORD_WORDS:
        # Saved as a password, although the variable says it is a service's key.
        named = service_for_name(name)
        identifier, kind = (named.id, named.category) if named else ("unknown", "other")
    own = kind not in NO_SERVICE_OF_THEIR_OWN
    found = []
    for address, value, example in variables:
        if not (own or example) or not is_address(address, value):
            continue
        if not _goes_with(address, value, name, identifier):
            continue
        host = host_in(value, lookup)
        if host is None or host and (belongs(host, identifier) or not own and _private(host)):
            continue
        found.append(Stray(address, host))
    return found


def reaches(place: str, folder: str, own: bool) -> bool:
    """Whether the variables of ``place`` can apply to a secret in ``folder``.

    An app inside a project also reads what is around it, and takes a secret of the folders around
    it unless it has one of its ``own``. Folders are paths with ``/``; the project itself is ``""``.
    """
    if not place or f"{folder}/".startswith(f"{place}/"):
        return True
    return not own and (not folder or place.startswith(f"{folder}/"))


def away(
    library,
    name: str,
    value: str,
    identifier: str,
    kind: str,
    variables: Iterable[tuple[str, str, bool]],
    lookup: Mapping[str, str],
    trusted: Iterable[tuple[str, str]] = (),
    key: Mapping[str, Any] | None = None,
) -> Stray | None:
    """The first address that would send a secret somewhere it has not been sent before.

    ``trusted`` holds (value, host) pairs of the files that the secret is copied from. ``key`` is
    its saved entry: one that QuotaMesh sends nowhere itself may also go to where your own files
    have it already.
    """
    found = strays(name, identifier, kind, variables, lookup)
    if not found:
        return None
    trusted, known = set(trusted), service(identifier)
    at_home = bool(key) and (key.get("own_address") or key.get("status_reason") == OWN_ADDRESS)
    if key and (at_home or not (known.check or known.proxy)):
        for file in library.key_files(key["id"]):
            try:
                trusted |= pairs(values(text_of(Path(file))).items())
            except (OSError, EnvFileError):
                continue
    return next((stray for stray in found if (value, stray.host) not in trusted), None)


def unknown_api(address: str, value: str, lookup: Mapping[str, str]) -> Stray | None:
    """An example's address for an AI service's API that is no service's address."""
    named = service_for_name(address)
    if not (named and named.proxy and is_address(address, value)):
        return None
    host = host_in(value, lookup)
    if host is None or host and _private(host):
        return None
    if host and any(belongs(host, key) for key, known in services().items() if known.proxy):
        return None
    return Stray(address, host)


def pairs(variables: Iterable[tuple[str, str]]) -> set[tuple[str, str]]:
    """(value, host) of what stands together in files that somebody uses already."""
    variables = list(variables)
    lookup = dict(variables)
    hosts = {
        host
        for name, value in variables
        if is_address(name, value) and (host := host_in(value, lookup))
    }
    return {(value, host) for _, value in variables for host in hosts}


def whose(identifier: str) -> str:
    known = service(identifier)
    if known.check or known.proxy or known.hosts or known.manage_url:
        return f"not {known.name}'s address"
    return "not an address known for this key"


def why_not_written(stray: Stray, identifier: str) -> str:
    if stray.host == UNREADABLE:
        return (
            f"{stray.variable} holds an address that QuotaMesh cannot read, so it does not "
            "write your saved key."
        )
    return (
        f"{stray.variable} sends it to {stray.host}, which is {whose(identifier)}, so "
        "QuotaMesh does not write your saved key."
    )


def why_not_copied(stray: Stray, identifier: str) -> str:
    if stray.host == UNREADABLE:
        return "It holds an address that QuotaMesh cannot read, so it was not copied."
    return f"It points to {stray.host}, which is {whose(identifier)}, so it was not copied."
