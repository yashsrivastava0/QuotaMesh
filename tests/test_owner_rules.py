"""Who pays, by folder: new and ownerless projects follow the rule, chosen owners stay."""

import pytest
from test_recognize import fake

from quotamesh.library import Library, LibraryError
from quotamesh.store import Store


@pytest.fixture
def library(tmp_path):
    store = Store(tmp_path / "data")
    yield Library(store)
    store.close()


def key():
    return fake("sk-" + "proj-", 100)


def project(root, value):
    root.mkdir(parents=True)
    (root / "package.json").write_text("{}")
    (root / ".env").write_text(f"OPENAI_API_KEY={value}\n")


def scan(library, folder):
    library.scan_folder(library.add_folder(str(folder))["id"])


def owners(library):
    return {p["name"]: p["owner"] for p in library.projects()}


def test_a_rule_names_the_payer_of_projects_found_later(tmp_path, library):
    (tmp_path / "work").mkdir()
    library.set_owner_rule(str(tmp_path / "work"), "Company")
    project(tmp_path / "work" / "shop", key())
    scan(library, tmp_path / "work")
    assert owners(library) == {"shop": "Company"}
    assert [key["owner"] for key in library.all_keys()] == ["Company"]


def test_the_longest_folder_wins_and_a_chosen_owner_stays(tmp_path, library):
    project(tmp_path / "work" / "shop", key())
    project(tmp_path / "work" / "mine" / "blog", key())
    project(tmp_path / "work" / "client", key())
    scan(library, tmp_path / "work")
    client = next(p for p in library.projects() if p["name"] == "client")
    library.update_project(client["id"], {"owner": "Client"})
    assert library.set_owner_rule(str(tmp_path / "work"), "Company") == 2
    assert owners(library) == {"shop": "Company", "blog": "Company", "client": "Client"}
    assert library.owner_for(tmp_path / "work" / "mine" / "blog") == "Company"
    library.set_owner_rule(str(tmp_path / "work" / "mine"), "Me")
    assert library.owner_for(tmp_path / "work" / "mine" / "blog") == "Me"


def test_a_rule_can_be_removed_and_needs_a_real_folder(tmp_path, library):
    (tmp_path / "work").mkdir()
    library.set_owner_rule(str(tmp_path / "work"), "Company")
    library.set_owner_rule(str(tmp_path / "work"), None)
    assert library.owner_rules() == []
    with pytest.raises(LibraryError):
        library.set_owner_rule("relative/path", "Company")
    with pytest.raises(LibraryError):
        library.set_owner_rule(str(tmp_path / "missing"), "Company")


def test_the_project_around_a_folder_is_found(tmp_path, library):
    project(tmp_path / "work" / "shop", key())
    (tmp_path / "work" / "shop" / "src").mkdir()
    scan(library, tmp_path / "work")
    assert library.project_at(tmp_path / "work" / "shop" / "src")["name"] == "shop"
    assert library.project_at(tmp_path) is None
