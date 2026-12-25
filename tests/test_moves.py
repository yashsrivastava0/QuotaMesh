"""Projects whose folder was moved, renamed or deleted. Synthetic keys only."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from test_library import SERPER, by_service, write
from test_library_api import client_for
from test_proxy import OPENAIS
from test_recognize import fake
from test_wiring import connect, library  # noqa: F401

from quotamesh import wiring
from quotamesh.app import create_app

STRIPE = fake("sk" + "_live_", 24)
CONFIG = '[remote "origin"]\n\turl = git@github.com:acme/shop.git\n'


@pytest.fixture
def code(tmp_path, library):  # noqa: F811
    """A folder with the project ``shop``: (folder, a function that scans it)."""
    folder = tmp_path / "code"
    write(folder / "shop/.env", f"OPENAI_API_KEY={OPENAIS[0]}\nPORT=1\n")
    write(folder / "shop/src/pay.js", f'const stripe = Stripe("{STRIPE}")\n')
    write(folder / "other/.env", f"SERPER_API_KEY={SERPER}\n")
    for file in folder.rglob("*"):
        os.utime(file, (1_600_000_000, 1_600_000_000))
    number = library.add_folder(str(folder))["id"]

    def scan():
        library.scan_folder(number)
        with library.store.connection() as conn:
            # The files here are new, so the scans are put after them instead.
            later = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
            conn.execute("UPDATE folders SET read_at=?", (later,))

    scan()
    return folder, scan


def project(library, name):  # noqa: F811
    return next(p for p in library.projects() if p["name"] == name)


@pytest.mark.parametrize("how", ["git", "text", "both"])
def test_a_renamed_project_keeps_what_was_said_about_it(library, code, how):  # noqa: F811
    folder, scan = code
    if how != "text":
        write(folder / "shop/.git/config", CONFIG)
        scan()
    old = project(library, "shop")
    library.update_project(old["id"], {"owner": "Acme", "paid_monthly_cap_usd": 5})
    write(folder / "shop/.env", f"OPENAI_API_KEY={OPENAIS[0]}\nPORT=2\n")
    scan()
    (folder / "shop").rename(folder / "store")
    if how == "git":  # changed on the way, so only the address tells
        write(folder / "store/.env", f"OPENAI_API_KEY={OPENAIS[0]}\nPORT=3\n")
    scan()
    assert {p["name"] for p in library.projects()} == {"store", "other"}
    new = project(library, "store")
    assert new["owner"] == "Acme" and new["monthly_limit_usd"] == 5 and not new["gone"]
    assert [(f["file"], f["versions"], f["missing"]) for f in new["files"]] == [
        (".env", 3 if how == "git" else 2, False)
    ]
    # Also the key in code, although the times of the file are old.
    assert len(new["keys"]) == 2
    for service, file in (("openai", ".env"), ("stripe", "src/pay.js")):
        places = by_service(library)[service]["places"]
        assert [(p["project"], p["file"], p["gone"]) for p in places] == [("store", file, False)]
    # And back again under the first name, with a name of its own this time.
    library.update_project(new["id"], {"name": "Shop of Acme", "owner": "Globex"})
    (folder / "store").rename(folder / "shop")
    scan()
    assert project(library, "Shop of Acme")["owner"] == "Globex"
    assert len(library.projects()) == 2


def test_a_moved_project_stays_connected(library, code):  # noqa: F811
    folder, scan = code
    old = project(library, "shop")
    library.update_project(old["id"], {"owner": "Acme"})
    connect(library, old["id"])
    token = library.project_token(old["id"])
    (folder / "clients").mkdir()
    (folder / "shop").rename(folder / "clients/shop")
    scan()
    moved = project(library, "shop")
    assert moved["connected_at"] and moved["owner"] == "Acme" and moved["id"] != old["id"]
    assert library.project_for_token(token)["id"] == moved["id"]
    place = by_service(library)["openai"]["places"][0]
    assert place["connected"] and not place["gone"] and len(library.projects()) == 2
    assert wiring.disconnect(library, moved["id"]) == {"files": 1, "missed": [], "left": []}
    text = (folder / "clients/shop/.env").read_text()
    assert text == f"OPENAI_API_KEY={OPENAIS[0]}\nPORT=1\n"


def test_a_project_only_known_by_its_code_is_found_again(library, code):  # noqa: F811
    folder, scan = code
    (folder / "shop/.env").unlink()
    write(folder / "shop/package.json", "{}")
    scan()
    (folder / "shop").rename(folder / "store")
    scan()
    places = by_service(library)["stripe"]["places"]
    assert [(p["file"], p["gone"]) for p in places if not p["gone"]] == [("src/pay.js", False)]


@pytest.mark.parametrize("connected", [False, True])
def test_a_new_root_takes_over_its_part(library, code, connected):  # noqa: F811
    folder, scan = code
    write(folder / "big/one/.env", f"OPENAI_API_KEY={OPENAIS[1]}\n")
    scan()
    library.update_project(project(library, "one")["id"], {"owner": "Acme"})
    if connected:
        connect(library, project(library, "one")["id"])
    write(folder / "big/package.json", "{}")
    scan()
    assert {p["name"] for p in library.projects()} == {"shop", "other", "big"}
    big = project(library, "big")
    assert big["owner"] == "Acme" and bool(big["connected_at"]) == connected
    assert [(f["file"], f["versions"]) for f in big["files"]] == [("one/.env", 1)]
    if connected:
        assert wiring.disconnect(library, big["id"])["left"] == []
        assert (folder / "big/one/.env").read_text() == f"OPENAI_API_KEY={OPENAIS[1]}\n"


def test_parts_of_different_owners_are_not_mixed(library, code):  # noqa: F811
    folder, scan = code
    for number, name in enumerate(("one", "two")):
        write(folder / f"big/{name}/.env", f"OPENAI_API_KEY={OPENAIS[number + 1]}\n")
    scan()
    library.update_project(project(library, "one")["id"], {"owner": "Acme"})
    library.update_project(project(library, "two")["id"], {"owner": "Globex"})
    write(folder / "big/package.json", "{}")
    scan()
    assert project(library, "big")["owner"] is None
    assert project(library, "one")["owner"] == "Acme"
    library.forget_project(project(library, "one")["id"])
    assert "one" not in {p["name"] for p in library.projects()}


def test_a_copy_or_an_unrelated_project_gets_nothing(library, code):  # noqa: F811
    folder, scan = code
    library.update_project(project(library, "shop")["id"], {"owner": "Acme"})
    write(folder / "copy/.env", f"OPENAI_API_KEY={OPENAIS[0]}\nPORT=1\n")  # shop is still there
    scan()
    assert project(library, "copy")["owner"] is None
    (folder / "shop/.env").unlink()
    (folder / "shop/src/pay.js").unlink()
    (folder / "shop/src").rmdir()
    (folder / "shop").rmdir()
    write(folder / "new/.env", f"OPENAI_API_KEY={OPENAIS[1]}\n")
    scan()
    assert project(library, "new")["owner"] is None and project(library, "shop")["gone"]


async def test_a_deleted_project_can_be_forgotten(tmp_path):
    app = create_app(tmp_path / "data", allow_test_host=True)
    library = app.state.library  # noqa: F811
    async with client_for(app) as browser:
        await browser.get("/bootstrap", params={"token": app.state.bootstrap_token})
        write(tmp_path / "code/shop/.env", f"OPENAI_API_KEY={OPENAIS[0]}\n")
        write(tmp_path / "code/other/.env", f"SERPER_API_KEY={SERPER}\n")
        folder = library.add_folder(str(tmp_path / "code"))["id"]
        library.scan_folder(folder)
        shop = project(library, "shop")
        refused = await browser.delete(f"/api/projects/{shop['id']}")
        assert refused.status_code == 400 and "still in its folder" in refused.text
        (tmp_path / "code").rename(tmp_path / "unplugged")
        refused = await browser.delete(f"/api/projects/{shop['id']}")
        assert refused.status_code == 400 and "may come back" in refused.text
        assert not project(library, "shop")["gone"]
        (tmp_path / "unplugged").rename(tmp_path / "code")
        (tmp_path / "code/shop/.env").unlink()
        (tmp_path / "code/shop").rmdir()
        library.scan_folder(folder)
        assert (await browser.delete(f"/api/projects/{shop['id']}")).status_code == 200
        assert (await browser.delete(f"/api/projects/{shop['id']}")).status_code == 404
        assert [p["name"] for p in library.projects()] == ["other"]
        assert library.reveal(by_service(library)["openai"]["id"]) == OPENAIS[0]
        with library.store.connection() as conn:
            rows = conn.execute("SELECT count(*) FROM env_files WHERE project_id=?", (shop["id"],))
            assert rows.fetchone()[0] == 0
        # The same folder can be used again, as a new project.
        write(tmp_path / "code/shop/.env", f"OPENAI_API_KEY={OPENAIS[0]}\n")
        library.scan_folder(folder)
        assert project(library, "shop")["owner"] is None
