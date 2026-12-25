"""Undo, Use another key and the recovery file when files, names or folders have changed.

Synthetic keys only.
"""

from __future__ import annotations

import pytest
from test_library import SERPER, by_service, write
from test_proxy import CLAUDES, OPENAIS
from test_recognize import fake
from test_wiring import SITE, connect, library, project_with, values  # noqa: F401

from quotamesh import wiring
from quotamesh.library import Library
from quotamesh.recovery import export, restore
from quotamesh.scan import read_pasted
from quotamesh.store import Store

ENV = f"OPENAI_API_KEY={OPENAIS[0]}\nPORT=1\n"
BOTH = f"OPENAI_API_KEY={OPENAIS[0]}\nANTHROPIC_API_KEY={CLAUDES[0]}\n"


@pytest.fixture
def connected(library, tmp_path):  # noqa: F811
    """A connected project: (its number, its .env file, its token)."""
    identifier = project_with(library, tmp_path / "work", {".env": ENV})
    connect(library, identifier)
    return identifier, tmp_path / "work/app/.env", library.project_token(identifier)


def test_a_changed_line_is_still_undone(library, connected):  # noqa: F811
    identifier, path, token = connected
    text = path.read_text()
    text = text.replace(f"OPENAI_API_KEY={token}", f'  export OPENAI_API_KEY="{token}"  # main key')
    path.write_text(text.replace("/openai/v1", "/openai/v1 # local"))
    assert wiring.disconnect(library, identifier) == {"files": 1, "missed": [], "left": []}
    assert path.read_text() == f'  export OPENAI_API_KEY="{OPENAIS[0]}"  # main key\nPORT=1\n'
    assert library.projects()[0]["connected_at"] is None


def test_a_renamed_file_or_variable_is_found(library, connected):  # noqa: F811
    identifier, path, token = connected
    renamed = path.with_name(".env.local")
    path.rename(renamed)
    renamed.write_text(renamed.read_text().replace("OPENAI_API_KEY=", "OPENAI_KEY="))
    write(path, "PORT=2\n")  # a new one without keys
    assert wiring.disconnect(library, identifier)["left"] == []
    assert renamed.read_text() == f"OPENAI_KEY={OPENAIS[0]}\nPORT=1\n"
    assert path.read_text() == "PORT=2\n" and token not in renamed.read_text()


def test_what_cannot_be_undone_waits(library, connected):  # noqa: F811
    identifier, path, token = connected
    away = path.with_name("notes.txt")
    path.rename(away)
    result = wiring.disconnect(library, identifier)
    assert result["files"] == 0 and result["left"][0]["file"] == ".env"
    assert "not there any more" in result["left"][0]["why"]
    lines = {line["name"]: line for line in result["left"][0]["lines"]}
    key = by_service(library)["openai"]["id"]
    assert lines["OPENAI_API_KEY"]["key"] == key and not lines["OPENAI_API_KEY"]["remove"]
    assert lines["OPENAI_BASE_URL"]["remove"]
    assert not any(secret in str(result) for secret in (OPENAIS[0], token))
    assert library.project_for_token(token)["connected_at"]  # the app keeps working
    away.rename(path)
    assert wiring.disconnect(library, identifier)["left"] == []
    assert path.read_text() == ENV


def test_an_unclear_pair_stays_whole_until_it_is_clear(library, connected):  # noqa: F811
    """Without its key line, the address alone would send requests nowhere."""
    identifier, path, token = connected
    path.write_text(path.read_text().replace("OPENAI_API_KEY=", "FIRST=") + f"SECOND={token}\n")
    text = path.read_text()
    result = wiring.disconnect(library, identifier)
    assert "which line" in result["left"][0]["why"] and path.read_text() == text
    assert library.projects()[0]["connected_at"]
    path.write_text(ENV)  # changed by hand
    assert wiring.disconnect(library, identifier) == {"files": 0, "missed": [".env"], "left": []}
    assert library.projects()[0]["connected_at"] is None and path.read_text() == ENV


