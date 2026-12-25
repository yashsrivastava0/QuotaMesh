"""Files and folders that are not as expected: one of them never ends a scan. Synthetic keys only."""

from __future__ import annotations

import os
import shutil
import sys
import threading

import pytest
from test_library import SERPER, by_service, write
from test_recognize import OPENAI, fake

from quotamesh import care, checkup, envwrite, wiring
from quotamesh.envfile import EnvFileError
from quotamesh.library import Library
from quotamesh.monitor import FileWatch
from quotamesh.scan import read_pasted
from quotamesh.store import Store

STRIPE = fake("sk" + "_live_", 24)
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux allows such names")
posix = pytest.mark.skipif(os.name == "nt", reason="Windows has no named pipes in folders")


@pytest.fixture
def library(tmp_path):
    return Library(Store(tmp_path / "data"))


@pytest.fixture
def code(tmp_path, library):
    """A folder with one good project, and its number."""
    write(tmp_path / "code/good/.env", f"SERPER_API_KEY={SERPER}\n")
    (tmp_path / "code").chmod(0o755)
    return tmp_path / "code", library.add_folder(str(tmp_path / "code"))["id"]


def unread(library):
    return {row["file"]: row["why"] for row in library.folders()[0]["unread"]}


def places(library, service):
    return [(p["file"], p["gone"]) for p in by_service(library)[service]["places"]]


