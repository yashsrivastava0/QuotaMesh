"""`quotamesh check`: what would leak or fail, in a folder or in the next commit. Made-up keys."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_recognize import CLAUDE, GOOGLE, HEX, OPENAI, fake
from typer.testing import CliRunner

from quotamesh.cli import app as cli

GROQ = fake("gsk" + "_", 52)
REMOTE = "postgresql://app:Tr0ub4dor@db.example.com:5432/main"
VALUES = [CLAUDE, OPENAI, GOOGLE, GROQ, "Tr0ub4dor"]
posix = pytest.mark.skipif(os.name == "nt", reason="uses shell scripts")


@pytest.fixture(autouse=True)
def own_settings(tmp_path, monkeypatch):
    """Neither this computer's Git settings nor its variables decide a test."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "absent"))
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "STRIPE_KEY", "PORT", "SENTRY_DSN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (("user.name", "Test"), ("user.email", "test@example.com")):
        subprocess.run(["git", "config", "--global", name, value], check=True)
    yield
    assert not (tmp_path / "absent").exists()  # nothing is saved and no vault is made


def git(folder: Path, *command: str) -> str:
    done = subprocess.run(["git", *command], cwd=folder, check=True, capture_output=True, text=True)
    return done.stdout


def write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8", newline="")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    git(root, "init", "-q")
    return root


def check(folder: Path, *options: str) -> tuple[int, list[str]]:
    result = CliRunner().invoke(cli, ["check", str(folder), *options])
    assert isinstance(result.exception, SystemExit | None), result.exception
    assert not [value for value in VALUES if value in result.output]
    return result.exit_code, result.output.splitlines()


def starts(lines: list[str]) -> list[str]:
    """``file:line`` or ``file`` of every line but the last one, which counts them."""
    return [line.split(": ")[0] for line in lines[:-1]]


# --- A folder -------------------------------------------------------------------------------------


def test_a_folder_is_reported_with_file_and_line_and_without_values(repo):
    write(repo, ".env", f"ANTHROPIC_API_KEY={CLAUDE}\nOPENAI_API_KEY=your-key-here\n")
    git(repo, "add", ".env")
    write(repo, "web/.env.local", f"OPENAI_API_KEY={OPENAI}\n")
    write(repo, ".env.example", "ANTHROPIC_API_KEY=\n\nSTRIPE_KEY=\nPORT=3000\n")
    write(repo, "src/app.py", f'import x\n\nclient = Groq(api_key="{GROQ}")\n')
    code, lines = check(repo)
    assert code == 1 and lines[-1] == "5 problems."
    assert starts(lines) == [
        ".env",
        ".env:2",
        ".env.example:3",
        "src/app.py:3",
        "web/.env.local",
        ".env.example:4",
    ]
    assert "is in Git" in lines[0] and "OPENAI_API_KEY" in lines[1]
    assert "STRIPE_KEY is missing in .env" in lines[2] and "Groq" in lines[3]
    assert "git add" in lines[4] and "Hint" in lines[5] and "PORT" in lines[5]


