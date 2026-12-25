"""`quotamesh run`: a real program gets the kept values, and nothing else changes. Made-up keys."""

import json
import os
import signal
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from test_library import write
from test_recognize import CLAUDE, fake
from test_wiring import SITE, connect
from typer.core import TyperGroup

from quotamesh import envfile, launch
from quotamesh.cli import app as cli
from quotamesh.library import Library
from quotamesh.store import Store

GROQ = fake("gsk" + "_", 52)
PEM = "-----BEGIN TEST-----\nabc\ndef\n-----END TEST-----"
SHOW = "import json,os,sys; print(json.dumps(dict(os.environ))); sys.exit(7)"
posix = pytest.mark.skipif(os.name == "nt", reason="Windows has no such signals")


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "data"))
    for name in ("PLACE", "PORT", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    library = Library(Store(tmp_path / "data"))
    with closing(library.store):
        yield library


def keep(library, root: Path, files: dict[str, str]) -> Path:
    """Scan a project, then take its files away: only the encrypted copies remain."""
    for name, text in files.items():
        write(root / name, text)
    (root / ".git").mkdir()
    folders = [row["id"] for row in library.folders()] or [library.add_folder(str(root))["id"]]
    library.scan_folder(folders[0])
    for name in files:
        (root / name).unlink()
    return root


def quotamesh(place: Path, *arguments: str, **variables: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "quotamesh", "run", *arguments],
        cwd=place,
        env=os.environ | variables,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def shown(place: Path, *options: str, **variables: str) -> dict[str, str]:
    done = quotamesh(place, *options, "--", sys.executable, "-c", SHOW, **variables)
    assert (done.returncode, done.stderr) == (7, ""), done.stderr
    return json.loads(done.stdout)  # so nothing else was printed


def test_a_program_gets_every_value_as_it_was_written(library, tmp_path):
    text = (
        f"ANTHROPIC_API_KEY={CLAUDE}\nA_PASSWORD='pa$$w0rd ${{HOME}} $(id) `id` #1'\n"
        f'PLAIN=a$b\nLINES="{PEM}"\nESCAPED="a\\nb"\nLITERAL=\'a\\nb\'\nPATHS="C:\\\\new"\n'
        "EMPTY=\nexport SHARED=é # why\n#OFF=1\n"
    )
    root = keep(library, tmp_path / "shop", {".env": text})
    env = shown(root)
    assert env["ANTHROPIC_API_KEY"] == CLAUDE
    assert env["A_PASSWORD"] == "pa$$w0rd ${HOME} $(id) `id` #1" and env["PLAIN"] == "a$b"
    assert env["LINES"] == PEM and env["ESCAPED"] == "a\nb" and env["LITERAL"] == "a\\nb"
    assert env["PATHS"] == "C:\\new" and env["SHARED"] == "é"
    assert env.get("EMPTY", "") == "" and "OFF" not in env
    assert not (root / ".env").exists()


def test_the_later_file_wins_and_the_shell_wins_over_both(library, tmp_path):
    names = [".env", ".env.development", ".env.local", ".env.development.local"]
    files = {name: f"PLACE={name}\nONLY_{i}=1\n" for i, name in enumerate(names)}
    files[".env"] += f"GROQ_API_KEY={GROQ}\n"
    files |= {".env.production": "PLACE=production\n", ".env.test": "PLACE=test\n"}
    root = keep(library, tmp_path / "shop", files)
    env = shown(root)
    assert env["PLACE"] == ".env.development.local" and env["GROQ_API_KEY"] == GROQ
    assert all(env[f"ONLY_{number}"] == "1" for number in range(4))
    assert shown(root, PLACE="shell")["PLACE"] == "shell"
    assert shown(root, "--override", PLACE="shell")["PLACE"] == ".env.development.local"
    env = shown(root, "--file", ".env.production")
    assert env["PLACE"] == "production" and "GROQ_API_KEY" not in env


def test_a_file_that_is_on_the_disk_wins_over_the_kept_copy(library, tmp_path):
    root = keep(library, tmp_path / "shop", {".env": f"PLACE=kept\nGROQ_API_KEY={GROQ}\n"})
    assert shown(root)["PLACE"] == "kept"  # no file there, so the copy does
    write(root / ".env", "PLACE=changed\n")
    env = shown(root)
    assert env["PLACE"] == "changed" and "GROQ_API_KEY" not in env
    # A file that QuotaMesh has not seen yet counts too, in its usual order.
    write(root / ".env.local", "PLACE=new\n")
    assert shown(root)["PLACE"] == "new"
    assert shown(root, "--file", ".env")["PLACE"] == "changed"
    (root / ".env").unlink()
    env = shown(root, "--file", ".env")
    assert env["PLACE"] == "kept" and env["GROQ_API_KEY"] == GROQ


def test_a_file_that_cannot_be_read_is_named_and_the_copy_used(library, tmp_path):
    root = keep(library, tmp_path / "shop", {".env": f"PLACE=kept\nGROQ_API_KEY={GROQ}\n"})
    write(root / ".env", "PLACE=" + "x" * 70_000)
    done = quotamesh(root, "--", sys.executable, "-c", SHOW)
    assert json.loads(done.stdout)["PLACE"] == "kept"
    assert ".env" in done.stderr and "QuotaMesh used its copy" in done.stderr
    assert GROQ not in done.stderr


@posix
def test_a_link_out_of_the_project_is_not_followed(library, tmp_path):
    root = keep(library, tmp_path / "shop", {".env": f"PLACE=kept\nGROQ_API_KEY={GROQ}\n"})
    write(tmp_path / "elsewhere/.env", "PLACE=outside\n")
    (root / ".env").symlink_to(tmp_path / "elsewhere/.env")
    done = quotamesh(root, "--", sys.executable, "-c", SHOW)
    assert json.loads(done.stdout)["PLACE"] == "kept" and "used its copy" in done.stderr
    write(root / "shared/env", "PLACE=inside\n")
    (root / ".env").unlink()
    (root / ".env").symlink_to(root / "shared/env")
    assert shown(root)["PLACE"] == "inside"


def test_the_nearest_project_and_the_nearest_folder_count(library, tmp_path):
    outer = {".env": f"PLACE=top\nGROQ_API_KEY={GROQ}\n", "web/.env": f"PLACE=web\nK_KEY={GROQ}\n"}
    root = keep(library, tmp_path / "shop", outer)
    inner = keep(library, root / "vendored", {".env": f"PLACE=inner\nGROQ_API_KEY={GROQ}\n"})
    (root / "web/src").mkdir()
    (root / "docs").mkdir()
    for place, expected in (
        (root, "top"),
        (root / "docs", "top"),
        (root / "web/src", "web"),
        (inner, "inner"),
    ):
        assert shown(place)["PLACE"] == expected
        assert shown(tmp_path, "--folder", str(place))["PLACE"] == expected
    assert shown(root, "--file", "web/.env")["PLACE"] == "web"


def test_a_connected_project_still_calls_through_quotamesh(library, tmp_path):
    library.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    write(tmp_path / "shop/.env", f"# mine\nANTHROPIC_API_KEY={CLAUDE}\nPORT=1\n")
    library.scan_folder(library.add_folder(str(tmp_path / "shop"))["id"])
    identifier = library.projects()[0]["id"]
    library.update_project(identifier, {"owner": "Mine"})
    connect(library, identifier)
    env = shown(tmp_path / "shop")
    assert env["ANTHROPIC_API_KEY"] == library.project_token(identifier) and env["PORT"] == "1"
    assert env["ANTHROPIC_BASE_URL"] == f"{SITE}/px/anthropic"
    write(tmp_path / "shop/.env", "ANTHROPIC_API_KEY=changed-by-hand-1234\nPORT=2\n")
    library.scan_folder(library.folders()[0]["id"])
    env = shown(tmp_path / "shop")
    assert env["ANTHROPIC_API_KEY"] == "changed-by-hand-1234" and "ANTHROPIC_BASE_URL" not in env


def test_errors_are_short_and_name_no_value(library, tmp_path):
    root = keep(library, tmp_path / "shop", {"api/.env": f"GROQ_API_KEY={GROQ}\n"})
    write(tmp_path / "plain/app.py", f'KEY = "{GROQ}"\n')
    (tmp_path / "plain/.git").mkdir()
    library.scan_folder(library.add_folder(str(tmp_path / "plain"))["id"])
    for place, arguments, code, text in (
        (tmp_path, ["x"], 1, "does not know this project"),
        (tmp_path / "plain", ["x"], 1, "no copy of a .env file of plain"),
        (root, ["x"], 1, "It has api/.env."),
        (root / "api", ["--file", ".env.test", "x"], 1, "no copy of .env.test"),
        (root / "api", ["--", "no-such-program", GROQ], 127, "no-such-program was not found."),
        (root / "api", [], 2, "Missing argument"),
    ):
        done = quotamesh(place, *arguments)
        assert done.returncode == code and text in done.stderr, done.stderr
        assert done.stdout == "" and GROQ not in done.stderr and "Traceback" not in done.stderr


def test_before_the_first_start_nothing_is_created(tmp_path):
    done = quotamesh(tmp_path, "x", QUOTAMESH_DATA_DIR=str(tmp_path / "absent"))
    assert done.returncode == 1 and "quotamesh scan" in done.stderr
    assert not (tmp_path / "absent").exists()


def test_it_works_while_the_app_is_writing(library, tmp_path):
    root = keep(library, tmp_path / "shop", {".env": f"PLACE=here\nGROQ_API_KEY={GROQ}\n"})
    with library.store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO settings(key,value) VALUES('busy','1')")
        assert shown(root)["PLACE"] == "here"


def test_options_of_the_program_stay_with_the_program(library, tmp_path):
    root = keep(library, tmp_path / "shop", {".env": f"GROQ_API_KEY={GROQ}\n"})
    program = [sys.executable, "-c", "import sys; print(sys.argv[1:])"]
    done = quotamesh(root, "--", *program, "--file", "a b", "--", "--help", "$HOME", "*")
    assert done.stdout.strip() == "['--file', 'a b', '--', '--help', '$HOME', '*']"
    assert quotamesh(root, *program, "--help").stdout.strip() == "['--help']"


@posix
@pytest.mark.parametrize("sent", ["SIGINT", "SIGTERM"])
def test_signals_reach_the_program(library, tmp_path, sent):
    root = keep(library, tmp_path / "shop", {".env": f"GROQ_API_KEY={GROQ}\n"})
    program = (
        "import signal,sys,time\n"
        f"signal.signal(signal.{sent}, lambda *_: sys.exit(41))\n"
        "print('ready', flush=True)\ntime.sleep(30)\n"
    )
    command = [sys.executable, "-m", "quotamesh", "run", "--", sys.executable, "-c", program]
    with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout.readline() == "ready\n"
        process.send_signal(getattr(signal, sent))
        assert process.wait(10) == 41


@posix
def test_a_closed_pipe_ends_the_program_as_usual(library, tmp_path):
    root = keep(library, tmp_path / "shop", {".env": f"GROQ_API_KEY={GROQ}\n"})
    command = [sys.executable, "-m", "quotamesh", "run", "--", "yes"]
    with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE) as process:
        assert process.stdout.readline() == b"y\n"
        process.stdout.close()
        assert process.wait(10) == -signal.SIGPIPE


