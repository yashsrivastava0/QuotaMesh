"""The three hooks of Claude Code and Codex: notes, plans and commits. Made-up keys only."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import agent_world
import pytest
from agent_world import ANOTHER_OPENAI, git, write
from test_recognize import OPENAI

from quotamesh import hooks

world = agent_world.world


def hook(world, event: str, data: dict | str) -> str:
    text = data if isinstance(data, str) else json.dumps({"cwd": str(world.shop), **data})
    result = world.run("hook", event, input=text)
    assert result.exit_code == 0
    return result.stdout


def context(output: str) -> dict:
    return json.loads(output)["hookSpecificOutput"]


def bash(command: str, **more) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": command}, **more}


def plan(text: str) -> dict:
    return {"tool_name": "ExitPlanMode", "tool_input": {"plan": text, "planFilePath": "/p.md"}}


# --- At the start of a session -------------------------------------------------------------


def test_a_session_hears_only_about_what_is_missing_or_broken(world):
    note = hook(world, "session-start", {"source": "startup"})
    assert note.startswith("QuotaMesh: this project is not ready to run.")
    assert "Can be filled now:" in note and "Missing: RESEND_API_KEY." in note
    assert len(note) < 600 and "keys --check --json" in note
    assert (world.shop / ".env").read_text() == "APP_NAME=shop\n"
    assert [f["path"] for f in world.library().folders()] == [str(world.old)]  # nothing added

    write(world.shop / ".env.example", "PORT=3000\n")
    write(world.shop / "server.js", "")
    write(world.shop / ".env", "PORT=3000\n")
    assert hook(world, "session-start", {}) == ""


def test_a_session_hears_about_a_key_that_stopped_working(world):
    write(world.shop / ".env.example", "")
    write(world.shop / "server.js", "")
    write(world.shop / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    library = world.library()
    key = library.key_for_value(OPENAI)
    library.set_state(key["id"], key["digest"], "rejected", "auth")
    assert "Broken: OPENAI_API_KEY (rejected)." in hook(world, "session-start", {})


def test_the_home_folder_and_a_plain_folder_say_nothing(world):
    write(world.work / "not-git/app/.env.example", "OPENAI_API_KEY=\n")
    for folder in (world.home, world.work / "not-git"):
        assert hook(world, "session-start", {"cwd": str(folder)}) == ""


def test_before_anything_is_saved_no_hook_says_or_creates_anything(world, monkeypatch, tmp_path):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "absent"))
    write(world.shop / "leak.py", f'key = "{OPENAI}"\n')
    assert hook(world, "session-start", {}) == ""
    assert hook(world, "plan", plan("Use OpenAI")) == ""
    assert hook(world, "commit", bash("git add . && git commit -m x")) == ""
    assert not (tmp_path / "absent").exists()


# --- A plan --------------------------------------------------------------------------------


def test_a_plan_learns_which_keys_are_there(world):
    text = "## Plan\n1. Claude for summaries, openai for vectors.\n2. Email with Resend."
    said = context(hook(world, "plan", plan(text)))
    assert said["hookEventName"] == "PreToolUse"
    lines = said["additionalContext"]
    assert 'Claude: a working key is saved ("Claude").' in lines
    assert "OpenAI: a working key is saved" in lines
    assert "Resend: no saved key." in lines and "add RESEND_API_KEY" in lines
    assert "https://resend.com/api-keys" in lines and OPENAI not in lines


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Render the page and resend the request.", []),
        ("We render and notion of linear time; segment the data.", []),
        ("Send it with Resend. Track work in Linear.", ["Resend", "Linear"]),
        ("Render the chart, then make a line of it.", []),
        ("Update CLAUDE.md in Claude Code, run GitHub Actions and push to GitHub.", []),
        ("Call the GitHub API, then deploy to Vercel with a Vercel token.", ["GitHub", "Vercel"]),
        ("pip install openai, then use OpenRouter and Hugging Face.", None),
    ],
)
def test_names_that_are_ordinary_words_count_only_as_written(text, names):
    found = [service.name for service in hooks.mentioned(text)]
    assert found == (["OpenAI", "OpenRouter", "Hugging Face"] if names is None else names)


def test_codex_plans_are_read_once(world):
    steps = [{"step": "call Claude", "status": "in_progress"}]
    data = {"tool_name": "update_plan", "tool_input": {"plan": steps}}
    assert (
        "Claude: a working key is saved" in context(hook(world, "plan", data))["additionalContext"]
    )
    steps = [{"step": "call Claude", "status": "completed"}]
    assert hook(world, "plan", {**data, "tool_input": {"plan": steps}}) == ""
    assert hook(world, "plan", plan("Refactor the parser.")) == ""


# --- A commit ------------------------------------------------------------------------------


def looked_at(command: str) -> list[tuple]:
    return [
        (look.folder.as_posix(), look.flags, look.paths)
        for look in hooks.checks(command, Path("/p"))
    ]


STAGED = ("/p", None, ())
ALL = ("--modified", "--others", "--exclude-standard")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("git commit -m x", [STAGED]),
        ("git -C x commit -m y", [("/p/x", None, ())]),
        ("cd sub && git commit", [("/p/sub", None, ())]),
        ("git add . && git commit -m 'a && b'", [STAGED, ("/p", ALL, (".",))]),
        ("git add -A; git commit -qm x", [STAGED, ("/p", ALL, (":/",))]),
        ("git add -u\ngit commit -m x", [STAGED, ("/p", ("--modified",), (":/",))]),
        ("git commit -am 'msg'", [STAGED, ("/p", ("--modified",), (":/",))]),
        ("git commit --all --message x", [STAGED, ("/p", ("--modified",), (":/",))]),
        ("git commit -m x -- a.py", [STAGED, ("/p", ("--modified",), ("a.py",))]),
        ("git add -f .env && git commit", [STAGED, ("/p", ("--modified", "--others"), (".env",))]),
        ('git add "$FILE" && git commit', [STAGED, ("/p", ALL, (":/",))]),
        ("FOO=1 env git -c a.b=c commit", [STAGED]),
        ("bash -lc 'git commit -m x'", [STAGED]),
        ('git commit -m "$(cat <<\'EOF\'\nsay "hi"\nit\'s done\nEOF\n)"', [STAGED]),
        ("timeout 60 git commit -m x", [STAGED]),
        ("timeout -k 5 --signal TERM 2m git commit -m x", [STAGED]),
        ("nice -n 10 timeout --kill-after=5 60 git commit", [STAGED]),
        ("git ls-files -m | xargs git add && git commit", [STAGED, ("/p", ALL, (":/",))]),
        ("cat f | xargs -n 1 -I {} git add -- {} && git commit", [STAGED, ("/p", ALL, (":/",))]),
        (
            "find . -name '*.py' -print0 | xargs -0 git add -f; git commit",
            [STAGED, ("/p", ALL, (":/",))],
        ),
        ("echo a | xargs echo git commit", []),
        ("git status 2>&1 | grep commit", []),
        ("git log --grep commit", []),
        ("echo git commit", []),
        ("git add .", []),
    ],
)
def test_which_commands_make_a_commit(command, expected):
    assert looked_at(command) == expected


def reason(output: str) -> str:
    said = context(output)
    assert said["permissionDecision"] == "deny"
    assert OPENAI not in output and OPENAI[10:30] not in output
    return said["permissionDecisionReason"]


def test_a_commit_with_a_key_is_stopped(world):
    write(world.shop / "app.py", f'x = 1\nkey = "{OPENAI}"\n')
    assert hook(world, "commit", bash("git commit -m x")) == ""  # nothing is staged yet
    said = reason(hook(world, "commit", bash("git add . && git commit -m x")))
    assert "- app.py:2: A real key is written here (OpenAI)." in said
    git(world.shop, "add", "app.py")
    assert "app.py:2" in reason(hook(world, "commit", bash("git commit -m x")))
    elsewhere = bash(f"git -C {world.shop} commit -m x", cwd=str(world.home))
    assert "app.py:2" in reason(hook(world, "commit", elsewhere))


def test_an_env_file_is_kept_out_and_ignored_files_are_no_problem(world):
    write(world.shop / "app.py", "x = 1\n")
    said = reason(hook(world, "commit", bash("git add -A && git commit -m x")))
    assert "- .env: This command would put this file into Git. Add it to .gitignore" in said
    write(world.shop / ".gitignore", ".env\n")
    assert hook(world, "commit", bash("git add -A && git commit -m x")) == ""
    assert ".env" in reason(hook(world, "commit", bash("git add -f .env && git commit -m x")))
    assert hook(world, "commit", bash("git add app.py && git commit -m x")) == ""


def commit_file(world, name: str, text: str) -> None:
    write(world.shop / name, text)
    git(world.shop, "add", "-f", name)
    git(world.shop, "commit", "-qm", "start")


@pytest.mark.parametrize("name", [".env", ".env.production", "config/.env"])
@pytest.mark.parametrize(
    "held",
    [
        "APP_NAME=shop\nAPI_URL=https://api.example.com\n",
        f"APP_NAME=shop\nOPENAI_API_KEY={OPENAI}\n",
    ],
)
def test_a_change_without_a_secret_to_an_env_file_in_git_is_no_problem(world, name, held):
    commit_file(world, name, held)
    changed = held.replace("APP_NAME=shop", "APP_NAME=shop\nLOG_LEVEL=debug")
    write(world.shop / name, changed)
    assert hook(world, "commit", bash("git commit -am x")) == ""
    assert hook(world, "commit", bash(f"git add -f {name} && git commit -m x")) == ""
    git(world.shop, "add", "-f", name)
    assert hook(world, "commit", bash("git commit -m x")) == ""
    # ``quotamesh check`` still says that the file is in Git.
    assert world.run("check", "--staged").exit_code == 1


@pytest.mark.parametrize(
    "line",
    [f"OPENAI_API_KEY={OPENAI}", "ADMIN_PASSWORD=Xk9-pLq2-vB7n", "# OLD_KEY=" + OPENAI],
)
def test_a_new_secret_in_an_env_file_in_git_is_stopped(world, line):
    commit_file(world, ".env.shared", "APP_NAME=shop\n")
    write(world.shop / ".env.shared", f"APP_NAME=shop\n{line}\n")
    for command in ("git commit -am x", "git add .env.shared && git commit -m x"):
        said = reason(hook(world, "commit", bash(command)))
        assert "- .env.shared:2: " in said and "git rm --cached" not in said
        assert "Xk9-pLq2" not in said
    git(world.shop, "add", "-f", ".env.shared")
    said = reason(hook(world, "commit", bash("git commit -m x")))
    assert "- .env.shared:2: " in said and "git rm --cached" not in said


def test_a_code_file_in_git_that_holds_a_key_can_still_be_changed(world):
    commit_file(world, "app.py", f'key = "{OPENAI}"\n')
    write(world.shop / "app.py", f'key = "{OPENAI}"\nx = 1\n')
    assert hook(world, "commit", bash("git commit -am x")) == ""
    write(world.shop / "app.py", f'key = "{OPENAI}"\nother = "{ANOTHER_OPENAI}"\n')
    said = reason(hook(world, "commit", bash("git commit -am x")))
    assert "- app.py:2: " in said and "app.py:1" not in said


def test_commit_all_looks_at_changed_files(world):
    write(world.shop / "app.py", "x = 1\n")
    git(world.shop, "add", "app.py")
    git(world.shop, "commit", "-qm", "start")
    write(world.shop / "app.py", f'key = "{OPENAI}"\n')
    assert hook(world, "commit", bash("git commit -m x")) == ""
    assert "app.py:1" in reason(hook(world, "commit", bash("git commit -am x")))
    codex = {"tool_name": "Bash", "tool_input": {"command": ["bash", "-lc", "git commit -am x"]}}
    assert "app.py:1" in reason(hook(world, "commit", codex))


@pytest.mark.parametrize(
    "data",
    [
        "",
        "not json",
        "[1]",
        '{"tool_input": "text"}',
        '{"tool_name": "Bash", "tool_input": {"command": 5}}',
        '{"cwd": "/nowhere/at/all", "tool_input": {"command": "git commit"}}',
        '{"cwd": 7, "tool_input": {"plan": "OpenAI", "command": "git commit"}}',
        '{"tool_name": "apply_patch", "tool_input": {"command": "git commit"}}',
    ],
)
def test_a_hook_never_fails_and_says_nothing_when_unsure(world, data):
    for event in ("session-start", "plan", "commit"):
        output = hook(world, event, data)
        assert output == "" or event == "session-start"


def test_a_broken_database_keeps_the_hooks_quiet(world, tmp_path, monkeypatch):
    # A folder of its own: Windows does not let the sample world's open database be replaced.
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "quotamesh.db").write_bytes(b"not a database")
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(broken))
    for event, data in (("session-start", {}), ("plan", plan("Use OpenAI"))):
        assert hook(world, event, data) == ""
    assert hook(world, "made-up", {}) == "" and hook(world, "", {}) == ""


def test_the_module_answers_a_hook_quickly_and_from_any_folder(world):
    """As the agents call it: its own process, and files in the project that shadow Python's."""
    write(world.shop / "secrets.py", "raise SystemExit('a file of the project ran')\n")
    write(world.shop / "quotamesh/__init__.py", "raise SystemExit('a file of the project ran')\n")
    write(world.shop / "app.py", f'key = "{OPENAI}"\n')
    code = (
        "import io, sys\n"
        "sys.argv = ['quotamesh', 'hook', 'commit']\n"
        "sys.stdin = io.TextIOWrapper(io.BytesIO(b'{}'))\n"
        "import runpy; runpy.run_module('quotamesh', run_name='__main__')\n"
        "print(sorted({'typer', 'rich', 'cryptography', 'sqlite3'} & set(sys.modules)))\n"
    )
    light = subprocess.run(
        [sys.executable, "-P", "-c", code], capture_output=True, text=True, check=True
    )
    assert light.stdout.strip() == "[]"
    result = subprocess.run(
        [sys.executable, "-P", "-m", "quotamesh", "hook", "commit"],
        input=json.dumps({"cwd": str(world.shop), **bash("git add . && git commit -m x")}),
        cwd=world.shop,
        env=os.environ | {"PYTHONPATH": str(Path(hooks.__file__).parents[1])},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.returncode == 0 and "app.py:1" in reason(result.stdout)
