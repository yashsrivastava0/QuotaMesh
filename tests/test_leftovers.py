"""Copies of saved keys in chats and command histories. Made-up keys and homes only."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import sys

import pytest
from test_accounts import home, library, scan  # noqa: F401
from test_library import write
from test_library_api import app, browser, client_for  # noqa: F401
from test_recognize import CLAUDE, GOOGLE, OPENAI, fake

from quotamesh import leftovers
from quotamesh.leftovers import Values, telling
from quotamesh.library import LibraryError
from quotamesh.scan import read_pasted

OPAQUE = fake("", 40, "9f3c17e0b5d28a64")
LINES = [fake(start, 64, "Qm4Zt8Lw2Xs6Vb0Nc5Hd9Jf3Kg7Pr1Ty") for start in ("", "A", "Bq", "C7x")]
PEM = "\n".join(
    [
        "-----BEGIN " + "PRIVATE KEY-----",
        *(line[:64] for line in LINES),
        "-----END PRIVATE KEY-----",
    ]
)


def save(library, text):  # noqa: F811
    return library.add_pasted(read_pasted(text))["added"][0]


def look(library, home, **options):  # noqa: F811
    result = leftovers.search(library, home, **options)
    return result, {row["file"]: row for row in result["found"]}


# --- Chats and command histories -------------------------------------------------------------------


def test_copies_are_found_where_tools_and_shells_keep_them(library, home, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    claude, openai = save(library, CLAUDE), save(library, OPENAI)
    save(library, f"GEMINI_API_KEY={GOOGLE}")
    chat = [{"content": f"use {CLAUDE} please"}, {"content": f"{CLAUDE}\n{OPENAI}"}]
    write(home / ".claude/projects/-shop/a.jsonl", "\n".join(map(json.dumps, chat)))
    write(home / ".claude/projects/-shop/a/tool-results/b.txt", "nothing here")
    write(home / ".zsh_history", f": 1766480400:0;export OPENAI_API_KEY={OPENAI}\n")
    write(home / "notes.txt", CLAUDE)  # no tool's place, so it is not read
    result, found = look(library, home)
    assert (result["complete"], result["keys"], result["files"]) == (True, 3, 3)
    assert set(found) == {"~/.claude/projects/-shop/a.jsonl", "~/.zsh_history"}
    row = found["~/.claude/projects/-shop/a.jsonl"]
    assert (row["kind"], row["tool"]) == ("chat", "Claude Code")
    assert row["keys"] == [{"id": claude, "times": 2}, {"id": openai, "times": 1}]
    assert found["~/.zsh_history"]["tool"] == "Zsh" and row["changed"].endswith("+00:00")
    for value in (CLAUDE, OPENAI, "please"):
        assert value not in json.dumps(result) and value not in caplog.text
    assert CLAUDE in (home / ".claude/projects/-shop/a.jsonl").read_text()  # nothing is changed


@pytest.mark.parametrize("before", [0, 1, 40, 107, 108, 200])
def test_a_value_across_two_pieces_is_counted_once(library, home, monkeypatch, before):  # noqa: F811
    monkeypatch.setattr(leftovers, "CHUNK", 1024)
    claude = save(library, CLAUDE)
    text = "x" * (1024 - before) + CLAUDE + "y" * 3000 + CLAUDE
    write(home / ".bash_history", text)
    assert look(library, home)[1]["~/.bash_history"]["keys"] == [{"id": claude, "times": 2}]


def test_values_with_line_ends_and_quotes_are_found_inside_json(library, home):  # noqa: F811
    phrase = 'Tr0ub4dor "and" 3\nsecond line é'
    login = library.add_secret(name="Mail", value=phrase, username=None, note=None, owner=None)
    account = {"type": "service_account", "private_key": PEM + "\n", "client_email": "a@b.example"}
    google = save(library, json.dumps(account, indent=2))
    once, twice = json.dumps({"text": phrase}), json.dumps({"arguments": json.dumps([phrase])})
    write(home / ".codex/history.jsonl", once)
    write(home / ".codex/sessions/2026/12/rollout.jsonl", twice)
    write(home / ".gemini/tmp/abc/logs.json", json.dumps(phrase, ensure_ascii=False))
    numbered = "\n".join(f"{n:>6}\t{line}" for n, line in enumerate(PEM.splitlines(), 1))
    write(home / ".claude/projects/-a/read.jsonl", json.dumps({"content": numbered}))
    write(home / ".claude/projects/-a/json.jsonl", json.dumps(json.dumps(account)))
    found = look(library, home)[1]
    keys = {file.rsplit("/")[-1]: [key["id"] for key in row["keys"]] for file, row in found.items()}
    assert keys == {
        "history.jsonl": [login],
        "rollout.jsonl": [login],
        "logs.json": [login],
        "read.jsonl": [google],
        "json.jsonl": [google],
    }


def test_databases_of_editors_are_searched_as_plain_bytes(library, home):  # noqa: F811
    save(library, CLAUDE)
    apps = home / leftovers.APPS.get(sys.platform, ".config/")
    user = apps / "Cursor/User"
    for name in ("globalStorage/state.vscdb", "workspaceStorage/1a/state.vscdb-wal"):
        write(user / name, "SQLite format 3\0" + CLAUDE)
    write(apps / "Code/User/workspaceStorage/2b/chatSessions/c.json", CLAUDE)
    write(user / "globalStorage/saoudrizwan.claude-dev/tasks/1/ui_messages.json", CLAUDE)
    write(user / "globalStorage/another.extension/data.json", CLAUDE)
    tools = sorted(row["tool"] for row in look(library, home)[1].values())
    assert tools == ["Cline", "Copilot Chat in VS Code", "Cursor", "Cursor"]


def test_files_of_aider_lie_in_the_project(library, home):  # noqa: F811
    write(home / "code/shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    write(home / "code/shop/.aider.chat.history.md", f"> {CLAUDE}\n")
    scan(library, home / "code")
    assert list(look(library, home)[1]) == ["~/code/shop/.aider.chat.history.md"]


def test_ids_short_values_and_common_words_are_not_looked_for(library, home):  # noqa: F811
    save(library, "GOOGLE_CLOUD_PROJECT=my-shop-prod")
    for name, value in (
        ("a", "Tr0ub4dor&3"),
        ("b", "administrator"),
        ("c", "super-secret-key-123"),
    ):
        library.add_secret(name=name, value=value, username=None, note=None, owner=None)
    write(home / ".bash_history", "my-shop-prod Tr0ub4dor&3 administrator super-secret-key-123")
    result, found = look(library, home)
    assert not found and (result["keys"], result["left_out"]) == (0, 3)
    assert telling("correct-horse-battery-9") and telling(OPAQUE) and telling(CLAUDE)
    assert (
        not telling("mysql-password-2024")
        and not telling("localhost:5432")
        and not telling("your-api-key-here-please")
    )


def test_a_shared_password_names_every_entry(library, home):  # noqa: F811
    options = {"value": "Tr0ub4dor&3-long", "note": None, "owner": None}
    ids = [library.add_secret(name=n, username=f"{n}@example.com", **options) for n in "ab"]
    write(home / ".psql_history-main", "\\password Tr0ub4dor&3-long")
    row = look(library, home)[1]["~/.psql_history-main"]
    assert [key["id"] for key in row["keys"]] == ids and row["tool"] == "PostgreSQL"


def test_it_says_when_the_time_was_not_enough(library, home, monkeypatch):  # noqa: F811
    save(library, CLAUDE)
    write(home / ".bash_history", CLAUDE)
    assert look(library, home, seconds=0)[0] | {"left_out": 0} == {
        "complete": False,
        "keys": 1,
        "left_out": 0,
        "files": 0,
        "found": [],
        "skipped": [],
    }

    # The time ends in the middle of a file: what was found until then is told.
    class Slow(io.BytesIO):
        def read(self, size):
            clock[0] += 6
            return super().read(size)

    clock = [0.0]
    monkeypatch.setattr(leftovers, "CHUNK", 256)
    monkeypatch.setattr(leftovers.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(leftovers, "_opened", lambda path: Slow(CLAUDE.encode() + bytes(9999)))
    result, found = look(library, home, seconds=10)
    assert found and not result["complete"]


def test_large_files_are_named_but_not_read(library, home, monkeypatch):  # noqa: F811
    save(library, CLAUDE)
    monkeypatch.setattr(leftovers, "MAX_FILE", 50)
    write(home / ".bash_history", CLAUDE)
    result, found = look(library, home)
    assert not found and result["files"] == 0
    assert [(s["file"], s["reason"]) for s in result["skipped"]] == [
        ("~/.bash_history", "Too large")
    ]


@pytest.mark.skipif(os.name == "nt", reason="Pipes and links without extra rights")
def test_links_and_pipes_are_left_alone(library, home, tmp_path):  # noqa: F811
    save(library, CLAUDE)
    outside = write(tmp_path / "outside/chat.jsonl", CLAUDE)
    folder = home / ".claude/projects/-shop"
    folder.mkdir(parents=True)
    (folder / "file.jsonl").symlink_to(outside)
    (folder / "folder").symlink_to(outside.parent)
    os.mkfifo(folder / "pipe.jsonl")
    os.mkfifo(home / ".bash_history")
    (home / ".codex").symlink_to(outside.parent)
    result, found = look(library, home)
    assert not found and result["complete"] and result["files"] == 0
    # A tool's own folder that is a link is told, because its chats were not looked at.
    skipped = {(row["tool"], row["file"], row["reason"]) for row in result["skipped"]}
    assert skipped == {("Codex", "~/.codex", "A link to another place")}
    for name in ("file.jsonl", "pipe.jsonl"):  # exchanged after it was listed
        with pytest.raises(OSError):
            leftovers._opened(str(folder / name))


def test_only_one_search_runs_at_a_time(library, home):  # noqa: F811
    with leftovers._alone(), pytest.raises(LibraryError, match="already looking"):
        look(library, home)
    assert look(library, home)[0]["complete"]


def test_every_value_is_found_wherever_it_stands():
    known = {
        fake(start, 30 + n): [n] for n, start in enumerate(("sk-", "gh_", "", "Zz", "q7", "--"))
    }
    known["correct-horse-battery-9"] = [6]
    known[next(iter(known))[3:25]] = [7]  # a value inside another one
    values = Values(known)
    data = " ".join(known).encode()
    hits = [(at, value) for at, value in values.find(data)]
    expected = {
        (m.start(), value.encode())
        for value in known
        for m in re.finditer(b"(?=" + re.escape(value.encode()) + b")", data)
    }
    assert set(hits) == expected and len(hits) == len(expected)
    assert not list(Values({}).find(data))


def test_places_are_written_alike():
    for tools in (leftovers.CHATS, leftovers.COMMANDS, leftovers.IN_EDITOR, leftovers.IN_PROJECT):
        for path in (path for paths in tools.values() for path in paths):
            assert not path.startswith("/") and "\\" not in path and "**" not in path


# --- The routes ------------------------------------------------------------------------------------


async def test_only_the_dashboard_may_look(app, browser, home):  # noqa: F811
    added = await browser.post("/api/keys", json={"text": f"ANTHROPIC_API_KEY={CLAUDE}"})
    write(home / ".bash_history", f"export ANTHROPIC_API_KEY={CLAUDE}\n")
    reply = await browser.post("/api/leftovers", json={})
    assert reply.json()["found"][0]["keys"] == [{"id": added.json()["added"][0], "times": 1}]
    assert reply.headers["cache-control"] == "no-store" and CLAUDE not in reply.text
    async with client_for(app) as program:
        program.headers["Authorization"] = "Bearer " + app.state.local_key
        assert (await program.post("/api/leftovers", json={})).status_code == 401
    # The demo reads its own sample folder instead of the home.
    app.state.demo_folder = home / "samples"
    write(app.state.demo_folder / ".zsh_history", f"x {CLAUDE}")
    [row] = (await browser.post("/api/leftovers", json={})).json()["found"]
    assert (row["tool"], row["file"]) == ("Zsh", "~/.zsh_history")