def test_a_project_in_order_passes_and_hints_do_not_count(repo):
    write(repo, ".gitignore", ".env*\n!.env.example\n")
    write(repo, ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    write(repo, ".env.example", "ANTHROPIC_API_KEY=sk-ant-...\nDATABASE_URL=postgres://a:b@db/x\n")
    write(repo, "docker-compose.yml", "x:\n  DATABASE_URL: postgres://app:app@db:5432/x\n")
    write(repo, "src/map.js", f'const stripe = "{fake("pk" + "_live_", 40)}"\n')
    write(repo, "src/app.py", 'import os\nos.environ["SENTRY_DSN"]\n')
    code, lines = check(repo)
    assert code == 0 and lines[-1] == "No problems."
    assert starts(lines) == [".env.example:2"] and "Hint" in lines[0]
    code, lines = check(repo, "--code")
    assert code == 0 and "src/app.py:2: Hint: The code reads SENTRY_DSN" in lines[1]


def test_variables_that_the_shell_sets_are_not_missing(repo, monkeypatch):
    write(repo, ".env.example", "STRIPE_KEY=\n")
    assert check(repo)[0] == 1
    monkeypatch.setenv("STRIPE_KEY", "set")
    assert check(repo) == (0, ["No problems."])


def test_ignore_rules_of_the_whole_computer_count_too(repo, tmp_path):
    write(repo, ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    assert check(repo)[0] == 1
    write(tmp_path, "home/ignore", ".env\n")
    git(repo, "config", "--global", "core.excludesFile", str(tmp_path / "home/ignore"))
    assert check(repo)[0] == 0


def test_a_file_that_is_only_left_in_git_is_named(repo):
    write(repo, "api/.env", "PORT=1\n")
    git(repo, "add", ".")
    (repo / "api/.env").unlink()
    code, lines = check(repo)
    assert code == 1 and starts(lines) == ["api/.env"]


@posix
def test_a_link_to_a_file_holds_no_keys_itself(repo):
    write(repo, ".gitignore", "/.env\n")
    write(repo, ".env", f"A_KEY={CLAUDE}\n")
    (repo / "web").mkdir()
    (repo / "web/.env").symlink_to("../.env")
    git(repo, "add", ".")
    assert check(repo) == (0, ["No problems."]) and check(repo, "--staged") == (0, [])


def test_a_folder_without_git_has_no_files_to_share(tmp_path):
    write(tmp_path, "app/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    write(tmp_path, "app/docker-compose.yml", f"x:\n  GROQ_API_KEY: {GROQ}\n")
    assert check(tmp_path / "app") == (0, ["No problems."])


def test_what_cannot_be_looked_at_gives_two(tmp_path, monkeypatch):
    assert check(tmp_path / "nowhere") == (2, ["This folder cannot be read."])
    assert check(tmp_path / "nowhere", "--staged") == (2, ["This folder cannot be read."])
    assert check(tmp_path, "--staged")[0] == 2
    assert check(tmp_path, "--staged", "--code")[0] == 2
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert check(tmp_path)[0] == 2
    monkeypatch.setenv("PATH", "")
    assert check(tmp_path, "--staged") == (2, ["Git was not found on this computer."])


# --- The next commit ------------------------------------------------------------------------------


def test_private_keys_webhooks_and_bot_tokens_stop_a_commit(repo):
    body = "\n".join(fake("MIIEvQIBADANBg", 64) for _ in range(4))
    pem = f"-----BEGIN PRIVATE KEY-----\n{body}\n-----END PRIVATE KEY-----"
    write(repo, "certs.py", f'KEY = """{pem}"""\n')
    slack = "https://hooks.slack.com/services/T0ABC123/B0DEF456/" + fake("", 24)
    discord = "https://discord.com/api/webhooks/112233445566778899/" + fake("", 60)
    telegram = "123456789:AAH" + fake("", 32)
    write(repo, "notify.js", f"send('{slack}')\nsend('{discord}')\nbot('{telegram}')\n")
    git(repo, "add", ".")
    code, lines = check(repo, "--staged")
    assert code == 1 and starts(lines) == [
        "certs.py:1",
        "notify.js:1",
        "notify.js:2",
        "notify.js:3",
    ]
    names = [line.rsplit("(", 1)[1].rstrip(").") for line in lines[:-1]]
    assert names == ["Private key", "Slack", "Discord webhook", "Telegram"]
    assert body.split("\n")[0] not in "".join(lines) and slack not in "".join(lines)


def test_an_apple_key_file_is_reported_once(repo):
    body = "\n".join(fake("MIGTAgEAMBMG", 64) for _ in range(3))
    write(
        repo,
        "AuthKey_ABC123DEFG.p8",
        f"-----BEGIN PRIVATE KEY-----\n{body}\n-----END PRIVATE KEY-----\n",
    )
    git(repo, "add", ".")
    code, lines = check(repo, "--staged")
    assert code == 1 and len(lines) == 2 and lines[-1] == "1 problem."


def test_only_what_is_staged_counts_not_the_working_copy(repo):
    write(repo, "a.py", f'KEY = "{GROQ}"\n')
    write(repo, "b.py", "KEY = None\n")
    git(repo, "add", ".")
    write(repo, "a.py", "KEY = None\n")
    write(repo, "b.py", f'KEY = "{CLAUDE}"\n')
    write(repo, "c.py", f'KEY = "{CLAUDE}"\n')
    code, lines = check(repo, "--staged")
    assert code == 1 and lines == ["a.py:1: A real key is written here (Groq).", "1 problem."]
    git(repo, "add", "a.py")
    assert check(repo, "--staged") == (0, [])  # a hook without news is silent


def test_a_partly_staged_file_is_read_as_the_commit_will_have_it(repo):
    write(repo, "a.py", "one = 1\ntwo = 2\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first")
    write(repo, "a.py", "one = 1\nmiddle = 0\ntwo = 2\n")
    git(repo, "add", ".")
    write(repo, "a.py", f'one = "{GROQ}"\nmiddle = 0\ntwo = 2\n')
    assert check(repo, "--staged") == (0, [])
    git(repo, "add", ".")
    write(repo, "a.py", "\n\n\n" + (repo / "a.py").read_text(encoding="utf-8"))
    code, lines = check(repo, "--staged")
    assert code == 1 and starts(lines) == ["a.py:1"]


@pytest.mark.parametrize(
    "name,text,expected",
    [
        (".env", "PORT=3000\n", ".env"),
        ("apps/web/.env.local", f"A_KEY={CLAUDE}\n", "apps/web/.env.local"),
        (".dev.vars", "A=1\n", ".dev.vars"),
        ("notes on keys.md", f"The key is {CLAUDE}.\n", "notes on keys.md:1"),
        ("compose.yml", f"x:\n  DATABASE_URL: {REMOTE}\n", "compose.yml:2"),
        ("settings.json", f'{{\n"SerperApiKey": "{fake("", 40, HEX)}"}}\n', "settings.json:2"),
        (".env.example", f"A=\nANTHROPIC_API_KEY={CLAUDE}\n", ".env.example:2"),
        ("tests/.env", f"A=1\nANTHROPIC_API_KEY={CLAUDE}\n", "tests/.env:2"),
        (".envrc", f"use flake\nexport GROQ_API_KEY={GROQ}\n", ".envrc:2"),
        # Placeholders, defaults, public values, and files that are meant to be shared
        (".env.example", "A_KEY=your-key\nJWT_SECRET=use-a-long-random-string\n", None),
        ("tests/.env", "A_KEY=not-real\n", None),
        (".envrc", "use flake\n", None),
        ("compose.yml", "x:\n  DATABASE_URL: postgres://app:app@db:5432/x\n", None),
        ("pay.js", f'const key = "{fake("pk" + "_live_", 40)}"\n', None),
        ("ids.yml", "x:\n  VERCEL_PROJECT_ID: prj_123\n", None),
        ("fire.js", f'const c = {{apiKey: "{GOOGLE}", messagingSenderId: "1"}}\n', None),
        ("re.py", "re_escape_misc_dash_sequences = 1\n", None),
    ],
)
def test_what_a_commit_may_hold(repo, name, text, expected):
    write(repo, name, text)
    git(repo, "add", ".")
    code, lines = check(repo, "--staged")
    assert (code, starts(lines)) == ((1, [expected]) if expected else (0, []))


def test_taking_a_file_out_of_git_is_no_problem(repo):
    write(repo, ".env", f"A_KEY={CLAUDE}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first")
    git(repo, "rm", "-q", "--cached", ".env")
    assert check(repo, "--staged") == (0, [])
    git(repo, "reset", "-q", "--hard")
    git(repo, "mv", ".env", ".env.local")
    assert starts(check(repo, "--staged")[1]) == [".env.local"]


def test_large_binary_and_linked_files_are_passed_over(repo):
    (repo / "a.bin").write_bytes(b"\0" + GROQ.encode())
    write(repo, "big.txt", "x" * 1_100_000 + f" {GROQ}\n")
    write(repo, "ok.txt", "fine\n")
    git(repo, "add", ".")
    blob = git(repo, "rev-parse", ":ok.txt").strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},.env")
    assert check(repo, "--staged") == (0, [])


@posix
def test_a_repository_cannot_make_the_check_start_a_program(repo, tmp_path):
    """Git runs what a repository's own settings name, so a copied folder could run anything."""
    marks = tmp_path / "ran"
    marks.mkdir()

    def script(name: str, place: Path | None = None) -> str:
        file = place or tmp_path / f"{name}.sh"
        file.parent.mkdir(exist_ok=True)
        file.write_text(f'#!/bin/sh\ntouch "{marks}/{name}"\ncat "$1" 2>/dev/null\n', newline="")
        file.chmod(0o755)
        return str(file)

    write(repo, ".gitattributes", "*.py diff=evil filter=evil\n")
    write(repo, "a.py", "one = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first")
    write(repo, "a.py", f'one = "{GROQ}"\n')
    git(repo, "add", ".")
    write(repo, "a.py", "one = 3\n")
    write(repo, ".env", "A=1\n")
    script("git", repo / "git")
    for hook in ("post-index-change", "pre-commit", "query-watchman"):
        script("hook", repo / "hooks" / hook)
    for name in ("core.fsmonitor", "core.pager", "pager.diff", "diff.external"):
        git(repo, "config", name, script(name))
    for name in ("diff.evil.command", "diff.evil.textconv", "filter.evil.clean"):
        git(repo, "config", name, script(name))
    git(repo, "config", "core.hooksPath", str(repo / "hooks"))

    assert starts(check(repo, "--staged")[1]) == ["a.py:1"]
    assert ".env" in starts(check(repo)[1])
    environment = os.environ | {"PATH": f".{os.pathsep}{os.environ['PATH']}"}
    command = [sys.executable, "-m", "quotamesh", "check", "--staged"]
    assert subprocess.run(command, cwd=repo, env=environment, check=False).returncode == 1
    # A file that is not here would be fetched, by a program that the address names.
    for name, value in (
        ("core.repositoryformatversion", "1"),
        ("extensions.partialClone", "origin"),
        ("remote.origin.promisor", "true"),
        ("remote.origin.url", f"ext::touch {marks}/ext"),
        ("protocol.ext.allow", "always"),
    ):
        git(repo, "-c", "core.fsmonitor=false", "config", name, value)
    blob = git(repo, "-c", "core.fsmonitor=false", "rev-parse", ":a.py").strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    assert check(repo, "--staged") == (2, ["Git could not read what is staged here."])
    assert list(marks.iterdir()) == []

    subprocess.run(["git", "status"], cwd=repo, capture_output=True, check=False)
    assert (marks / "core.fsmonitor").exists()  # the trap itself works


@posix
def test_the_hook_sees_the_commit_that_is_being_made(repo):
    """``git commit -a`` and ``git commit <file>`` use an index of their own."""
    hook = repo / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m quotamesh check --staged\n', newline="")
    hook.chmod(0o755)

    def commit(*options: str) -> tuple[int, str]:
        command = ["git", "commit", "-qm", "x", *options]
        done = subprocess.run(command, cwd=repo, capture_output=True, text=True, check=False)
        return done.returncode, done.stdout + done.stderr

    write(repo, "a.py", "one = 1\n")
    git(repo, "add", ".")
    assert commit() == (0, "")
    write(repo, "a.py", f'one = "{GROQ}"\n')
    for options in (["-a"], ["a.py"]):
        code, text = commit(*options)
        assert code == 1 and "a.py:1: A real key" in text and GROQ not in text
