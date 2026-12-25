"""Scanning a folder of projects, and what the library remembers. Synthetic keys only."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_recognize import CLAUDE, GOOGLE, HEX, OPENAI, fake
from typer.testing import CliRunner

from quotamesh.cli import app as cli
from quotamesh.library import Library, LibraryError
from quotamesh.scan import file_kind, project_root, read_pasted, walk
from quotamesh.store import Store

SERPER = fake("", 40, HEX)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")  # Windows would change the line ends
    return path


@pytest.fixture
def projects(tmp_path):
    """Two repositories, one plain app, and plenty that must be left alone."""
    root = tmp_path / "projects"
    (root / "shop" / ".git").mkdir(parents=True)
    write(root / "shop/.env", f"PORT=3000\nCOMPANY_ANTHROPIC_KEY={CLAUDE}\n")
    write(root / "shop/frontend/.env.local", f"VITE_GEMINI_API_KEY={GOOGLE}\n")
    write(root / "shop/backend/.env", f"SERPER_API_KEY={SERPER}\nANTHROPIC_API_KEY={CLAUDE}\n")
    write(root / "shop/.env.example", f"OPENAI_API_KEY={OPENAI}\n")
    write(root / "shop/node_modules/pkg/.env", f"OPENAI_API_KEY={OPENAI}\n")
    write(root / "notes/server/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n# OPENAI_API_KEY={OPENAI}\n")
    write(root / "notes/client/.env", "API_URL=http://localhost\n")
    write(root / "venv2/pyvenv.cfg", "home=x\n")
    write(root / "venv2/.env", f"OPENAI_API_KEY={OPENAI}\n")
    write(root / "empty/README.md", "nothing here")
    return root


@pytest.fixture
def library(tmp_path):
    return Library(Store(tmp_path / "data"))


def by_service(library):
    return {key["service"]: key for key in library.all_keys()}


def test_walk_finds_only_real_secret_files(projects):
    found = {str(p.relative_to(projects)).replace(os.sep, "/") for p in walk(projects)}
    assert found == {
        "shop/.env",
        "shop/frontend/.env.local",
        "shop/backend/.env",
        "notes/server/.env",
        "notes/client/.env",
    }
    assert file_kind(".env.production") == "env" and file_kind("package.json") is None
    assert file_kind("secrets.toml", ".streamlit") == file_kind("secrets.toml") == "toml"


def test_links_out_of_the_folder_are_not_followed(projects, tmp_path):
    write(tmp_path / "outside/.env", f"OPENAI_API_KEY={OPENAI}\n")
    link = projects / "linked"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(tmp_path / "outside"), str(link))
    else:
        link.symlink_to(tmp_path / "outside", target_is_directory=True)
    assert (link / ".env").exists()
    assert not [p for p in walk(projects) if "linked" in str(p)]


def test_files_are_grouped_into_projects(projects):
    def root(file):
        return project_root(projects / file, projects).name

    assert root("shop/backend/.env") == root("shop/frontend/.env.local") == "shop"
    assert root("notes/server/.env") == "notes"  # no repository, but it has a client and a server
    # Adding the project itself gives the same project, not one per part.
    assert project_root(projects / "notes/server/.env", projects / "notes").name == "notes"


def test_scan_saves_each_key_once_with_every_place(projects, library):
    folder = library.add_folder(str(projects))
    result = library.scan_folder(folder["id"])
    assert result["files"] == 5 and result["new"] == 4 and result["keys"] == 4
    keys = by_service(library)
    assert set(keys) == {"anthropic", "gemini", "serper", "openai"}
    assert library.reveal(keys["anthropic"]["id"]) == CLAUDE
    assert [(p["project"], p["file"], p["name"]) for p in keys["anthropic"]["places"]] == [
        ("notes", "server/.env", "ANTHROPIC_API_KEY"),
        ("shop", ".env", "COMPANY_ANTHROPIC_KEY"),
        ("shop", "backend/.env", "ANTHROPIC_API_KEY"),
    ]
    assert keys["openai"]["places"][0]["commented"]  # a spare key, commented out
    assert {p["name"]: len(p["keys"]) for p in library.projects()} == {"notes": 2, "shop": 3}
    assert keys["gemini"]["free"] and not keys["anthropic"]["free"]
    assert all(key["state"] == "unchecked" for key in keys.values())
    # A second scan changes nothing.
    assert library.scan_folder(folder["id"])["new"] == 0
    assert len(library.all_keys()) == 4
    assert [e["kind"] for e in library.events()] == ["scanned"]
    text = json.dumps([library.all_keys(), library.projects(), library.events(), library.folders()])
    for secret in (CLAUDE, GOOGLE, SERPER, OPENAI):
        assert secret not in text


def test_changed_and_removed_files_are_followed(projects, library):
    folder = library.add_folder(str(projects))
    library.scan_folder(folder["id"])
    env = projects / "shop/backend/.env"
    newer = fake("", 40, "fedcba9876543210")
    write(env, f"SERPER_API_KEY={newer}\n")
    _, created = library.scan_file(str(env))
    assert len(created) == 1 and library.events()[0]["kind"] == "found"
    assert {k["label"] for k in library.all_keys()} >= {"Serper", "Serper (2)"}
    old, new = [k for k in library.all_keys() if k["service"] == "serper"]
    assert old["places"][0]["gone"] and not new["places"][0]["gone"]
    env.unlink()
    library.scan_file(str(env))
    assert all(
        p["gone"] for k in library.all_keys() if k["service"] == "serper" for p in k["places"]
    )
    assert len(library.all_keys()) == 5  # nothing was deleted


def test_owners_flow_from_projects_to_their_keys(projects, library):
    library.scan_folder(library.add_folder(str(projects))["id"])
    shop = next(p for p in library.projects() if p["name"] == "shop")
    notes = next(p for p in library.projects() if p["name"] == "notes")
    library.update_project(shop["id"], {"owner": "Company"})
    library.update_project(notes["id"], {"owner": "Mine"})
    keys = by_service(library)
    assert keys["anthropic"]["owner"] == "Company"  # shared key keeps its first owner
    assert keys["openai"]["owner"] == "Mine" and library.owners() == ["Company", "Mine"]
    # A key that appears later in an owned project takes that owner at once.
    write(projects / "shop/worker/.env", f"TAVILY_API_KEY={fake('tvly' + '-', 32)}\n")
    library.scan_folder(library.folders()[0]["id"])
    assert by_service(library)["tavily"]["owner"] == "Company"
    library.update_project(shop["id"], {"owner": "Acme"})
    assert by_service(library)["serper"]["owner"] == "Acme"


def test_folders_cannot_overlap_and_can_be_removed(projects, library, tmp_path):
    inner = library.add_folder(str(projects / "shop"))
    library.scan_folder(inner["id"])
    with pytest.raises(LibraryError, match="Already included"):
        library.add_folder(str(projects / "shop/backend"))
    outer = library.add_folder(f'"{projects}"')  # Windows' "Copy as path" adds quotes
    assert [f["path"] for f in library.folders()] == [str(projects.resolve())]
    library.scan_folder(outer["id"])
    library.remove_folder(outer["id"])
    assert library.projects() == [] and len(library.all_keys()) == 4
    for bad in ("", "relative/path", str(tmp_path / "missing"), Path(tmp_path.anchor).as_posix()):
        with pytest.raises(LibraryError):
            library.add_folder(bad)
    # Adding it again brings the same projects back.
    library.scan_folder(library.add_folder(str(projects))["id"])
    assert len(library.projects()) == 2 and len(library.all_keys()) == 4


def test_removed_keys_stay_removed_until_added_by_hand(projects, library):
    folder = library.add_folder(str(projects))
    library.scan_folder(folder["id"])
    serper = by_service(library)["serper"]["id"]
    library.remove_key(serper)
    library.scan_folder(folder["id"])
    assert "serper" not in by_service(library)
    library.add_pasted(read_pasted(f"SERPER_API_KEY={SERPER}"), "Mine")
    assert by_service(library)["serper"]["owner"] == "Mine"


def test_passwords_credit_and_unknown_keys_can_be_managed(library):
    password = library.add_secret(
        name="Hosting login", value="Tr0ub4dor&3", username="yash", note="cPanel", owner="Mine"
    )
    key = library.all_keys()[0]
    assert (key["kind"], key["username"], key["hint"]) == ("password", "yash", "••••••")
    assert key["state"] == "stored"
    assert library.reveal(password) == "Tr0ub4dor&3"
    with pytest.raises(LibraryError, match="already saved"):
        library.add_secret(name="Again", value="Tr0ub4dor&3", username=None, note=None, owner=None)
    unknown = library.add_pasted(read_pasted(fake("", 40)))["added"][0]
    library.update_key(unknown, {"service": "tavily", "label": "Search", "credit_usd": 20})
    key = library.key(unknown)
    assert key["provider_id"] == "tavily" and key["next_check_at"]
    view = next(k for k in library.all_keys() if k["id"] == unknown)
    assert view["credit"]["remaining"] == 20 and view["label"] == "Search"
    library.store.record_attempt(
        ts=datetime.now(UTC).isoformat(),
        request_id="r",
        profile_id=1,
        attempt_idx=1,
        provider_id="tavily",
        model="-",
        credential_id=unknown,
        outcome="OK",
        http_status=200,
        latency_ms=1,
        streamed=0,
        estimated_cost_usd=1.25,
    )
    view = next(k for k in library.all_keys() if k["id"] == unknown)
    assert view["credit"]["remaining"] == 18.75 and view["state"] == "working"
    library.update_key(unknown, {"credit_usd": 5})
    assert next(k for k in library.all_keys() if k["id"] == unknown)["credit"]["remaining"] == 5


def test_project_tokens_are_stable_unique_and_sealed(projects, library, tmp_path):
    library.scan_folder(library.add_folder(str(projects))["id"])
    first, second = library.projects()
    token = library.project_token(first["id"])
    assert token.startswith("sk-qm-") and library.project_token(first["id"]) == token
    assert library.project_token(second["id"]) != token
    assert library.project_for_token(token)["id"] == first["id"]
    assert library.project_for_token(token + "x") is None and library.project_for_token("") is None
    library.store.close()
    assert token.encode() not in b"".join(p.read_bytes() for p in (tmp_path / "data").glob("*.db*"))


def test_streamlit_and_service_account_files(tmp_path, library):
    root = tmp_path / "apps"
    write(root / "dash/requirements.txt", "")
    write(root / "dash/.streamlit/secrets.toml", f'[gemini]\napi_key = "{GOOGLE}"\n')
    account = {
        "type": "service_account",
        "project_id": "demo",
        "client_email": "bot@demo.example",
        "private_key": "-----BEGIN PRIVATE KEY-----\nsynthetic\n-----END PRIVATE KEY-----\n",
    }
    write(root / "dash/service-account.json", json.dumps(account))
    write(root / "dash/credentials.json", json.dumps({"type": "other"}))
    library.scan_folder(library.add_folder(str(root))["id"])
    keys = by_service(library)
    assert set(keys) == {"gemini", "google_cloud"}
    assert keys["gemini"]["places"][0]["line"] == 2
    assert keys["google_cloud"]["username"] == "bot@demo.example"


def test_lists_can_be_saved_where_a_name_does_not_fit_the_encoding(tmp_path, monkeypatch):
    """`quotamesh list > keys.txt` on Windows, whose usual encoding has no Hindi letters."""
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "cli"))
    monkeypatch.setenv("COLUMNS", "200")
    write(tmp_path / "work/परियोजना/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    runner = CliRunner(charset="cp1252")
    for command in (["scan", str(tmp_path / "work")], ["list"]):
        result = runner.invoke(cli, command)
        assert result.exit_code == 0, result.exception
    assert "Claude" in result.output and "????" in result.output


def test_cli_scan_and_list_never_print_values(projects, tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "cli"))
    monkeypatch.setenv("COLUMNS", "200")
    runner = CliRunner()
    assert runner.invoke(cli, ["scan"]).exit_code == 1
    result = runner.invoke(cli, ["scan", str(projects)])
    assert result.exit_code == 0 and "4 keys" in result.output, result.output
    assert runner.invoke(cli, ["scan"]).exit_code == 0
    listed = runner.invoke(cli, ["list", "shop"])
    assert "Claude" in listed.output and "Not checked" in listed.output
    for secret in (CLAUDE, GOOGLE, SERPER, OPENAI):
        assert secret not in result.output + listed.output


def test_free_names_are_found_with_one_question_each(library, tmp_path):
    def values(start, end):
        lines = (f"OPENAI_API_KEY={fake('sk-proj-', 90)}{n:06}" for n in range(start, end))
        return "\n".join(lines)

    library.add_pasted(read_pasted(values(0, 12)))
    asked = []
    with library.store.connection() as conn:
        library.update_key(3, {"label": "Mine (OpenAI)"})
        library.remove_key(5)
        conn.set_trace_callback(asked.append)
        library.add_pasted(read_pasted(values(12, 15)))
        conn.set_trace_callback(None)
    names = {key["id"]: key["label"] for key in library.all_keys()}
    # The free numbers come first, as always, and then the next one.
    assert [names[n] for n in (1, 2, 12)] == ["OpenAI", "OpenAI (2)", "OpenAI (12)"]
    assert [names[n] for n in (13, 14, 15)] == ["OpenAI (3)", "OpenAI (5)", "OpenAI (13)"]
    assert len([text for text in asked if text.startswith("SELECT label")]) == 3