def test_undo_can_be_given_up(library, connected):  # noqa: F811
    identifier, path, _ = connected
    path.unlink()
    assert wiring.disconnect(library, identifier)["left"]
    assert wiring.disconnect(library, identifier, leave=True)["left"]
    assert library.projects()[0]["connected_at"] is None


@pytest.mark.parametrize("repair", [True, False])
def test_a_project_undone_in_part_can_be_finished(library, tmp_path, repair):  # noqa: F811
    claude = f"ANTHROPIC_API_KEY={CLAUDES[0]}\n"
    identifier = project_with(library, tmp_path / "work", {".env": ENV, "api/.env": claude})
    connect(library, identifier)
    done, path = tmp_path / "work/app/.env", tmp_path / "work/app/api/.env"
    text, token = path.read_text(), library.project_token(identifier)
    path.write_text(text.replace("ANTHROPIC_API_KEY=", "FIRST=") + f"SECOND={token}\n")
    first = wiring.disconnect(library, identifier)
    assert first["files"] == 1 and done.read_text() == ENV
    # Its address stays with it, so somebody who changes the lines by hand has to know both.
    lines = {line["name"]: line["line"] for line in first["left"][0]["lines"]}
    assert lines == {"ANTHROPIC_BASE_URL": 1, "ANTHROPIC_API_KEY": None}
    shown = library.projects()[0]
    assert shown["connected_at"] and [c["file"] for c in shown["connections"]] == ["api/.env"]
    assert wiring.disconnect(library, identifier) == first | {"files": 0}  # nothing changed yet
    if repair:
        path.write_text(text)
        assert wiring.disconnect(library, identifier) == {"files": 1, "missed": [], "left": []}
        assert path.read_text() == claude
    else:
        assert wiring.disconnect(library, identifier, leave=True)["left"] == first["left"]
        assert token in path.read_text()  # left as it is, for the person to change
    shown = library.projects()[0]
    assert not shown["connected_at"] and not shown["connections"] and done.read_text() == ENV


def test_two_services_share_a_token_but_not_a_line(library, tmp_path):  # noqa: F811
    identifier = project_with(library, tmp_path / "work", {".env": BOTH})
    connect(library, identifier)
    path, token = tmp_path / "work/app/.env", library.project_token(identifier)
    path.write_text(path.read_text().replace(f"OPENAI_API_KEY={token}\n", ""))
    library.scan_file(str(path))
    kept = library.kept_file(library.projects()[0]["files"][0]["id"])["content"]
    assert OPENAIS[0] not in kept and f"ANTHROPIC_API_KEY={CLAUDES[0]}" in kept
    assert wiring.disconnect(library, identifier)["missed"] == [".env"]
    assert path.read_text() == f"ANTHROPIC_API_KEY={CLAUDES[0]}\n"


# --- The recovery file --------------------------------------------------------------------------


@pytest.fixture
def lost(tmp_path):
    """A connected folder ``shop`` of a lost installation: (folder, token, recovery file)."""
    old = Library(Store(tmp_path / "old"))
    old.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    write(tmp_path / "code/shop/.env", ENV)
    old.scan_folder(old.add_folder(str(tmp_path / "code"))["id"])
    identifier = old.projects()[0]["id"]
    old.update_project(identifier, {"owner": "Acme"})
    connect(old, identifier)
    content = export(old.store, "long passphrase")
    token = old.project_token(identifier)
    old.store.close()
    return tmp_path / "code/shop", token, content


@pytest.mark.parametrize("before", ["the same folder", "another shop", "nothing"])
def test_restore_brings_back_connected_projects_after_a_scan(tmp_path, lost, before):
    folder, token, content = lost
    new = Library(Store(tmp_path / "new"))
    if before == "another shop":
        write(tmp_path / "other/shop/.env", f"SERPER_API_KEY={SERPER}\n")
    if before != "nothing":
        root = tmp_path / ("other" if before == "another shop" else "code")
        new.scan_folder(new.add_folder(str(root))["id"])
    new.store.close()
    restore(tmp_path / "new", content, "long passphrase")
    restore(tmp_path / "new", content, "long passphrase")  # twice does no harm
    new = Library(Store(tmp_path / "new"))
    project = new.project_for_token(token)
    assert project["path"] == str(folder) and project["owner"] == "Acme"
    slugs = [p["slug"] for p in new.projects()]
    assert len(slugs) == len(set(slugs)) == (2 if before == "another shop" else 1)
    assert wiring.disconnect(new, project["id"]) == {"files": 1, "missed": [], "left": []}
    assert (folder / ".env").read_text() == ENV


