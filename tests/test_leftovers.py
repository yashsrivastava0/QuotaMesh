"""Copies of saved keys in chats, command histories and old commits. Made-up keys and homes only."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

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


# --- Old commits -----------------------------------------------------------------------------------


class Repository:
    def __init__(self, root: Path):
        self.root, self.day = root, 0
        root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *arguments, **options):
        self.day += 1
        moment = (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=self.day)).isoformat()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_DATE": moment,
            "GIT_COMMITTER_DATE": moment,
        }
        who = ["-c", "user.name=A", "-c", "user.email=a@example.com"]
        done = subprocess.run(
            ["git", *who, "-C", str(self.root), *arguments],
            env=env,
            check=False,
            capture_output=True,
            **options,
        )
        assert done.returncode == 0, done.stderr.decode()
        return done.stdout.decode().strip()

    def commit(self, files: dict[str, str | None]) -> str:
        for name, text in files.items():
            if text is None:
                (self.root / name).unlink()
            else:
                write(self.root / name, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def shop(library, home):  # noqa: F811
    """A project with a saved key, and its repository."""
    repository = Repository(home / "code/shop")
    write(repository.root / ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    write(repository.root / ".gitignore", ".env\n")
    scan(library, home / "code")
    return repository


def project(library):  # noqa: F811
    return library.projects()[0]["id"]


def test_a_deleted_key_is_found_in_an_old_commit(library, shop, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    openai, claude = save(library, OPENAI), library.key_for_value(CLAUDE)["id"]
    first = shop.commit({"config.js": f'const key = "{CLAUDE}"\n', "a b/ü.txt": f"-- {OPENAI}\n"})
    shop.commit({"readme.md": "hello\n"})
    second = shop.commit({"config.js": "const key = process.env.KEY\n"})
    result = leftovers.history(library, project(library))
    assert result["complete"] and result["keys"] == 2
    rows = {row["key"]: row for row in result["found"]}
    row = rows[claude]
    assert (row["file"], row["removed"]) == ("config.js", True)
    assert (row["oldest"]["commit"], row["newest"]["commit"]) == (first, second)
    assert row["oldest"]["date"] < row["newest"]["date"] < "2026-03-01"
    # Still there, so the only commit with it is its oldest and its newest one.
    row = rows[openai]
    assert (row["file"], row["removed"]) == ("a b/ü.txt", False)
    assert row["oldest"] == row["newest"] and row["newest"]["commit"] == first
    assert all(v not in json.dumps(result) + caplog.text for v in (CLAUDE, OPENAI, "const key"))


def test_all_branches_and_merges_are_read(library, shop):  # noqa: F811
    shop.commit({"a.txt": "one\n"})
    shop.git("checkout", "-q", "-b", "other")
    shop.commit({"a.txt": "two\n", "old.env": f"KEY={GOOGLE}\n"})
    shop.commit({"old.env": None})
    shop.git("checkout", "-q", "main")
    shop.commit({"a.txt": "three\n"})
    shop.git("merge", "-q", "--no-commit", "-s", "ours", "other")
    write(shop.root / "a.txt", f"four {CLAUDE}\n")  # only the merge itself has this line
    shop.git("add", "-A")
    shop.git("commit", "-q", "-m", "merge")
    shop.git("checkout", "-q", "-b", "short")  # merged without a trace, and then deleted
    shop.commit({"side.txt": f"{OPENAI}\n"})
    shop.git("checkout", "-q", "main")
    shop.git("merge", "-q", "-m", "merge", "-s", "ours", "short")
    shop.git("branch", "-q", "-D", "short")
    google, openai = save(library, GOOGLE), save(library, OPENAI)
    found = {
        (r["key"], r["file"], r["removed"])
        for r in leftovers.history(library, project(library))["found"]
    }
    claude = library.key_for_value(CLAUDE)["id"]
    assert found == {
        (google, "old.env", True),
        (claude, "a.txt", False),
        (openai, "side.txt", False),
    }


def test_attributes_and_long_lines_hide_nothing(library, shop, monkeypatch):  # noqa: F811
    monkeypatch.setattr(leftovers, "CHUNK", 1024)
    monkeypatch.setattr(leftovers, "LONG_LINE", 4096)
    long = "var a;" * 3000 + CLAUDE + ";b()" * 3000
    shop.commit({".gitattributes": "* -diff\n*.js binary\n", "dist/app.js": long, "x.png": CLAUDE})
    shop.commit({"dist/app.js": "var a;" * 3000})
    shop.commit({"last.sql": f"--- a/dist/no.js\n+++ b/dist/no.js\n@@ -1 +1 @@\n{CLAUDE}"})
    rows = leftovers.history(library, project(library))["found"]
    assert [(row["file"], row["removed"]) for row in rows] == [
        ("last.sql", False),
        ("dist/app.js", True),
    ]


def test_a_private_key_is_found_by_its_lines(library, shop):  # noqa: F811
    key = save(library, PEM)
    shop.commit({"deploy.pem": PEM + "\n", "account.json": json.dumps({"private_key": PEM})})
    rows = leftovers.history(library, project(library))["found"]
    assert {(row["key"], row["file"]) for row in rows} == {
        (key, "deploy.pem"),
        (key, "account.json"),
    }


def test_a_foreign_repository_runs_nothing(library, shop, tmp_path):  # noqa: F811
    traps = tmp_path / "traps"
    traps.mkdir()

    def run(name):
        text = f"#!/bin/sh\ntouch '{(traps / name).as_posix()}'\ncat\n"
        write(tmp_path / "bin" / name, text).chmod(0o755)
        return (tmp_path / "bin" / name).as_posix()

    lost = shop.git("hash-object", "-w", "--stdin", input=b"only elsewhere\n")
    tree = shop.git("mktree", input=f"100644 blob {lost}\tlost.txt\n".encode())
    partial = shop.git("commit-tree", tree, "-m", "partial")
    shop.commit({".gitattributes": "*.txt diff=evil filter=evil\n", "a.txt": f"{CLAUDE}\n"})
    shop.commit({"a.txt": "gone\n"})
    signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----"
    signed = shop.git("cat-file", "commit", "HEAD").replace("\n\n", f"\n{signature}\n\n", 1)
    signed = shop.git("hash-object", "-t", "commit", "-w", "--stdin", input=signed.encode() + b"\n")
    shop.git("update-ref", "refs/heads/signed", signed)
    commands = ["core.fsmonitor", "core.pager", "pager.log", "core.sshCommand", "core.askPass"]
    commands += ["diff.external", "diff.evil.command", "diff.evil.textconv", "gpg.program"]
    commands += ["filter.evil.clean", "filter.evil.smudge", "core.alternateRefsCommand"]
    config = {name: run(name) for name in commands} | {
        "alias.log": "!" + run("alias.log"),
        "credential.helper": "!" + run("credential.helper"),
        "log.showSignature": "true",
        "log.showRoot": "false",
        "diff.noprefix": "true",
        "color.ui": "always",
        "core.repositoryFormatVersion": "1",
        "extensions.partialClone": "origin",
        "remote.origin.promisor": "true",
        "remote.origin.url": f"ext::sh -c touch% {(traps / 'fetched').as_posix()}",
        "protocol.ext.allow": "always",
    }
    for name, value in config.items():
        shop.git("config", name, value)
    rows = leftovers.history(library, project(library))
    assert rows["complete"] and [(r["file"], r["removed"]) for r in rows["found"]] == [
        ("a.txt", True)
    ]
    # An older commit whose files lie elsewhere: nothing is fetched, and the answer says so.
    shop.git("update-ref", "refs/heads/partial", partial)
    stored = shop.root / ".git/objects" / lost[:2] / lost[2:]
    stored.chmod(0o666)
    stored.unlink()
    rows = leftovers.history(library, project(library))
    assert rows["found"] and not rows["complete"]
    assert not list(traps.iterdir())
    if os.name != "nt":  # the same repository does run them when nobody takes care
        naive = ["git", "-C", str(shop.root), "-c", "log.showRoot=true", "log", "-p", "--all"]
        for option in ("--ext-diff", "--no-ext-diff"):
            subprocess.run([*naive, option], capture_output=True, check=False)
        names = {trap.name for trap in traps.iterdir()}
        assert {"gpg.program", "diff.evil.command", "diff.evil.textconv", "fetched"} <= names


def test_a_worktree_has_the_same_history(library, shop, home):  # noqa: F811
    shop.commit({"a.txt": CLAUDE})
    shop.git("worktree", "add", "-q", "--detach", str(home / "code/copy"))
    write(home / "code/copy/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, home / "code")
    ids = [p["id"] for p in library.projects()]
    assert len(ids) == 2 and all(leftovers.history(library, i)["found"] for i in ids)


def test_no_key_is_in_the_command_line(library, shop, monkeypatch):  # noqa: F811
    shop.commit({"a.txt": CLAUDE})
    seen, real = [], subprocess.Popen

    def popen(command, **options):
        seen.append((command, options))
        return real(command, **options)

    monkeypatch.setattr(leftovers.subprocess, "Popen", popen)
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "evil")
    assert leftovers.history(library, project(library))["found"]
    [(command, options)] = seen
    assert isinstance(command, list) and not options.get("shell") and os.path.isabs(command[0])
    assert CLAUDE not in str(command) + str(options["env"])
    assert "GIT_EXTERNAL_DIFF" not in options["env"]


def test_history_says_when_it_cannot_look(library, shop, home, monkeypatch):  # noqa: F811
    assert leftovers.history(library, project(library))["found"] == []  # no commit yet
    shop.commit({"a.txt": CLAUDE})
    late = leftovers.history(library, project(library), seconds=0)
    assert not late["complete"]
    monkeypatch.setattr(leftovers, "_git", lambda: None)
    with pytest.raises(LibraryError, match="not installed"):
        leftovers.history(library, project(library))
    monkeypatch.undo()
    monkeypatch.setattr(Path, "home", lambda: home)
    (shop.root / ".git/HEAD").write_text("broken")
    with pytest.raises(LibraryError, match="could not read"):
        leftovers.history(library, project(library))
    (shop.root / ".git/HEAD").unlink()
    with pytest.raises(LibraryError, match="no Git history"):
        leftovers.history(library, project(library))


def test_git_is_never_taken_from_the_current_folder(tmp_path, monkeypatch):
    name = "git.exe" if os.name == "nt" else "git"
    planted = write(tmp_path / name, "")
    planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin"]))
    assert leftovers._git() != str(planted) and leftovers._git() != name
    monkeypatch.setenv("PATH", str(tmp_path))
    if leftovers.sys.platform != "darwin":
        assert leftovers._git() == str(planted)


# --- The routes ------------------------------------------------------------------------------------


async def test_only_the_dashboard_may_look(app, browser, home, shop, library):  # noqa: F811
    key = library.key_for_value(CLAUDE)["id"]  # the app has the same data folder
    write(home / ".bash_history", f"export ANTHROPIC_API_KEY={CLAUDE}\n")
    shop.commit({"a.txt": CLAUDE})
    await browser.post("/api/folders", json={"paths": [str(home / "code")]})
    folder = (await browser.get("/api/state")).json()["projects"][0]["id"]
    paths = ("/api/leftovers", f"/api/projects/{folder}/history")
    replies = [await browser.post(path, json={}) for path in paths]
    assert [reply.status_code for reply in replies] == [200, 200]
    assert replies[0].json()["found"][0]["keys"] == [{"id": key, "times": 1}]
    assert replies[1].json()["found"][0]["key"] == key
    for reply in replies:
        assert reply.headers["cache-control"] == "no-store" and CLAUDE not in reply.text
    async with client_for(app) as program:
        program.headers["Authorization"] = "Bearer " + app.state.local_key
        assert [(await program.post(p, json={})).status_code for p in paths] == [401, 401]
    assert (await browser.post("/api/projects/999/history", json={})).status_code == 404
    # The demo reads its own sample folder instead of the home.
    app.state.demo_folder = home / "samples"
    write(app.state.demo_folder / ".zsh_history", f"x {CLAUDE}")
    [row] = (await browser.post("/api/leftovers", json={})).json()["found"]
    assert (row["tool"], row["file"]) == ("Zsh", "~/.zsh_history")
