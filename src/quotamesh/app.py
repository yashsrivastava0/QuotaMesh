"""Application factory and process lifecycle for the local QuotaMesh service."""

from __future__ import annotations

import asyncio
import functools
import logging
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles

from quotamesh import monitor
from quotamesh.activity import ActivityFeed
from quotamesh.config import data_directory
from quotamesh.library import Library, LibraryError
from quotamesh.lifecycle import process_lock
from quotamesh.routes.care import router as care_router
from quotamesh.routes.dashboard import router as dashboard_router
from quotamesh.routes.desktop import router as desktop_router
from quotamesh.routes.gateway import router as gateway_router
from quotamesh.routes.library import router as library_router
from quotamesh.routes.lists import router as lists_router
from quotamesh.routes.proxy import router as proxy_router
from quotamesh.routes.session import router as session_router
from quotamesh.routes.setup import router as setup_router
from quotamesh.security import api_error, local_host_guard
from quotamesh.store import Store
from quotamesh.sync import Sync
from quotamesh.vault import VaultError

UI = Path(__file__).parent / "ui"


@functools.cache
def tls_context():
    """Loading the certificate bundle takes longer than the rest of the start-up, so share it."""
    return httpx.create_ssl_context()


def browser_session(store: Store) -> str:
    """The dashboard's session token. It survives restarts, so a bookmark keeps working."""
    saved = store.setting("browser_session")
    if saved:
        with suppress(VaultError):
            return store.vault.open(saved, "browser-session")
    token = secrets.token_urlsafe(32)
    store.set_setting("browser_session", store.vault.seal(token, "browser-session"))
    return token


def create_app(
    data_dir: Path | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    *,
    allow_test_host: bool = False,
    background: bool = False,
) -> FastAPI:
    """Create the single-process local dashboard and proxy.

    ``background`` starts the folder watcher with the server; tests and tools leave it off.
    """
    # httpx logs full addresses at INFO, and a few services take the key in the address.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    store = Store(data_dir or data_directory())
    store.prune_history(datetime.now(UTC))
    client = httpx.AsyncClient(
        transport=upstream_transport,
        verify=tls_context(),
        follow_redirects=False,
        # Reads are bounded by profile deadlines and the idle timeouts of the gateway and the
        # proxy. Writing is slow to finish when a large upload goes over a slow link.
        timeout=httpx.Timeout(connect=5, read=None, write=600, pool=30),
        # Agents make many long calls at once, and each one holds a connection.
        limits=httpx.Limits(max_connections=1000, max_keepalive_connections=100),
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        tasks = []

        def begin() -> None:
            if background:
                tasks.append(asyncio.create_task(monitor.run(application)))

        try:
            if getattr(application.state, "lock_held", False):
                # `quotamesh start` already holds this data directory's lock.
                begin()
                yield
            else:
                with process_lock(store.data_dir):
                    begin()
                    yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await client.aclose()
            finally:
                store.close()

    app = FastAPI(
        title="QuotaMesh", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.store = store
    app.state.local_key = store.gateway_key()  # apps that call /v1
    app.state.cli_key = store.cli_key()  # `quotamesh open` and other commands
    # The printed one-time link never expires until used; CLI/browser links expire (security.py).
    app.state.bootstrap_token = secrets.token_urlsafe(32)
    app.state.bootstrap_tokens = {app.state.bootstrap_token: None}
    app.state.session_token = browser_session(store)
    app.state.client = client
    app.state.lock_held = False
    app.state.diagnostic_write_failures = 0
    app.state.degraded = {}
    app.state.accounting_failed = not store.settle_accounting()
    app.state.activity = ActivityFeed()
    app.state.library = Library(store)
    app.state.sync = Sync(app.state.library)
    app.state.demo_folder = None  # the only folder `quotamesh demo` may read
    app.state.desktop = None  # the desktop app's native dialogs, when it runs inside one
    app.state.scan = None  # progress of a running folder scan
    app.state.checking = set()  # ids of keys being checked right now
    app.state.check_slots = asyncio.Semaphore(4)
    # What the proxy remembers between requests, by (key id, model) or (project id, service).
    app.state.probed = {}
    app.state.reserved = {}  # money set aside for running calls, by project id
    app.state.refused = {}
    app.state.in_use = {}
    app.middleware("http")(local_host_guard(allow_test_host=allow_test_host))
    app.mount("/static", StaticFiles(directory=str(UI / "static")), name="static")
    app.include_router(dashboard_router)
    app.include_router(gateway_router)
    app.include_router(session_router)
    app.include_router(library_router)
    app.include_router(care_router)
    app.include_router(lists_router)
    app.include_router(proxy_router)
    app.include_router(desktop_router)
    app.include_router(setup_router)

    @app.exception_handler(LibraryError)
    async def refused(request: Request, exc: LibraryError):
        code = {401: "unauthorized", 404: "not_found"}.get(exc.status, "invalid_request")
        return api_error(exc.status, str(exc), code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        # The default reply repeats the submitted values, which may be secrets.
        return api_error(400, "Some values are missing or not allowed.", "invalid_request")

    return app