# --- Use another key ----------------------------------------------------------------------------


def shown(plan):
    return [(s["old"], s["new"]) for change in plan.changes for s in change.shown]


def test_only_the_lines_of_the_key_are_replaced(library, tmp_path):  # noqa: F811
    path = tmp_path / "work/app/.env"
    text = (
        "NODE_ENV=staging\nADMIN_USER=admin\nADMIN_PASSWORD=staging\nDB_USER=admin\n"
        "APP_ROLE=admin\nBUCKET=files.staging.example.com\n"
    )
    project_with(library, tmp_path / "work", {".env": text}, None)
    old = library.all_keys()[0]["id"]
    new = library.add_secret(
        name="New", value="c0rrect horse#1", username="root2", note=None, owner=None
    )
    plan = wiring.plan_replace(library, old, new)
    wiring.replace(library, old, new, plan.version(library))
    assert path.read_text() == text.replace("ADMIN_USER=admin", "ADMIN_USER=root2").replace(
        "ADMIN_PASSWORD=staging", "ADMIN_PASSWORD='c0rrect horse#1'"
    )
    assert values(path)["ADMIN_PASSWORD"] == "c0rrect horse#1" and plan.kept == []


def test_a_user_name_somewhere_else_is_pointed_out(library, tmp_path):  # noqa: F811
    text = "MAIL_PASSWORD=Tr0ub4dor\nMAIL_SENDER_LOGIN=admin\n"
    project_with(library, tmp_path / "work", {".env": text}, None)
    old = library.all_keys()[0]["id"]
    library.update_key(old, {"username": "admin"})
    new = library.add_secret(
        name="N", value="c0rrect-horse", username="root2", note=None, owner=None
    )
    plan = wiring.plan_replace(library, old, new)
    assert len(shown(plan)) == 1
    assert [(k["name"], "admin" in k["reason"]) for k in plan.kept] == [("MAIL_SENDER_LOGIN", True)]


def test_the_preview_hides_secrets_in_comments(library, tmp_path):  # noqa: F811
    old_one, password = fake("sk" + "-proj-", 90), "hunter" + "2222"
    text = f"OPENAI_API_KEY={OPENAIS[0]} # before: {old_one} me@example.com password {password}\n"
    identifier = project_with(library, tmp_path / "work", {".env": text})
    added = library.add_pasted(read_pasted(OPENAIS[1]))["added"][0]
    ids = {library.reveal(k["id"]): k["id"] for k in library.all_keys()}
    library.update_key(added, {"owner": library.key(ids[OPENAIS[0]])["owner"]})
    replaced = shown(wiring.plan_replace(library, ids[OPENAIS[0]], added))
    planned = shown(wiring.plan_connect(library, identifier, SITE))
    assert replaced and planned
    for old, new in replaced + planned:
        assert old_one not in f"{old}{new}" and password not in f"{old}{new}"
    assert replaced[0][0].endswith("  # …") and replaced[0][0].startswith("OPENAI_API_KEY=sk-")


def test_settings_of_tools_are_never_written(library, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "work")
    token = fake("npm" + "_", 36)
    path = write(tmp_path / "work/.npmrc", f"//registry.npmjs.org/:_authToken={token}\n")
    library.scan_folder(library.add_folder(str(tmp_path / "work"))["id"])
    old = library.all_keys()[0]["id"]
    added = library.add_pasted(read_pasted(fake("npm" + "_", 35) + "z"))["added"][0]
    plan = wiring.plan_replace(library, old, added)
    assert not plan.changes and "by hand" in plan.kept[0]["reason"] and token in path.read_text()
