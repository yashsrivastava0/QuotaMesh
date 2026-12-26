"""Keep the keys on a person's own computers the same, over their own network.

The dashboard and the proxy stay on this computer only. Sharing opens a second, small listener
("the door") that is off until the person turns it on and that serves only pairing, sync and the
phone page, always over TLS.

Trust comes from pairing once with a code shown on the other computer. Each side then keeps the
other's certificate and one shared token: a connection is used only when that exact certificate
answers, and a sync is accepted only with that token. Broadcasts on the network only say where a
computer is now, and are never trusted for more than that.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import http
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from quotamesh import share
from quotamesh.library import LibraryError, NotFound, clean
from quotamesh.security import api_error, secret_matches
from quotamesh.store import utc_now
from quotamesh.vault import VaultError

LOG = logging.getLogger("quotamesh")

DEFAULT_PORT = 8790
PAIRING_SECONDS = 600
PAIRING_TRIES = 5
SYNC_EVERY = 60
BEACON_EVERY = 15
TICK = 3  # how often to look for something to sync or to show
RETRY_EVERY = 20  # after a computer did not answer
HEARD_SECONDS = 40  # how long a broadcast counts as "nearby"
MAX_HEARD = 64
MAX_BEACON = 512
MAX_SYNC = 16 * 1024 * 1024
MAX_BODY = 1024 * 1024  # everything else the door accepts
MAX_PAIR = 32 * 1024
CONNECT_SECONDS = 3
# Open connections share the app's limit on open files, so strangers must not collect them.
MAX_CONNECTIONS = 48
MAX_PER_ADDRESS = 12
HANDSHAKE_SECONDS = 5
FIRST_REQUEST_SECONDS = 10
CONNECTION_SECONDS = 60  # then it closes after the running request
CERT_FILE, KEY_FILE = "device.crt", "device.key"

# No I, O, 0 or 1. Twelve of these are 60 random bits.
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12

# A person's own networks: private, this computer, link-local, and shared (Tailscale and similar).
OWN_NETWORKS = [
    ipaddress.ip_network(text)
    for text in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fe80::/10",
        "fc00::/7",
    )
]
# Asking which address would reach these shows this computer's own addresses. Nothing is sent.
ROUTE_PROBES = ("192.0.2.1", "192.168.1.1", "10.255.255.255", "172.31.255.255", "100.100.100.100")

UNPAIRED = "Unpaired on the other computer. Pair again."
OTHER_CERT = "Another computer answers at this address. If this goes on, pair again."
UNREADABLE = "The keys could not be read. Update QuotaMesh on both computers."
TOO_LARGE = "There is too much to share at once."
DEMO = "The demo cannot connect to other devices."
NO_ANSWER = (
    "No QuotaMesh answered at {place}. Check that both computers are on the same network and "
    "that the other one shows a pairing code."
)
REFUSALS = {
    "wrong_code": "The code is not right. Check it on the other computer.",
    "pairing_closed": "The other computer shows no pairing code now. Make a new one there.",
    "same_device": "That is this computer, or a copy of its data.",
}
NOTHING = {"added": 0, "updated": 0, "removed": 0}


def own_network(host: str | None) -> bool:
    """True for an address on the person's own networks, never one on the internet."""
    try:
        address = ipaddress.ip_address((host or "").split("%", 1)[0])
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return any(address in network for network in OWN_NETWORKS if network.version == address.version)


def new_code() -> str:
    text = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    return "-".join(text[at : at + 4] for at in range(0, CODE_LENGTH, 4))


def plain_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", code.upper())


def one_certificate(pem: str) -> tuple[str, bytes]:
    """One certificate in its standard text form, and its SHA-256 fingerprint."""
    certificate = x509.load_pem_x509_certificate(pem.encode("ascii"))
    text = certificate.public_bytes(serialization.Encoding.PEM).decode("ascii")
    return text, certificate.fingerprint(hashes.SHA256())


def pairing_key(code: str, server: bytes) -> bytes:
    """The code, stretched and tied to the certificate of the computer that shows it."""
    kdf = Scrypt(salt=server, length=32, n=2**14, r=8, p=1)
    return kdf.derive(plain_code(code).encode("ascii"))


def proof(key: bytes, purpose: bytes, *parts: bytes | str | int) -> str:
    """Shows that the sender knows the code. Lengths keep the parts from running together."""
    mac = hmac.new(key, purpose, hashlib.sha256)
    for part in parts:
        raw = part if isinstance(part, bytes) else str(part).encode("utf-8")
        mac.update(len(raw).to_bytes(4, "big") + raw)
    return mac.hexdigest()