def test_waiting_for_a_program_as_windows_needs_it():
    before = signal.getsignal(signal.SIGINT)
    try:
        assert launch.wait_for([sys.executable, "-c", "raise SystemExit(7)"], dict(os.environ)) == 7
        assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN  # Ctrl+C is for the program
        with pytest.raises(FileNotFoundError):
            launch.wait_for(["no-such-program"], dict(os.environ))
    finally:
        signal.signal(signal.SIGINT, before)


def test_scripts_like_npm_are_found_and_large_exit_codes_fit(monkeypatch):
    started = []
    monkeypatch.setattr(launch.shutil, "which", lambda name, path: f"{path}/{name}.cmd")
    monkeypatch.setattr(launch.signal, "signal", lambda *_: None)
    monkeypatch.setattr(
        launch.subprocess,
        "run",
        lambda command, env, check: (
            started.append(command) or subprocess.CompletedProcess(command, code)
        ),
    )
    for code, expected in ((0, 0), (1, 1), (0xC000013A, 0xC000013A - 2**32)):  # Ctrl+C
        assert launch.wait_for(["npm", "run", "dev"], {"PATH": "/tools"}) == expected
    assert started[0] == ["/tools/npm.cmd", "run", "dev"]


def test_windows_leaves_the_arguments_of_the_program_alone(monkeypatch):
    seen = {}
    monkeypatch.setattr(TyperGroup, "main", lambda self, *_, **options: seen.update(options))
    for command, expands in (("run", False), ("scan", True)):
        monkeypatch.setattr(sys, "argv", ["quotamesh", command, "*"])
        cli()
        assert seen["windows_expand_args"] is expands


def test_reading_a_file_for_saving_keeps_the_written_escapes():
    text = 'A="x\\ny"\n'
    assert envfile.parse_env(text).entries["A"].value.reveal() == "x\\ny"
    assert envfile.loaded(text) == {"A": "x\ny"}