@pytest.mark.parametrize(
    "file,text",
    [
        (".env.local", "NEXT_PUBLIC_SUPABASE_URL=https://[project-ref].supabase.co\n"),
        (".env", "API_URL=http://[::1\nLLM_BASE_URL=http://[abc]/v1\nLLM_API_KEY=x\n"),
        ("config.yml", "supabase_url: https://[x].co\n"),
        ("config.json", '{"supabase": {"url": "https://[x].co"}}'),
        ("config.json", '{"password": "\\ud800abcdef"}'),
        ("config.json", '{"a":' * 3000 + "1" + "}" * 3000),
        ("my-credential.json", "[" * 100_000),
        ("secrets.toml", "a = " + "[" * 50_000),
        ("secrets.toml", "a" + ".a" * 3000 + ' = "x"'),
    ],
)
def test_one_odd_file_does_not_end_a_scan(library, code, file, text):
    folder, number = code
    write(folder / "a-odd" / file, text)
    write(folder / "zebra/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    library.scan_folder(number)
    assert set(by_service(library)) >= {"serper", "stripe"}
    assert library.folders()[0]["scanned_at"]


def test_an_address_with_a_placeholder_can_be_pasted(library):
    text = f"SUPABASE_URL=https://[project-ref].supabase.co\nSTRIPE_SECRET_KEY={STRIPE}"
    assert len(library.add_pasted(read_pasted(text))["added"]) == 1


def test_an_unexpected_error_skips_one_file_and_names_it(library, code, monkeypatch):
    from quotamesh import library as module

    folder, number = code
    write(folder / "a-odd/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    real = module.read_file

    def read_file(file):
        if "a-odd" in str(file):
            raise RuntimeError(STRIPE)
        return real(file)

    monkeypatch.setattr(module, "read_file", read_file)
    assert library.scan_folder(number)["unread"] == 1
    assert list(unread(library)) == ["a-odd/.env"] and "serper" in by_service(library)
    assert STRIPE not in str(library.folders())


@linux
def test_a_name_that_is_no_text_is_told(library, code):
    folder, number = code
    odd = os.fsencode(folder) + b"/caf\xe9"
    os.makedirs(odd + b"/.git")
    for name in (b"/.env", b"/.env.example"):
        with open(odd + name, "wb") as stream:
            stream.write(f"STRIPE_SECRET_KEY={STRIPE}\n".encode())
    library.scan_folder(number)
    assert "serper" in by_service(library)
    [(file, why)] = unread(library).items()
    assert file == "caf\ufffd/.env" and "Rename" in why


@posix
def test_a_named_pipe_is_left_alone(library, code):
    folder, number = code
    (folder / "vault").mkdir()
    os.mkfifo(folder / "vault/.env")
    os.mkfifo(folder / "good/.env.example")
    os.mkfifo(folder / "good/server.pem")
    os.mkfifo(folder / "good/app.py")
    done = threading.Thread(target=library.scan_folder, args=(number,), daemon=True)
    done.start()
    done.join(20)
    assert not done.is_alive()
    assert "1Password" in unread(library)["vault/.env"] and "serper" in by_service(library)
    assert care.certificate(folder / "good/server.pem") is None
    assert checkup.missing(folder, {}, [folder / "good/.env.example"]) == []
    assert checkup.read_code(folder / "good").complete


@posix
def test_a_file_that_became_a_pipe_keeps_its_place(library, code):
    folder, number = code
    library.scan_folder(number)
    watch, env = FileWatch(library), folder / "good/.env"
    watch.check()
    env.unlink()
    os.mkfifo(env)
    assert watch.check() == 1 and watch.check() == 0
    library.scan_folder(number)
    assert places(library, "serper") == [(".env", False)]


def test_an_unplugged_drive_says_nothing_about_its_files(library, code, tmp_path):
    folder, number = code
    library.scan_folder(number)
    watch = FileWatch(library)
    watch.check()
    folder.rename(tmp_path / "away")
    watch.check()
    library.scan_folder(number)
    assert places(library, "serper") == [(".env", False)]
    assert not library.projects()[0]["files"][0]["missing"]
    (tmp_path / "away").rename(folder)
    assert watch.check() == 1
    # A project that is really deleted is noticed.
    shutil.rmtree(folder / "good")
    assert watch.check() == 1 and places(library, "serper") == [(".env", True)]
    assert library.projects()[0]["files"][0]["missing"]


def test_a_folder_without_permission_keeps_its_keys_and_stops_no_one(library, code, monkeypatch):
    folder, number = code
    write(folder / "a/shut/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    library.scan_folder(number)
    watch = FileWatch(library)
    watch.check()
    shut, stat, scandir = str(folder / "a/shut"), os.stat, os.scandir

    def denied(real):
        def call(path=".", *args, **options):
            if str(path).startswith(shut + os.sep) or real is scandir and str(path) == shut:
                raise PermissionError(13, "Permission denied")
            return real(path, *args, **options)

        return call

    monkeypatch.setattr(os, "stat", denied(stat))
    monkeypatch.setattr(os, "scandir", denied(scandir))
    write(folder / "good/.env", f"OPENAI_API_KEY={OPENAI}\n")
    watch.check()
    assert "openai" in by_service(library)
    library.scan_folder(number)
    assert places(library, "stripe") == [(".env", False)]
    assert unread(library) == {"a/shut": "This folder could not be opened"}
    monkeypatch.undo()
    assert library.scan_folder(number)["unread"] == 0 and unread(library) == {}


def test_a_key_put_back_into_a_file_without_keys_is_noticed(library, code):
    folder, number = code
    library.scan_folder(number)
    watch, env = FileWatch(library), folder / "good/.env"
    watch.check()
    write(env, "PORT=3000\n")
    assert watch.check() == 1
    # The text without keys is the current version now.
    kept = library.projects()[0]["files"][0]
    assert kept["versions"] == 2 and library.kept_file(kept["id"])["content"] == "PORT=3000\n"
    write(env, f"PORT=3000\nSTRIPE_SECRET_KEY={STRIPE}\n")
    assert watch.check() == 1 and places(library, "stripe") == [(".env", False)]


def test_a_change_during_a_long_scan_is_not_missed(library, code):
    folder, number = code
    library.scan_folder(number)
    write(folder / "good/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    later = os.stat(folder / "good/.env").st_mtime_ns + 1_000_000_000
    os.utime(folder / "good/.env", ns=(later, later))
    watch = FileWatch(library)
    assert watch.check() == 1 and "stripe" in by_service(library) and watch.check() == 0


def test_a_file_overwritten_without_any_key_is_reported(library, code):
    folder, number = code
    write(folder / "good/.env", f"SERPER_API_KEY={SERPER}\nSTRIPE_SECRET_KEY={STRIPE}\nA=1\n")
    library.scan_folder(number)
    for text in ("PORT=3000\n", ""):
        write(folder / "good/.env", text)
        library.scan_file(str(folder / "good/.env"))
        [lost] = library.projects()[0]["checkup"]["lost"]
        assert lost["accident"]
        assert {n for v in lost["versions"] for n in v["names"]} >= {
            "SERPER_API_KEY",
            "STRIPE_SECRET_KEY",
        }
    assert "lost" in [event["kind"] for event in library.events()]


ACCENTS = f"# clé de René\nSTRIPE_SECRET_KEY={STRIPE}\nDB_PASSWORD=Pässw0rd-9\n"


@pytest.mark.parametrize(
    "text,encoding,name,found",
    [
        (f"STRIPE_SECRET_KEY={STRIPE}\r\nDB_PASSWORD=Pässw0rd-9\r\n", "utf-16", "UTF-16", 2),
        (ACCENTS, "cp1252", "old Windows", 1),  # an ä may be another letter, so it is left out
    ],
)
def test_files_in_another_encoding_are_read_but_never_changed(
    library, code, text, encoding, name, found
):
    folder, number = code
    env = folder / "shop/.env"
    write(folder / "shop/package.json", "{}")
    write(folder / "shop/.env.example", "STRIPE_SECRET_KEY=\nDB_PASSWORD=\n")
    env.write_bytes(text.encode(encoding))
    assert library.scan_folder(number)["unread"] == 1
    assert name in unread(library)["shop/.env"] and "UTF-8" in unread(library)["shop/.env"]
    project = next(p for p in library.projects() if p["name"] == "shop")
    assert len(project["keys"]) == found and project["files"] == []
    assert project["checkup"]["missing"] == []
    assert [row["file"] for row in project["checkup"]["unread"]] == [".env"]

    old = by_service(library)["stripe"]["id"]
    added = library.add_pasted(read_pasted(fake("sk" + "_live_", 30)))["added"][0]
    plan = wiring.plan_replace(library, old, added)
    assert not plan.changes and "UTF-8" in plan.kept[0]["reason"]
    with pytest.raises(EnvFileError, match="UTF-8"):
        envwrite.read(env)
    assert env.read_bytes() == text.encode(encoding)


def test_connect_leaves_a_file_in_another_encoding_alone(library, code):
    folder, number = code
    write(folder / "shop/x", "").with_name(".env").write_bytes(
        f"OPENAI_API_KEY={OPENAI}\n".encode("utf-16")
    )
    library.scan_folder(number)
    project = next(p for p in library.projects() if p["name"] == "shop")["id"]
    library.update_project(project, {"owner": "Me"})
    plan = wiring.plan_connect(library, project, "http://127.0.0.1:1")
    assert not plan.changes and "UTF-8" in plan.kept[0]["reason"]


@pytest.mark.parametrize(
    "content,why",
    [
        (b"A=1\n" * 1005, "1000 lines"),
        (b"A=" + b"x" * 70_000, "64 KiB"),
        (bytes(range(256)) * 4, "Not readable"),
        (b"\xff\xfeA", "Not readable"),
    ],
)
def test_env_files_that_were_skipped_are_named(library, code, content, why):
    folder, number = code
    library.scan_folder(number)
    write(folder / "good/.env.example", "SERPER_API_KEY=\nMORE=\n")
    (folder / "good/.env").write_bytes(content)
    library.scan_folder(number)
    assert why in unread(library)["good/.env"]
    found = library.projects()[0]["checkup"]
    assert [row["file"] for row in found["unread"]] == [".env"] and found["missing"] == []
    assert places(library, "serper") == [(".env", False)]  # nobody knows better