def pinned(pem: str) -> ssl.SSLContext:
    """A client context that accepts exactly this certificate and no public authority."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cadata=pem)
    return context


def write_private(path: Path, content: bytes) -> None:
    """Replace a file at once, readable only by the current user."""
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def parse_address(text: str) -> tuple[str, int]:
    """``ip``, ``ip:port`` or a computer's name, as a person types it."""
    match = re.fullmatch(r"([A-Za-z0-9._-]{1,253})(?::([0-9]{1,5}))?", text.strip())
    port = int(match[2] or DEFAULT_PORT) if match else 0
    if not match or not 1 <= port <= 65535:
        raise LibraryError("Type the address shown on the other computer, such as 192.168.1.20.")
    return match[1], port


@dataclass
class Pairing:
    """One open invitation. The code is spent by the first computer that knows it."""

    code: str = field(repr=False)
    key: bytes = field(repr=False)
    ends: float
    expires_at: str
    wrong: int = 0

    @property
    def open(self) -> bool:
        return time.monotonic() < self.ends


@dataclass
class Heard:
    """Where a broadcast said a computer is. Only a hint."""

    address: str
    port: int
    name: str | None
    at: float

    @property
    def recent(self) -> bool:
        return time.monotonic() - self.at < HEARD_SECONDS


class PairBody(BaseModel):
    device_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str = Field(min_length=1, max_length=100)
    cert: str = Field(min_length=1, max_length=8192, repr=False)
    port: int = Field(ge=1, le=65535)
    proof: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


class Accepted(BaseModel):
    """The other computer's answer to a right code."""

    device_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str = Field(min_length=1, max_length=100)
    cert: str = Field(min_length=1, max_length=8192, repr=False)
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{32,128}$", repr=False)
    proof: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


