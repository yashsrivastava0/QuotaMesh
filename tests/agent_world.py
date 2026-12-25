"""A throwaway home with two projects and made-up keys, for the commands that agents run."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_recognize import CLAUDE, MIXED, OPENAI, fake
from typer.testing import CliRunner

from quotamesh.cli import app as cli
from quotamesh.library import Library
from quotamesh.store import Store

GROQ = fake("gsk_", 52)
RESEND = fake("re_", 32)
ANOTHER_OPENAI = fake("sk-" + "proj-", 100, MIXED[::-1])  # fake() repeats itself
CLEARED = [
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "GROQ_API_KEY",
    "RESEND_API_KEY",
    "PORT",
    "DATABASE_URL",
    "JWT_SECRET",
    "STRIPE_SECRET_KEY",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "XDG_CONFIG_HOME",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "CLAUDE_CODE_GIT_BASH_PATH",
]
EXAMPLE = (
    "PORT=3000\nOPENAI_API_KEY=\nRESEND_API_KEY=your_key_here\nJWT_SECRET=changeme\n"
    "DATABASE_URL=postgres://app:app@localhost:5432/app\n"
)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def git(folder: Path, *arguments: str) -> None:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main"]
    subprocess.run(["git", *who, "-C", str(folder), *arguments], check=True, capture_output=True)


class World:
    def __init__(self, root: Path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.home, self.data = root / "home", root / "data"
        self.work = self.home / "work"
        self.shop, self.old = self.work / "shop", self.work / "old-app"

    def library(self) -> Library:
        return Library(Store(self.data))

    def run(self, *arguments, folder: Path | None = None, input: str | None = None):
        self.monkeypatch.chdir(folder or self.shop)
        result = CliRunner().invoke(cli, list(arguments), input=input)
        if result.exception and not isinstance(result.exception, SystemExit):
            raise result.exception
        self.silent_about_secrets(result.output)
        return result

    def json(self, *arguments, **options) -> dict:
        return json.loads(self.run(*arguments, **options).stdout)

    def silent_about_secrets(self, text: str) -> None:
        for value in (CLAUDE, OPENAI, GROQ, RESEND, ANOTHER_OPENAI):
            assert value not in text and value[10:30] not in text

    def statuses(self, result: dict) -> dict:
        return {row["name"]: (row["status"], row["source"]) for row in result["variables"]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = World(tmp_path.resolve(), monkeypatch)
    world.home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(world.home))
    monkeypatch.setenv("LOCALAPPDATA", str(world.home / "AppData/Local"))
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(world.data))
    for name in CLEARED:
        monkeypatch.delenv(name, raising=False)

    write(world.old / ".env", f"OPENAI_API_KEY={OPENAI}\nANTHROPIC_API_KEY={CLAUDE}\n")
    write(world.shop / ".env.example", EXAMPLE)
    write(world.shop / ".env", "APP_NAME=shop\n")
    write(world.shop / "server.js", "const key = process.env.ANTHROPIC_API_KEY\n")
    git(world.shop, "init", "-q")
    library = world.library()
    library.set_owner_rule(str(world.work), "Company")
    library.scan_folder(library.add_folder(str(world.old))["id"])
    yield world
    assert os.environ["QUOTAMESH_KEYCHAIN"] == "off"
