"""Connect, Undo and Replace on real files. Synthetic keys only."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from test_library import SERPER, write
from test_library_api import client_for
from test_proxy import CLAUDES, GOOGLES, OPENAIS
from test_recognize import fake

from quotamesh import autostart, envwrite, wiring
from quotamesh.app import create_app
from quotamesh.envfile import EnvFileError, parse_env
from quotamesh.envwrite import Edit
from quotamesh.library import Library, LibraryError
from quotamesh.recovery import export, restore
from quotamesh.scan import read_pasted
from quotamesh.store import Store

SITE = "http://127.0.0.1:8787"


@pytest.fixture
def library(tmp_path):
    library = Library(Store(tmp_path / "data"))
    library.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    return library


def project_with(library, root: Path, files: dict[str, str], owner="Company") -> int:
    for name, text in files.items():
        write(root / "app" / name, text)
    (root / "app/.git").mkdir(exist_ok=True)
    library.scan_folder(library.add_folder(str(root))["id"])
    identifier = library.projects()[0]["id"]
    library.update_project(identifier, {"owner": owner})
    return identifier


def values(path: Path) -> dict[str, str]:
    return {
        name: entry.value.reveal() for name, entry in parse_env(path.read_bytes()).entries.items()
    }


def connect(library, identifier):
    version = wiring.plan_connect(library, identifier, SITE).version(library)
    return wiring.connect(library, identifier, SITE, version)


FILES = [
    f'# company key\r\nexport ANTHROPIC_API_KEY="{CLAUDES[0]}"  # do not share\r\nPORT=3000\r\n',
    f"\ufeffANTHROPIC_API_KEY={CLAUDES[0]}",
    f"A=1\n\n  ANTHROPIC_API_KEY = '{CLAUDES[0]}'\n\n\n# ANTHROPIC_API_KEY={CLAUDES[1]}\nB=é",
    f"ANTHROPIC_BASE_URL=\nANTHROPIC_API_KEY={CLAUDES[0]}\n",
    f"ANTHROPIC_BASE_URL=https://api.anthropic.com\nANTHROPIC_API_KEY={CLAUDES[0]}\n",
    f"ANTHROPIC_API_KEY=old\nANTHROPIC_API_KEY={CLAUDES[0]}\nOPENAI_API_KEY={OPENAIS[0]}\n",
]


@pytest.mark.parametrize("text", FILES)
def test_connect_and_undo_give_back_the_identical_file(library, tmp_path, text):
    path = tmp_path / "work/app/.env"
    path.parent.mkdir(parents=True)
    path.write_bytes(text.encode("utf-8"))
    identifier = project_with(library, tmp_path / "work", {})
    token = library.project_token(identifier)
    assert connect(library, identifier) == {"files": 1}
    changed = path.read_bytes().decode("utf-8")
    assert values(path)["ANTHROPIC_API_KEY"] == token
    assert values(path)["ANTHROPIC_BASE_URL"] == SITE + "/px/anthropic"
    commented = [p for k in library.all_keys() for p in k["places"] if p["commented"]]
    assert not any(p["connected"] for p in commented)
    assert CLAUDES[0] not in changed and changed.count("\r\n") >= text.count("\r\n")
    if "export" in text:
        assert f"export ANTHROPIC_BASE_URL={SITE}/px/anthropic\r\n" in changed
        assert f'export ANTHROPIC_API_KEY="{token}"  # do not share\r\n' in changed
    project = library.projects()[0]
    assert project["connected_at"] and project["connections"][0]["service"] == "anthropic"
    place = next(p for p in library.all_keys()[0]["places"] if not p["commented"])
    assert place["connected"] and not place["gone"]

    assert wiring.disconnect(library, identifier) == {"files": 1, "missed": [], "left": []}
    assert path.read_bytes() == text.encode("utf-8")
    assert library.projects()[0]["connected_at"] is None
    assert not list(path.parent.glob("*.tmp"))


def test_the_plan_explains_what_stays_as_it_is(library, tmp_path):
    root = tmp_path / "work"
    identifier = project_with(
        library,
        root,
        {
            "backend/.env": f"ANTHROPIC_API_KEY={CLAUDES[0]}\nSERPER_API_KEY={SERPER}\nDB_PASSWORD=Tr0ub4dor&3\n",
            "backend/.env.production": f"ANTHROPIC_API_KEY={CLAUDES[1]}\n",
            "web/.env": f"VITE_GEMINI_API_KEY={GOOGLES[0]}\nGOOGLE_GENERATIVE_AI_API_KEY={GOOGLES[1]}\n",
            "tools/.env": f"GROQ_API_KEY={fake('gsk' + '_', 52)}\n",
            "llm/.env": "LLM_BASE_URL=https://api.groq.com/openai/v1\n"
            f"LLM_API_KEY={fake('gsk' + '_', 52)}\n",
            "gate/.env": f"OPENAI_BASE_URL=https://gateway.example/v1\nOPENAI_API_KEY={OPENAIS[0]}\n",
        },
    )
    view = wiring.plan_connect(library, identifier, SITE).view(
        library, library.project(identifier)["path"]
    )
    changes = {c["file"]: c for c in view["changes"]}
    assert set(changes) == {"backend/.env", "llm/.env"}
    assert [(line["line"], line["old"] is None) for line in changes["backend/.env"]["lines"]] == [
        (1, True),
        (1, False),
    ]
    assert changes["llm/.env"]["lines"][0]["new"] == f"LLM_BASE_URL={SITE}/px/groq/openai/v1"
    kept = {(row["file"], row["name"]): row["reason"] for row in view["kept"]}
    assert "cannot switch Serper" in kept["backend/.env", "SERPER_API_KEY"]
    assert "deployed" in kept["backend/.env.production", "ANTHROPIC_API_KEY"]
    assert "browser" in kept["web/.env", "VITE_GEMINI_API_KEY"]
    assert "Vercel" in kept["web/.env", "GOOGLE_GENERATIVE_AI_API_KEY"]
    assert "no address setting" in kept["tools/.env", "GROQ_API_KEY"]
    assert "somewhere else" in kept["gate/.env", "OPENAI_API_KEY"]
    assert ("backend/.env", "DB_PASSWORD") not in kept
    secrets = [*CLAUDES, *GOOGLES, *OPENAIS, SERPER, library.project_token(identifier)]
    assert not any(secret in str(view) for secret in secrets)


def test_a_gemini_package_without_an_address_setting_keeps_its_key(library, tmp_path):
    files = {
        "requirements.txt": "google-generativeai==0.8\n",
        ".env": f"GEMINI_API_KEY={GOOGLES[0]}\n",
    }
    identifier = project_with(library, tmp_path / "work", files)
    plan = wiring.plan_connect(library, identifier, SITE)
    assert not plan.changes and "google-generativeai" in plan.kept[0]["reason"]
    write(tmp_path / "work/app/requirements.txt", "google-genai>=1\n")
    assert wiring.plan_connect(library, identifier, SITE).changes


def test_connect_waits_for_an_owner_a_recovery_file_and_the_shown_lines(library, tmp_path):
    root = tmp_path / "work"
    path = root / "app/.env"
    identifier = project_with(library, root, {".env": f"ANTHROPIC_API_KEY={CLAUDES[0]}\n"}, None)
    with pytest.raises(LibraryError, match="who pays"):
        wiring.plan_connect(library, identifier, SITE)
    library.update_project(identifier, {"owner": "Company"})
    version = wiring.plan_connect(library, identifier, SITE).version(library)
    for saved in ("", "2020-01-01T00:00:00+00:00"):
        library.store.set_setting("recovery_saved_at", saved)
        with pytest.raises(LibraryError, match="recovery file"):
            wiring.connect(library, identifier, SITE, version)
    library.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    write(path, f"NEW=1\nANTHROPIC_API_KEY={CLAUDES[0]}\n")
    with pytest.raises(LibraryError, match="changed in the meantime"):
        wiring.connect(library, identifier, SITE, version)
    assert path.read_text() == f"NEW=1\nANTHROPIC_API_KEY={CLAUDES[0]}\n"
    # Keys that belong to somebody else are not swapped for nothing.
    library.update_key(library.all_keys()[0]["id"], {"owner": "Mine"})
    plan = wiring.plan_connect(library, identifier, SITE)
    assert not plan.changes and "belongs to Mine" in plan.kept[0]["reason"]


def test_edits_after_connecting_survive_undo(library, tmp_path):
    path = tmp_path / "work/app/.env"
    identifier = project_with(
        library, tmp_path / "work", {".env": f"ANTHROPIC_API_KEY={CLAUDES[0]}\nA=1\n"}
    )
    connect(library, identifier)
    token = library.project_token(identifier)
    path.write_text(
        "# notes\n" + path.read_text().replace("A=1", "A=2") + f"OPENAI_API_KEY={OPENAIS[0]}\n"
    )
    library.scan_file(str(path))
    library.update_key(library.key_for_value(OPENAIS[0])["id"], {"owner": "Company"})

    def connected():
        places = [(p["name"], p["connected"]) for k in library.all_keys() for p in k["places"]]
        return dict(places)

    # The project is connected, the variable added by hand is not.
    assert connected() == {"ANTHROPIC_API_KEY": True, "OPENAI_API_KEY": False}
    connect(library, identifier)  # A second round adds the new key only.
    assert all(connected().values())
    assert list(values(path).values()).count(token) == 2
    assert wiring.disconnect(library, identifier)["missed"] == []
    assert (
        path.read_text()
        == f"# notes\nANTHROPIC_API_KEY={CLAUDES[0]}\nA=2\nOPENAI_API_KEY={OPENAIS[0]}\n"
    )

    connect(library, identifier)
    path.write_text("ANTHROPIC_API_KEY=typed-by-hand\n")
    assert wiring.disconnect(library, identifier)["missed"] == [".env"]
    assert path.read_text() == "ANTHROPIC_API_KEY=typed-by-hand\n"


def test_a_file_that_cannot_be_written_leaves_nothing_half_done(library, tmp_path, monkeypatch):
    files = {name: f"ANTHROPIC_API_KEY={CLAUDES[0]}\n" for name in (".env", "server/.env")}
    identifier = project_with(library, tmp_path / "work", files)
    real, calls = os.replace, []

    def refuse_second(source, target):
        calls.append(target)
        if len(calls) == 2:
            raise PermissionError("open elsewhere")
        return real(source, target)

    monkeypatch.setattr(envwrite.os, "replace", refuse_second)
    with pytest.raises(LibraryError, match="Close it in other programs"):
        connect(library, identifier)
    for name, text in files.items():
        assert (tmp_path / "work/app" / name).read_text() == text
    assert not library.projects()[0]["connected_at"] and not library.projects()[0]["connections"]
    assert not list((tmp_path / "work").rglob("*.tmp"))


def test_line_edits_refuse_unexpected_content():
    lines = ["a\n", "b\n"]
    assert envwrite.apply(lines, [Edit(2, None, "x\n"), Edit(2, "b\n", "c\n")]) == [
        "a\n",
        "x\n",
        "c\n",
    ]
    with pytest.raises(EnvFileError):
        envwrite.apply(lines, [Edit(2, "z\n", "c\n")])


def test_a_connected_folder_cannot_be_forgotten_by_accident(library, tmp_path):
    identifier = project_with(
        library, tmp_path / "work", {".env": f"ANTHROPIC_API_KEY={CLAUDES[0]}\n"}
    )
    connect(library, identifier)
    with pytest.raises(LibraryError, match="Undo Connect"):
        library.remove_folder(library.folders()[0]["id"])
    with pytest.raises(LibraryError, match="Undo Connect"):
        library.remove_key(library.all_keys()[0]["id"])


def test_recovery_brings_connected_projects_back(library, tmp_path):
    path = tmp_path / "work/app/.env"
    text = f"ANTHROPIC_API_KEY={CLAUDES[0]}\n"
    identifier = project_with(library, tmp_path / "work", {".env": text})
    connect(library, identifier)
    token = library.project_token(identifier)
    content = export(library.store, "correct horse")
    restore(tmp_path / "new", content, "correct horse")
    other = Library(Store(tmp_path / "new"))
    project = other.project_for_token(token)
    assert project["owner"] == "Company" and other.keys_for(project, "anthropic")
    wiring.disconnect(other, project["id"])
    assert path.read_text() == text


# --- Replace -------------------------------------------------------------------------------


def test_replace_writes_the_working_key_everywhere(library, tmp_path):
    other = fake("", 40, "fedcba9876543210")
    root = tmp_path / "work"
    text = f"SERPER_API_KEY={SERPER} # main\n# SERPER_API_KEY={SERPER}\nX={SERPER}9\n"
    project_with(library, root, {".env": text, "b/.env.production": f"SERPER_API_KEY='{SERPER}'\n"})
    old = library.key_for_value(SERPER)["id"]
    new = library.add_pasted(read_pasted(f"SERPER_API_KEY={other}"), "Mine")["added"][0]
    with pytest.raises(LibraryError, match="same owner"):
        wiring.plan_replace(library, old, new)
    library.update_key(new, {"owner": "Company"})
    plan = wiring.plan_replace(library, old, new)
    view = plan.view(library)
    assert SERPER not in str(view) and other not in str(view)
    assert [c["file"] for c in view["changes"]] == ["app/.env", "app/b/.env.production"]
    assert wiring.replace(library, old, new, plan.version(library))["files"] == 2
    assert (root / "app/.env").read_text() == text.replace(SERPER, other, 1)
    assert (root / "app/b/.env.production").read_text() == f"SERPER_API_KEY='{other}'\n"
    assert library.events()[0]["kind"] == "replaced"
    used = next(k for k in library.all_keys() if k["id"] == new)
    assert len([p for p in used["places"] if not p["gone"]]) == 2


def test_replace_changes_both_halves_of_a_pair(library, tmp_path):
    ids = ["AKIA" + "ABCDEFGHIJKLMNOP", "AKIA" + "QRSTUVWXYZ234567"]
    secrets = [fake("", 40), fake("", 40, "Zy9Xw8Vu7Ts6Rq5Po4Nm3Lk2Ji1Hg0Fe")]
    texts = [
        f"AWS_ACCESS_KEY_ID={i}\nAWS_SECRET_ACCESS_KEY={s}\n"
        for i, s in zip(ids, secrets, strict=True)
    ]
    project_with(library, tmp_path / "work", {".env": texts[0]})
    old = library.key_for_value(secrets[0])["id"]
    new = library.add_pasted(read_pasted(texts[1]), "Company")["added"][0]
    version = wiring.plan_replace(library, old, new).version(library)
    wiring.replace(library, old, new, version)
    assert (tmp_path / "work/app/.env").read_text() == texts[1]


# --- Routes and start-up -------------------------------------------------------------------


async def test_connecting_from_the_dashboard(tmp_path):
    app = create_app(
        tmp_path / "data",
        httpx.MockTransport(lambda r: httpx.Response(200, json={"usage": {}})),
        allow_test_host=True,
    )
    library, path = app.state.library, tmp_path / "work/app/.env"
    text = f"ANTHROPIC_API_KEY={CLAUDES[0]}\n"
    identifier = project_with(library, tmp_path / "work", {".env": text})
    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        url = f"/api/projects/{identifier}/connect"
        plan = (await client.get(url)).json()
        assert plan["needs_recovery"] and len(plan["changes"][0]["lines"]) == 2
        refused = await client.post(url, json={"version": plan["version"]})
        assert refused.status_code == 400 and path.read_text() == text
        download = await client.post("/api/recovery", json={"passphrase": "correct horse"})
        assert (await client.get(url)).json()["needs_recovery"]  # not confirmed yet
        snapshot = download.headers["x-recovery-snapshot"]
        await client.post("/api/recovery/saved", json={"snapshot": snapshot})
        assert not (await client.get(url)).json()["needs_recovery"]
        assert (await client.post(url, json={"version": plan["version"]})).json() == {"files": 1}
        env = values(path)
        assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
        # What an SDK would now do with that file.
        address = httpx.URL(env["ANTHROPIC_BASE_URL"]).path + "/v1/messages"
        reply = await client.post(address, json={}, headers={"x-api-key": env["ANTHROPIC_API_KEY"]})
        assert reply.status_code == 200
        project = (await client.get("/api/state")).json()["projects"][0]
        assert project["last_request_at"] and project["connections"][0]["using"]
        undone = await client.post(f"/api/projects/{identifier}/disconnect", json={})
        assert undone.json() == {"files": 1, "missed": [], "left": []}
        assert path.read_text() == text


async def test_start_with_windows_is_a_switch(tmp_path, monkeypatch):
    app = create_app(tmp_path, allow_test_host=True)
    calls = []
    monkeypatch.setattr(autostart, "supported", lambda: True)
    monkeypatch.setattr(autostart, "enabled", lambda: bool(calls and calls[-1][0]))
    monkeypatch.setattr(autostart, "switch", lambda on, port: calls.append((on, port)))
    async with client_for(app) as client:
        client.headers["Authorization"] = "Bearer " + app.state.cli_key
        assert (await client.post("/api/settings", json={"autostart": True})).status_code == 200
        assert (await client.get("/api/state")).json()["settings"]["autostart"] is True
        await client.post("/api/settings", json={"autostart": False})
        assert calls == [(True, 8787), (False, 8787)]
        monkeypatch.setattr(autostart, "supported", lambda: False)
        assert (await client.post("/api/settings", json={"autostart": True})).status_code == 400
        assert (await client.get("/api/state")).json()["settings"]["autostart"] is None


def test_the_start_up_command_is_quoted_and_silent(monkeypatch, tmp_path):
    (tmp_path / "my app").mkdir()
    for name in ("python.exe", "pythonw.exe"):
        (tmp_path / "my app" / name).touch()
    monkeypatch.setattr(autostart.sys, "executable", str(tmp_path / "my app/python.exe"))
    command = autostart.command(9000)
    assert (
        command
        == f'"{tmp_path / "my app" / "pythonw.exe"}" -m quotamesh start --no-browser --port 9000'
    )


def test_the_module_runs_without_a_console():
    script = (
        "import runpy, sys; sys.stdout = sys.stderr = None; sys.argv = ['quotamesh', '--help']\n"
        "try: runpy.run_module('quotamesh', run_name='__main__')\n"
        "except SystemExit as exit: raise SystemExit(exit.code or 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, timeout=60, check=False
    )
    assert done.returncode == 0 and done.stdout == b""