class DoorServer(uvicorn.Server):
    """Runs beside the dashboard's server, which alone handles Ctrl+C and stop signals.

    It accepts connections itself, because uvicorn has no limit on those that never send a
    request. Only the person's own networks, and only a few at a time, get as far as TLS.
    """

    def __init__(self, config: uvicorn.Config, listener: socket.socket):
        super().__init__(config)
        self.listener = listener
        self.open: dict[asyncio.Task, str] = {}
        self.accepting: asyncio.Task | None = None

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=[])
        self.accepting = asyncio.create_task(self._welcome())

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        if self.accepting:
            self.accepting.cancel()
            await asyncio.wait({self.accepting}, timeout=1)
        self.listener.close()
        await super().shutdown(sockets=[])
        for task in list(self.open):
            task.cancel()

    async def _welcome(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                conn, address = await loop.sock_accept(self.listener)
            except OSError:  # The caller left again, or no file can be opened right now.
                await asyncio.sleep(0.2)
                continue
            host = address[0]
            full = len(self.open) >= MAX_CONNECTIONS
            if full or list(self.open.values()).count(host) >= MAX_PER_ADDRESS:
                conn.close()
                continue
            if not own_network(host):
                conn.close()
                continue
            task = asyncio.create_task(self._attend(conn))
            self.open[task] = host
            task.add_done_callback(lambda done: self.open.pop(done, None))

    async def _attend(self, conn: socket.socket) -> None:
        """One connection, from its TLS handshake until it is closed."""

        gone = asyncio.Event()

        def protocol():
            made = self.config.http_protocol_class(
                config=self.config, server_state=self.server_state, app_state=self.lifespan.state
            )
            lost = made.connection_lost

            def connection_lost(exc: Exception | None) -> None:
                gone.set()  # Its place is free at once, so quick visits do not add up.
                lost(exc)

            made.connection_lost = connection_lost
            return made

        transport = None
        try:
            conn.setblocking(False)
            transport, served = await asyncio.get_running_loop().connect_accepted_socket(
                protocol,
                conn,
                ssl=self.config.ssl,
                ssl_handshake_timeout=HANDSHAKE_SECONDS,
                ssl_shutdown_timeout=HANDSHAKE_SECONDS,
            )
            started = time.monotonic()
            while not transport.is_closing() and not gone.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(gone.wait(), 0.5)
                age = time.monotonic() - started
                if served.cycle is None and age > FIRST_REQUEST_SECONDS:
                    transport.close()
                elif age > CONNECTION_SECONDS * 2:
                    transport.abort()
                elif age > CONNECTION_SECONDS:
                    served.shutdown()
        except (OSError, EOFError):  # Includes a failed or slow handshake.
            pass
        finally:
            if transport is None:
                conn.close()
            elif not transport.is_closing():
                transport.abort()


class Gate:
    """Before anything else: only the person's own networks, and only bodies of a sane size."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        client = scope.get("client")
        if not own_network(client[0] if client else None):
            refusal = api_error(403, "Only devices on your own network can connect.", "forbidden")
            await refusal(scope, receive, send)
            return
        limit = {"/sync": MAX_SYNC, "/pair": MAX_PAIR}.get(scope["path"], MAX_BODY)
        length = dict(scope["headers"]).get(b"content-length", b"0")
        if not length.isdigit() or int(length) > limit:
            await api_error(413, TOO_LARGE, "too_large")(scope, receive, send)
            return
        read = 0

        async def counted():
            nonlocal read
            message = await receive()
            read += len(message.get("body", b""))
            if read > limit:
                raise HTTPException(413)
            return message

        await self.app(scope, counted, send)


class Beacons(asyncio.DatagramProtocol):
    def __init__(self, sharing: Sharing):
        self.sharing = sharing

    def datagram_received(self, data: bytes, address) -> None:
        self.sharing.hear(data, address[0])

    def error_received(self, exc: Exception) -> None:
        """Some networks forbid broadcasts. Typing the address still works there."""


class Sharing:
    """This computer's side of sharing: the door, pairing, and staying in step."""

    def __init__(self, app, host: str = "0.0.0.0", port: int | None = None, discovery: bool = True):
        from quotamesh.phone import Phone

        self.app = app
        self.host = host
        self.discovery = discovery
        self.problem: str | None = None
        self._wanted_port = port
        self._bound_port: int | None = None
        self._own_id = ""
        self._server: DoorServer | None = None
        self._serving: asyncio.Task | None = None
        self._broadcast: asyncio.DatagramTransport | None = None
        self._pairing: Pairing | None = None
        self._identity_lock = threading.Lock()
        self._switching = asyncio.Lock()
        self._syncing = asyncio.Lock()
        self._heard: dict[str, Heard] = {}
        self._addresses: tuple[float, list[str]] = (0.0, [])
        # What is known about each paired computer since QuotaMesh opened, by device id.
        self._sent: dict[str, str] = {}  # the revision it last had
        self._tried: dict[str, float] = {}  # when it was last contacted
        self._reached: dict[str, bool] = {}  # whether that worked
        self._visited: dict[str, float] = {}  # when it last contacted this computer
        self.phone = Phone(self)
        self.door = self._build_door()

    # The local facts: identity, addresses and paired computers.

    @property
    def store(self):
        return self.app.state.store

    @property
    def library(self):
        return self.app.state.library

    @property
    def on(self) -> bool:
        """The door is open right now."""
        return self._server is not None

    @property
    def port(self) -> int:
        if self._bound_port:
            return self._bound_port
        if self._wanted_port is not None:
            return self._wanted_port
        saved = self.store.setting("sharing_port") or ""
        return int(saved) if saved.isdigit() and 1 <= int(saved) <= 65535 else DEFAULT_PORT

    def device_id(self) -> str:
        with self._identity_lock:
            saved = self.store.setting("sharing_device_id")
            if not saved:
                saved = secrets.token_hex(16)
                self.store.set_setting("sharing_device_id", saved)
            self._own_id = saved
            return saved

    def addresses(self, fresh: bool = False) -> list[str]:
        """This computer's own addresses on the person's networks, the main one first.

        ``fresh`` looks again, for an address that is about to be shown to someone.
        """
        if self.host != "0.0.0.0":
            return [self.host]
        at, known = self._addresses
        if at and not fresh and time.monotonic() - at < 20:
            return known
        found: list[str] = []
        for target in ROUTE_PROBES:
            # A UDP "connect" only picks a route. RuntimeError is the test suite's network guard.
            with (
                contextlib.suppress(OSError, RuntimeError),
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe,
            ):
                probe.connect((target, 9))
                found.append(probe.getsockname()[0])
        if os.name == "nt":
            # Quick on Windows, and it lists adapters that no probe goes through.
            with contextlib.suppress(OSError, RuntimeError):
                found += socket.gethostbyname_ex(socket.gethostname())[2]
        known = [
            text
            for text in dict.fromkeys(found)
            if own_network(text) and not ipaddress.ip_address(text).is_loopback
        ]
        self._addresses = (time.monotonic(), known)
        return known

    def certificate(self) -> tuple[str, str]:
        """This computer's certificate and the password of its key file, made on first use."""
        cert_path, key_path = self.store.data_dir / CERT_FILE, self.store.data_dir / KEY_FILE
        with self._identity_lock:
            sealed = self.store.setting("device_key_password")
            if sealed:
                # Files that are gone or damaged are replaced; the other computers pair again.
                with contextlib.suppress(VaultError, OSError, ValueError, TypeError):
                    password = self.store.vault.open(sealed, "device-key")
                    pem = cert_path.read_text(encoding="ascii")
                    key = serialization.load_pem_private_key(
                        key_path.read_bytes(), password.encode("ascii")
                    )
                    saved = x509.load_pem_x509_certificate(pem.encode("ascii"))
                    if saved.public_key() == key.public_key():
                        return pem, password
            password = secrets.token_urlsafe(32)
            pem, private = self._new_certificate(password)
            self.store.set_setting(
                "device_key_password", self.store.vault.seal(password, "device-key")
            )
            write_private(key_path, private)
            write_private(cert_path, pem.encode("ascii"))
            return pem, password

    def _new_certificate(self, password: str) -> tuple[str, bytes]:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "QuotaMesh")])
        now = datetime.now(UTC)
        hosts = dict.fromkeys(["127.0.0.1", *self.addresses()])
        names = [x509.IPAddress(ipaddress.ip_address(text)) for text in hosts]
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            # The other computer's clock may be behind.
            .not_valid_before(now - timedelta(days=30))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName("localhost"), *names]), critical=False
            )
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256())
        )
        private = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(password.encode("ascii")),
        )
        return certificate.public_bytes(serialization.Encoding.PEM).decode("ascii"), private

    def _me(self) -> tuple[str, str, str, bytes]:
        """This computer as the other one will know it: id, name, certificate, fingerprint."""
        pem, _ = self.certificate()
        return self.device_id(), share.device_name(self.store), *one_certificate(pem)

    def _devices(self) -> list[dict[str, Any]]:
        with self.store.connection() as conn:
            return [
                dict(row)
                for row in conn.execute("SELECT * FROM paired_computers ORDER BY name, id")
            ]

    def _device(self, identifier: int) -> dict[str, Any]:
        for row in self._devices():
            if row["id"] == identifier:
                return row
        raise NotFound("That computer is no longer paired.")

    def _token(self, row: dict[str, Any]) -> str:
        return self.store.vault.open(row["token"], f"device:{row['device_id']}")

    def _save_device(self, device_id, name, cert, token, address, port) -> int:
        """Remember a paired computer. Pairing again replaces what was known about it."""
        sealed = self.store.vault.seal(token, f"device:{device_id}")
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO paired_computers(device_id,name,cert,token,address,port,paired_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET name=excluded.name,"
                "cert=excluded.cert,token=excluded.token,address=excluded.address,"
                "port=excluded.port,paired_at=excluded.paired_at,synced_at=NULL,problem=NULL",
                (device_id, clean(name, 60) or "Computer", cert, sealed, address, port, utc_now()),
            )
            row = conn.execute(
                "SELECT id FROM paired_computers WHERE device_id=?", (device_id,)
            ).fetchone()
        self._forget_state(device_id)
        return row["id"]

    def _forget_state(self, device_id: str) -> None:
        for known in (self._sent, self._tried, self._reached, self._visited):
            known.pop(device_id, None)

    def _online(self, device_id: str) -> bool:
        """Either computer reached the other lately. A firewall may allow only one direction."""
        visited = self._visited.get(device_id)
        if visited is not None and time.monotonic() - visited < SYNC_EVERY + RETRY_EVERY:
            return True
        return self._reached.get(device_id, False)

    def view(self) -> dict[str, Any]:
        """What the dashboard shows. Never a token or a certificate."""
        devices = self._devices()
        pairing = self._pairing
        return {
            "on": self.on or self.store.setting("sharing_on") == "1",
            "problem": self.problem,
            "name": share.device_name(self.store),
            "addresses": self.addresses() if self.on else [],
            "port": self.port,
            "pairing": {"code": pairing.code, "expires_at": pairing.expires_at}
            if pairing and pairing.open
            else None,
            "nearby": self._nearby({row["device_id"] for row in devices}) if self.on else [],
            "devices": [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "paired_at": row["paired_at"],
                    "synced_at": row["synced_at"],
                    "online": self.on and self._online(row["device_id"]),
                    "problem": row["problem"],
                }
                for row in devices
            ],
            "phone": self.phone.view(),
        }

    def _nearby(self, paired: set[str]) -> list[dict[str, str]]:
        """Computers that show a pairing code right now and are not paired yet."""
        return [
            {"name": heard.name, "address": f"{heard.address}:{heard.port}"}
            for device_id, heard in list(self._heard.items())
            if heard.name and heard.recent and device_id not in paired
        ]

    # The door.

    def _build_door(self) -> FastAPI:
        door = FastAPI(title="QuotaMesh", docs_url=None, redoc_url=None, openapi_url=None)
        door.state.sharing = self
        door.add_middleware(Gate)

        @door.exception_handler(HTTPException)
        async def plain(request: Request, exc: HTTPException):
            phrase = http.HTTPStatus(exc.status_code).phrase
            return api_error(exc.status_code, phrase, "invalid_request")

        @door.exception_handler(LibraryError)
        async def refused(request: Request, exc: LibraryError):
            return api_error(exc.status, str(exc), "invalid_request")

        @door.exception_handler(RequestValidationError)
        async def invalid(request: Request, exc: RequestValidationError):
            # The default reply repeats the submitted values, which may be secrets.
            return api_error(400, "Some values are missing or not allowed.", "invalid_request")

        @door.post("/pair")
        async def pair(body: PairBody, request: Request):
            return await self._accept(body, request.client.host)

        @door.post("/sync")
        async def sync(request: Request):
            # The token is checked before the body is read, so a stranger cannot fill memory.
            row = await run_in_threadpool(self._known, request.headers.get("authorization", ""))
            if row is None:
                return api_error(401, "This computer is not paired.", "unauthorized")
            return await self._receive(row, await request.body(), request.client.host)

        door.include_router(self.phone.router)
        return door

    def _listen(self) -> socket.socket:
        """Take the port ourselves; uvicorn would end the whole app when it is busy."""
        port = self.port
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((self.host, port))
            listener.listen(64)  # On some systems a port in use is refused only here.
        except OSError:
            listener.close()
            raise LibraryError(
                f"Port {port} is busy, so sharing could not start. Close the other program that "
                "uses it, then try again."
            ) from None
        listener.setblocking(False)
        return listener

    async def _open(self) -> None:
        async with self._switching:
            if self.on:
                return
            try:
                await self._open_door()
            except LibraryError as exc:
                self.problem = str(exc)
                raise
            self.problem = None

    async def _open_door(self) -> None:
        await run_in_threadpool(self.device_id)
        failed = "Sharing could not start on this computer."
        try:
            _, password = await run_in_threadpool(self.certificate)
            config = uvicorn.Config(
                self.door,
                lifespan="off",
                access_log=False,
                log_config=None,
                ws="none",
                # Nothing sits in front of the door, so a claimed other address is a lie.
                proxy_headers=False,
                server_header=False,
                limit_concurrency=64,
                timeout_graceful_shutdown=2,
                ssl_certfile=str(self.store.data_dir / CERT_FILE),
                ssl_keyfile=str(self.store.data_dir / KEY_FILE),
                ssl_keyfile_password=password,
            )
            config.load()
        except (OSError, ValueError, VaultError):
            raise LibraryError(failed) from None
        listener = self._listen()
        port = listener.getsockname()[1]
        server = DoorServer(config, listener)
        serving = asyncio.create_task(server.serve(sockets=[]))
        while not server.started and not serving.done():
            await asyncio.sleep(0.01)
        if serving.done():
            listener.close()
            with contextlib.suppress(Exception):
                serving.result()
            raise LibraryError(failed)
        self._server, self._serving, self._bound_port = server, serving, port
        if self.discovery:
            # Finding each other is a convenience. Without it the address is typed.
            with contextlib.suppress(OSError):
                self._broadcast, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: Beacons(self), local_addr=(self.host, port), allow_broadcast=True
                )
        self._announce()

    async def close(self) -> None:
        """Close the door, and with it any pairing code and phone page."""
        async with self._switching:
            self._pairing = None
            self.phone.close()
            if self._broadcast:
                self._broadcast.close()
            server, serving = self._server, self._serving
            self._broadcast = self._server = self._serving = self._bound_port = None
            for known in (self._heard, self._reached, self._visited, self._tried):
                known.clear()
            if server and serving:
                server.should_exit = True
                _, late = await asyncio.wait({serving}, timeout=5)
                if late:
                    serving.cancel()
                    await asyncio.wait({serving}, timeout=1)

    def _not_in_demo(self) -> None:
        if self.app.state.demo_folder:
            raise LibraryError(DEMO)

    def _changed(self) -> None:
        self.app.state.activity.changed()

    async def switch(self, on: bool) -> None:
        self._not_in_demo()
        if on:
            await self._open()
        await run_in_threadpool(self.store.set_setting, "sharing_on", "1" if on else "0")
        if not on:
            await self.close()
            self.problem = None
        self._changed()

    async def rename(self, name: str) -> None:
        self._not_in_demo()
        text = clean(name, 60)
        if not text:
            raise LibraryError("Type a name for this computer.")
        await run_in_threadpool(self.store.set_setting, "device_name", text)
        self._changed()

    # Pairing.

    async def open_pairing(self) -> dict[str, Any]:
        """Show a new code. Only one works at a time."""
        self._not_in_demo()
        if not self.on:
            await self.switch(True)
        code = new_code()
        *_, own = await run_in_threadpool(self._me)
        key = await run_in_threadpool(pairing_key, code, own)
        expires = (datetime.now(UTC) + timedelta(seconds=PAIRING_SECONDS)).isoformat()
        self._pairing = Pairing(code, key, time.monotonic() + PAIRING_SECONDS, expires)
        self._announce()
        self._changed()
        return {
            "code": code,
            "expires_at": expires,
            "addresses": await run_in_threadpool(self.addresses, True),
            "port": self.port,
        }

    async def close_pairing(self) -> None:
        self._not_in_demo()
        self._pairing = None
        self._changed()

    async def _accept(self, body: PairBody, address: str) -> Response:
        """The side that shows the code: check that the other one knows it, then remember it."""
        closed = api_error(403, "No pairing code is open on this computer.", "pairing_closed")
        if self._pairing is None or not self._pairing.open:
            return closed  # Before any real work, so strangers cannot keep this computer busy.
        own_id, own_name, own_pem, own = await run_in_threadpool(self._me)
        try:
            joiner_pem, joiner = one_certificate(body.cert)
        except ValueError:
            return api_error(400, "Some values are missing or not allowed.", "invalid_request")
        # No await from here until the code is spent, so two requests cannot both use it.
        pairing = self._pairing
        if pairing is None or not pairing.open:
            self._pairing = None
            return closed
        # Checked with this computer's own certificate: someone in between has another one.
        expected = proof(pairing.key, b"join", own, joiner, body.device_id, body.name, body.port)
        if not hmac.compare_digest(expected, body.proof):
            pairing.wrong += 1
            if pairing.wrong >= PAIRING_TRIES:
                self._pairing = None
                self._changed()
            return api_error(403, "The code is not right.", "wrong_code")
        if body.device_id == own_id or joiner == own:
            return api_error(409, "This is the same computer.", "same_device")
        self._pairing = None
        token = secrets.token_urlsafe(32)
        await run_in_threadpool(
            self._save_device, body.device_id, body.name, joiner_pem, token, address, body.port
        )
        self._changed()
        answer = {"device_id": own_id, "name": own_name, "cert": own_pem, "token": token}
        answer["proof"] = proof(pairing.key, b"accept", own, joiner, own_id, own_name, token)
        return JSONResponse(answer, headers={"Cache-Control": "no-store"})

    async def join(self, address: str, code: str) -> dict[str, Any]:
        """Pair with the computer that shows this code, then sync for the first time."""
        self._not_in_demo()
        host, port = parse_address(address)
        if len(plain_code(code)) != CODE_LENGTH:
            raise LibraryError("The code has 12 letters and digits. Check it and try again.")
        no_answer = NO_ANSWER.format(place=f"{host}:{port}")
        try:
            found = await run_in_threadpool(
                socket.getaddrinfo, host, port, socket.AF_INET, socket.SOCK_STREAM
            )
        except (OSError, UnicodeError):
            raise LibraryError(no_answer) from None
        target = found[0][4][0]
        if not own_network(target):
            raise LibraryError("That address is on the internet. Use one on your own network.")
        if not self.on:
            await self.switch(True)
        own_id, own_name, own_pem, own = await run_in_threadpool(self._me)
        try:
            seen = await run_in_threadpool(
                ssl.get_server_certificate, (target, port), timeout=CONNECT_SECONDS
            )
            server_pem, server = one_certificate(seen)
        except (OSError, ValueError):
            raise LibraryError(no_answer) from None
        if server == own:
            raise LibraryError("That is this computer. Use the address of the other one.")
        key = await run_in_threadpool(pairing_key, code, server)
        body = {"device_id": own_id, "name": own_name, "cert": own_pem, "port": self.port}
        body["proof"] = proof(key, b"join", server, own, own_id, own_name, self.port)
        try:
            status, content = await self._post(target, port, server_pem, "/pair", body)
        except (httpx.HTTPError, httpx.InvalidURL, OSError):
            raise LibraryError(no_answer) from None
        accepted = self._check_answer(status, content, key, server, own, own_id)
        identifier = await run_in_threadpool(
            self._save_device,
            accepted.device_id,
            accepted.name,
            server_pem,
            accepted.token,
            target,
            port,
        )
        self._changed()
        result = await self.sync(identifier)
        return {"name": clean(accepted.name, 60) or "Computer"} | {k: result[k] for k in NOTHING}

    @staticmethod
    def _check_answer(status, content, key, server, own, own_id) -> Accepted:
        """The other computer must know the code too. Its own words are not shown."""
        try:
            answer = json.loads(content)
            if status != 200:
                reason = REFUSALS.get(answer["error"]["code"])
                raise LibraryError(reason or "The other computer refused to pair. Try a new code.")
            accepted = Accepted.model_validate(answer)
            _, claimed = one_certificate(accepted.cert)
            told = (accepted.device_id, accepted.name, accepted.token)
            expected = proof(key, b"accept", server, own, *told)
            if (
                hmac.compare_digest(expected, accepted.proof)
                and hmac.compare_digest(claimed, server)
                and accepted.device_id != own_id
            ):
                return accepted
        except LibraryError:
            raise
        except (ValueError, KeyError, TypeError, RecursionError):
            pass  # Not an answer from QuotaMesh, so it proved nothing either.
        raise LibraryError("The other computer could not prove that it knows the code.")

    async def forget(self, identifier: int) -> None:
        """Unpair. The other computer's token stops working here at once."""
        self._not_in_demo()
        row = await run_in_threadpool(self._device, identifier)

        def delete() -> None:
            with self.store.connection() as conn:
                conn.execute("DELETE FROM paired_computers WHERE id=?", (row["id"],))

        await run_in_threadpool(delete)
        self._forget_state(row["device_id"])
        self._changed()

    # Sync.

    def _known(self, authorization: str) -> dict[str, Any] | None:
        """The paired computer that this token belongs to."""
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        found = None
        for row in self._devices():
            with contextlib.suppress(VaultError):
                if secret_matches(token, self._token(row)):
                    found = row
        return found

    async def _receive(self, row: dict[str, Any], content: bytes, address: str) -> Response:
        """The other computer sent its keys: take what is newer and answer with the result."""
        device_id = row["device_id"]

        def exchange():
            try:
                body = json.loads(content)
                payload, sender, port = body["payload"], body["device_id"], body.get("port")
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                raise LibraryError(share.DAMAGED) from None
            if sender != device_id or not isinstance(payload, dict):
                raise LibraryError(share.DAMAGED)
            result = share.merge(self.library, payload)
            revision = share.revision(self.library)
            mine = share.snapshot(self.library, since=row["paired_at"])
            # Its request came from where it is now, which also finds it without broadcasts.
            port = port if type(port) is int and 1 <= port <= 65535 else None
            self._note(row, None, address, port, synced=True)
            return result, revision, json.dumps({"payload": mine}).encode()

        result, revision, answer = await run_in_threadpool(exchange)
        self._visited[device_id] = time.monotonic()
        self._sent[device_id] = revision
        self._tell(result, row["problem"] is not None)
        return Response(
            answer, media_type="application/json", headers={"Cache-Control": "no-store"}
        )

    def _note(self, row, problem, address=None, port=None, *, synced=False) -> None:
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE paired_computers SET problem=?,address=COALESCE(?,address),port=COALESCE(?,port),"
                "synced_at=COALESCE(?,synced_at) WHERE id=? AND token=?",
                (problem, address, port, utc_now() if synced else None, row["id"], row["token"]),
            )

    def _tell(self, result: dict[str, int], more: bool = False) -> None:
        """Refresh open dashboards, but only when there is something new to see."""
        if more or any(result.get(name) for name in NOTHING):
            self._changed()

    async def _post(self, address, port, pem, path, body, token=None) -> tuple[int, bytes]:
        """One request to exactly the computer that holds this certificate."""
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        timeout = httpx.Timeout(30, connect=CONNECT_SECONDS)
        url = f"https://{address}:{port}{path}"
        async with (
            httpx.AsyncClient(
                verify=pinned(pem), trust_env=False, follow_redirects=False, timeout=timeout
            ) as client,
            client.stream("POST", url, content=content, headers=headers) as response,
        ):
            received = bytearray()
            async for chunk in response.aiter_bytes():
                received += chunk
                if len(received) > MAX_SYNC:
                    raise httpx.DecodingError("The answer is too large.")
            return response.status_code, bytes(received)

    def _places(self, row: dict[str, Any]) -> list[tuple[str, int]]:
        """Where to try: the last broadcast first, then where it worked before."""
        places = []
        heard = self._heard.get(row["device_id"])
        if heard:
            places.append((heard.address, heard.port))
        if row["address"] and row["port"]:
            places.append((row["address"], row["port"]))
        return list(dict.fromkeys(places))

    async def sync(self, identifier: int | None = None) -> dict[str, int]:
        """Exchange keys with one paired computer, or with all of them."""
        self._not_in_demo()
        if not self.on:
            raise LibraryError("Turn on sharing first.")
        if identifier is None:
            rows = await run_in_threadpool(self._devices)
        else:
            rows = [await run_in_threadpool(self._device, identifier)]
        total = {"synced": 0, "failed": 0} | NOTHING
        for row in rows:
            # After the other side unpaired, only asking for this one computer tries again.
            gone = identifier is None and row["problem"] == UNPAIRED
            result = None if gone else await self._sync_one(row)
            total["failed" if result is None else "synced"] += 1
            for name in NOTHING:
                total[name] += (result or NOTHING).get(name, 0)
        return total

    async def _sync_one(self, row: dict[str, Any]) -> dict[str, int] | None:
        """Send this computer's keys and take the other's. None when it did not work."""
        device_id = row["device_id"]

        def outgoing():
            revision = share.revision(self.library)
            body = {"device_id": self.device_id(), "port": self.port}
            body["payload"] = share.snapshot(self.library, since=row["paired_at"])
            return revision, json.dumps(body).encode(), self._token(row)

        async with self._syncing:
            self._tried[device_id] = time.monotonic()
            revision, body, token = await run_in_threadpool(outgoing)
            result, problem, where = None, row["problem"], (None, None)
            for place in self._places(row):
                try:
                    status, content = await self._post(*place, row["cert"], "/sync", body, token)
                except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
                    if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                        problem = OTHER_CERT
                    continue
                if status == 200:
                    result = await run_in_threadpool(self._take, row, revision, content)
                if result is not None:
                    problem, where = None, place
                else:
                    # 503 means busy: the next try will tell.
                    known = {401: UNPAIRED, 413: TOO_LARGE, 503: row["problem"]}
                    problem = known.get(status, UNREADABLE)
                break
            self._reached[device_id] = result is not None
            if problem == UNPAIRED:
                self._visited.pop(device_id, None)
            if result is not None or problem != row["problem"]:
                await run_in_threadpool(self._note, row, problem, *where, synced=result is not None)
        self._tell(result or NOTHING, problem != row["problem"])
        return result

    def _take(self, row, sent: str, content: bytes) -> dict[str, int] | None:
        """Merge the answer, unless the person unpaired this computer in the meantime."""
        try:
            payload = json.loads(content)["payload"]
            if self._device(row["id"])["token"] != row["token"]:
                return None
            unchanged = share.revision(self.library) == sent
            result = share.merge(self.library, payload)
        except (LibraryError, ValueError, KeyError, TypeError, RecursionError):
            return None
        # A key saved here while the request was on its way still has to go out.
        self._sent[row["device_id"]] = share.revision(self.library) if unchanged else sent
        return result

    # In the background.

    def hear(self, data: bytes, sender: str) -> None:
        """Note a broadcast. Anything that does not look like one is ignored."""
        if len(data) > MAX_BEACON or not own_network(sender):
            return
        try:
            message = json.loads(data)
            device_id, port, name = message["id"], message["port"], message.get("name")
            if message["app"] != "quotamesh" or message["v"] != 1:
                return
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return
        if not isinstance(device_id, str) or not re.fullmatch(r"[0-9a-f]{32}", device_id):
            return
        if type(port) is not int or not 1 <= port <= 65535 or device_id == self._own_id:
            return
        name = clean(name, 60) if isinstance(name, str) else None
        self._heard.pop(device_id, None)
        while len(self._heard) >= MAX_HEARD:
            self._heard.pop(next(iter(self._heard)))
        self._heard[device_id] = Heard(sender, port, name, time.monotonic())

    def _announce(self) -> None:
        """Say where this computer is. Its name is told only while a pairing code is open."""
        if not self._broadcast:
            return
        message = {"app": "quotamesh", "v": 1, "id": self._own_id, "port": self.port}
        if self._pairing and self._pairing.open:
            message["name"] = share.device_name(self.store)
        data = json.dumps(message).encode()
        # Some systems send the general broadcast through one adapter only.
        near = [text.rpartition(".")[0] + ".255" for text in self.addresses()]
        for target in dict.fromkeys(["255.255.255.255", *near]):
            with contextlib.suppress(OSError):
                self._broadcast.sendto(data, (target, self.port))

    async def run(self) -> None:
        """Keep the door open and the computers in step while QuotaMesh is open."""
        try:
            await asyncio.gather(self._watch(), self._keep_synced())
        finally:
            await self.close()

    async def _watch(self) -> None:
        """Open the door again after a restart, broadcast, and refresh what the dashboard shows."""
        shown, announced, tried = None, None, None
        while True:
            try:
                now = time.monotonic()
                wanted = not self.app.state.demo_folder and (
                    await run_in_threadpool(self.store.setting, "sharing_on") == "1"
                )
                if wanted and not self.on and (tried is None or now - tried > RETRY_EVERY):
                    tried = now
                    with contextlib.suppress(LibraryError):
                        await self._open()
                if self.on and (announced is None or now - announced > BEACON_EVERY):
                    announced = now
                    self._announce()
                view = await run_in_threadpool(self.view)
                visible = [view[name] for name in ("on", "problem", "nearby", "pairing", "phone")]
                visible.append([(item["id"], item["online"]) for item in view["devices"]])
                if shown is not None and shown != visible:
                    self._changed()
                shown = visible
            except Exception as exc:  # noqa: BLE001 - one bad round must not end sharing
                LOG.warning("Sharing had a problem: %s", type(exc).__name__)
            await asyncio.sleep(TICK)

    async def _keep_synced(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            if not self.on or self.app.state.demo_folder:
                continue
            try:
                revision = await run_in_threadpool(share.revision, self.library)
                for row in await run_in_threadpool(self._devices):
                    if row["problem"] != UNPAIRED and self._due(row["device_id"], revision):
                        await self._sync_one(row)
            except Exception as exc:  # noqa: BLE001 - one bad round must not end the syncs
                LOG.warning("Syncing had a problem: %s", type(exc).__name__)

    def _due(self, device_id: str, revision: str) -> bool:
        """Something changed here, a minute passed, or a silent computer may be back."""
        tried = self._tried.get(device_id)
        if tried is None:
            return True
        waited = time.monotonic() - tried
        if not self._reached.get(device_id):
            heard = self._heard.get(device_id)
            back = heard is not None and heard.at > tried
            return back or waited > RETRY_EVERY
        return waited > SYNC_EVERY or self._sent.get(device_id) != revision
