"""Opt-in live suite: real Gemini and OpenAI behind an in-process QuotaMesh.

    python -m pytest -m live tests/live -q --tb=short -p no:cacheprovider

Keys come from the checkout's ``.env`` (``QM_ENV_FILE`` overrides; a linked git worktree also
finds its main checkout's file). A real key is only ever pasted into the encrypted vault of a
temporary data folder, never written to a file. Budgets, model choice and safety rules are
described in docs/live-testing.md. Nothing in this suite prints keys, prompts or replies.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from quotamesh.app import create_app
from quotamesh.envfile import (
    EnvEntry,
    EnvFileError,
    Secret,
    is_placeholder,
    parse_env,
    provider_for,
)

from .helpers import (
    CountingTransport,
    LiveBudget,
    LiveGateway,
    ProviderHealth,
    choose_gemini_model,
    choose_openai_model,
    contains_any,
    find_env_file,
    list_models,
    live_data_dir,
)

PROVIDERS = ("gemini", "openai")
_BUDGET: LiveBudget | None = None
_SECRETS: list[Secret] = []


@dataclass
class LiveEnvironment:
    path: Path | None
    problem: str | None = None
    entries: dict[str, EnvEntry] = field(default_factory=dict)
    secrets: dict[str, Secret] = field(default_factory=dict)

    def setting(self, name: str, default: str | None = None) -> str | None:
        """A non-secret override from the process environment, then from the .env file."""
        if os.environ.get(name):
            return os.environ[name]
        entry = self.entries.get(name)
        if entry is not None and not is_placeholder(entry.value.reveal()):
            return entry.value.reveal().strip()
        return default


@pytest.fixture(scope="session")
def live_environment():
    path = find_env_file(Path(__file__).resolve().parent)
    environment = LiveEnvironment(path)
    if path is None:
        environment.problem = "no .env file found (set QM_ENV_FILE to its path)"
    elif not path.is_file():
        environment.problem = "QM_ENV_FILE does not point to a file"
    else:
        try:
            environment.entries = parse_env(path.read_bytes()).entries
        except (OSError, EnvFileError) as exc:  # messages never include file content
            environment.problem = f"the .env file is unreadable: {exc}"
    for entry in sorted(environment.entries.values(), key=lambda entry: entry.line):
        provider = provider_for(entry.name)
        if (
            provider in PROVIDERS
            and provider not in environment.secrets
            and not is_placeholder(entry.value.reveal())
        ):
            environment.secrets[provider] = entry.value
    _SECRETS[:] = environment.secrets.values()
    return environment


@pytest.fixture(params=PROVIDERS)
def provider(request) -> str:
    return request.param


@pytest.fixture
def real_key(provider, live_environment) -> Secret:
    if live_environment.problem:
        pytest.skip(f"live keys unavailable: {live_environment.problem}")
    if provider not in live_environment.secrets:
        pytest.skip(f"no usable {provider} key in {live_environment.path.name}")
    return live_environment.secrets[provider]


@pytest.fixture(scope="session")
def live_budget(live_environment) -> LiveBudget:
    global _BUDGET
    _BUDGET = LiveBudget(
        {
            name: int(live_environment.setting(f"QM_LIVE_MAX_{name.upper()}", "10"))
            for name in PROVIDERS
        }
    )
    return _BUDGET


@pytest.fixture(scope="session")
def provider_health() -> ProviderHealth:
    return ProviderHealth()


@pytest.fixture
def model(provider, real_key, live_environment) -> str:
    """QM_LIVE_<PROVIDER>_MODEL, else an inexpensive model from a free listing."""
    if override := live_environment.setting(f"QM_LIVE_{provider.upper()}_MODEL"):
        return override.removeprefix("models/")
    choose = choose_gemini_model if provider == "gemini" else choose_openai_model
    chosen = choose(list_models(provider, real_key))
    if chosen is None:
        pytest.skip(f"no inexpensive {provider} model is listed for this key")
    return chosen


@pytest.fixture
async def gateway(live_budget):
    """A fresh in-process QuotaMesh with its own temporary data directory per test."""
    with live_data_dir() as directory:
        transport = CountingTransport(httpx.AsyncHTTPTransport(), live_budget)
        app = create_app(directory, transport, allow_test_host=True)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver", timeout=300
        )
        try:
            yield LiveGateway(app, client, transport, directory)
        finally:
            await client.aclose()
            await app.state.client.aclose()
            app.state.store.close()  # the lifespan would do this; ASGITransport never runs it


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Last line of defence: a failure report that would show a key is withheld."""
    outcome = yield
    report = outcome.get_result()
    values = [secret.reveal().strip() for secret in _SECRETS]
    shown = str(report.longrepr) + "".join(text for _, text in report.sections)
    if values and contains_any(shown, values):
        report.longrepr = "report withheld: it contained a key"
        report.sections = []


def pytest_terminal_summary(terminalreporter):
    if _BUDGET is not None:
        terminalreporter.write_line("QuotaMesh live budget used: " + _BUDGET.summary())
