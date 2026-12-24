"""IDs, tags, accounts, end dates, kept .env files and the tools' own settings."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_catalogue import UPPER, token
from test_library import by_service, write
from test_recognize import CLAUDE, GOOGLE, HEX, OPENAI, fake

from quotamesh import tools, wiring
from quotamesh.check import Result
from quotamesh.envfile import assignments
from quotamesh.gitinfo import remote, tracked
from quotamesh.library import Library, LibraryError
from quotamesh.scan import read_file, read_pasted
from quotamesh.store import Store

STRIPE = fake("sk" + "_live_", 30)
GITHUB = fake("gh" + "p_", 36)


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setattr(Path, "home", lambda: path)
    return path


@pytest.fixture
def library(tmp_path, home):
    return Library(Store(tmp_path / "data"))


@pytest.fixture
def shop(home):
    root = home / "code/shop"
    (root / ".git").mkdir(parents=True)
    write(
        root / ".env",
        "# rahul@example.com password: Tr0ub4dor&3\n"
        f"ANTHROPIC_API_KEY={CLAUDE}\n"
        f"STRIPE_SECRET_KEY={STRIPE}\n"
        f"NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY={fake('pk' + '_live_', 24)}\n"
        "GOOGLE_CLOUD_PROJECT=my-shop-prod\n"
        f"GITHUB_CLIENT_SECRET={fake('', 40, HEX)}\n",
    )
    link = {"projectId": fake("prj_", 28), "orgId": fake("team_", 24)}
    write(root / ".vercel/project.json", json.dumps(link))
    write(root / "web/.env.local", "API_URL=http://localhost\n")
    return root


def exact(path):
    """The text with its own line ends, which are different on Windows."""
    return path.read_bytes().decode("utf-8")


def scan(library, folder, **options):
    known = {f["path"]: f["id"] for f in library.folders()}
    identifier = known.get(str(folder)) or library.add_folder(str(folder))["id"]
    return library.scan_folder(identifier, **options)


def only(library, service):
    return next(k for k in library.all_keys() if k["service"] == service and k["kind"] != "id")


# --- IDs -------------------------------------------------------------------------------------


def test_ids_are_saved_beside_the_keys_but_not_counted(library, shop):
    result = scan(library, shop.parent)
    assert result["keys"] == 3 and result["new"] == 3  # Claude, Stripe, GitHub
    ids = {k["label"]: k for k in library.all_keys() if k["kind"] == "id"}
    assert set(ids) == {
        "Stripe · Public key",
        "Google Cloud · Project",
        "Vercel · Project ID",
        "Vercel · Team ID",
    }
    assert ids["Google Cloud · Project"]["hint"] == "my-shop-prod"  # not secret, so readable
    assert all(k["state"] == "stored" and not k["checkable"] for k in ids.values())
    assert set(ids["Stripe · Public key"]["tags"]) == {"Live", "Public"}
    project = library.projects()[0]
    assert len(project["keys"]) == 3 and len(project["ids"]) == 4
    assert library.events()[0]["detail"] == "3 keys in code"


def test_an_id_never_serves_a_connected_project(library, shop):
    scan(library, shop.parent)
    project = library.projects()[0]
    library.update_project(project["id"], {"owner": "Company"})
    row = library.project(project["id"])
    assert [k["kind"] for k in library.keys_for(row, "stripe")] == ["payments"]
    assert library.keys_for(row, "vercel") == []


# --- Accounts ----------------------------------------------------------------------------------


def test_the_comment_above_a_key_gives_its_account(library, shop):
    scan(library, shop.parent)
    claude = by_service(library)["anthropic"]
    assert claude["email"] == "rahul@example.com" and claude["note"] is None
    login = next(k for k in library.all_keys() if k["id"] == claude["login"]["id"])
    assert (login["kind"], login["username"]) == ("password", "rahul@example.com")
    assert library.reveal(login["id"]) == "Tr0ub4dor&3"
    # A second look changes nothing, and removing the login unlinks it.
    count = len(library.all_keys())
    scan(library, shop.parent)
    assert len(library.all_keys()) == count
    library.remove_key(login["id"])
    assert by_service(library)["anthropic"]["login"] is None


def test_email_password_tags_and_end_date_can_be_entered(library):
    identifier = library.add_pasted(read_pasted(OPENAI))["added"][0]
    library.update_key(
        identifier,
        {
            "email": " team@example.com ",
            "password": "Tr0ub4dor&3",
            "tags": ["Office", "office", " client A ", ""],
            "expires": "2027-01-31",
        },
    )
    key = by_service(library)["openai"]
    assert key["email"] == "team@example.com" and key["tags"] == ["Office", "client A"]
    assert key["expires_at"] == "2027-02-01T00:00:00+00:00" and key["expires_source"] == "entered"
    login = next(k for k in library.all_keys() if k["id"] == key["login"]["id"])
    assert login["username"] == "team@example.com" and login["label"] == "OpenAI login"
    with pytest.raises(LibraryError, match="year-month-day"):
        library.update_key(identifier, {"expires": "soon"})
    library.update_key(identifier, {"password": None, "expires": None})
    key = by_service(library)["openai"]
    assert key["login"] is None and key["expires_at"] is None


def test_two_logins_may_share_one_password(library):
    typed = {"value": "Tr0ub4dor&3", "note": None, "owner": None}
    first = library.add_secret(name="Vercel", username="a@example.com", **typed)
    second = library.add_secret(name="Render", username="b@example.com", **typed)
    with pytest.raises(LibraryError, match="already saved"):
        library.add_secret(name="Again", username="A@example.com", **typed)
    assert first != second
    assert [k["reused"] for k in library.all_keys()] == [1, 1]
    with pytest.raises(LibraryError, match="another entry"):
        library.update_key(second, {"username": "a@example.com"})
    library.update_key(second, {"value": "another-password"})
    assert library.reveal(second) == "another-password"
    assert [k["reused"] for k in library.all_keys()] == [0, 0]


def test_a_value_from_a_file_is_changed_in_the_file(library, shop):
    scan(library, shop.parent)
    with pytest.raises(LibraryError, match="project's file"):
        library.update_key(only(library, "stripe")["id"], {"value": "x" * 40})


def test_a_check_records_the_account_and_the_end_date(library):
    identifier = library.add_pasted(read_pasted(GITHUB))["added"][0]
    digest = library.key(identifier)["digest"]
    soon = (datetime.now(UTC) + timedelta(days=5)).isoformat()
    account = {"name": "octo", "email": "o@example.com"}
    library.record_check(identifier, digest, Result("working", account=account, expires=soon))
    key = by_service(library)["github"]
    assert key["account"]["name"] == "octo" and key["state"] == "working"
    assert (key["expires_at"], key["expires_source"]) == (soon, "service")
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    library.record_check(identifier, digest, Result("working", expires=past))
    assert by_service(library)["github"]["state"] == "expired"


def test_an_expired_key_is_not_used_and_tells_so(library):
    old = token(exp=1700000000, iss="acme")
    library.add_pasted(read_pasted(f"MISTRAL_API_KEY={fake('', 32)}\nACME_TOKEN={old}"))
    acme = next(k for k in library.all_keys() if k["service"] == "unknown")
    assert acme["state"] == "expired" and acme["expires_source"] == "value"


def test_secrets_without_a_fitting_check_are_only_saved(library, shop):
    scan(library, shop.parent)
    github = only(library, "github")
    assert github["state"] == "stored" and not github["checkable"]
    assert github["id"] not in library.checkable() + library.due_checks()
    assert library.prepare_check(github["id"], manual=True) is None
    assert only(library, "stripe")["id"] in library.checkable()


# --- Many keys at once ---------------------------------------------------------------------------


def test_several_keys_are_changed_together(library, shop):
    scan(library, shop.parent)
    ids = [only(library, s)["id"] for s in ("anthropic", "stripe")]
    library.update_keys(ids, {"owner": "Company", "add_tags": ["Office"], "remove_tags": ["live"]})
    keys = by_service(library)
    assert keys["anthropic"]["owner"] == "Company" and keys["anthropic"]["tags"] == ["Office"]
    assert only(library, "stripe")["tags"] == ["Office"]


def test_saved_keys_become_env_lines_that_read_back(library, shop):
    scan(library, shop.parent)
    key_id = fake("AK" + "IA", 16, UPPER)
    aws = library.add_pasted(
        read_pasted(f"AWS_ACCESS_KEY_ID={key_id}\nAWS_SECRET_ACCESS_KEY={fake('', 40)}")
    )["added"]
    typed = library.add_secret(
        name="Shop admin", value='it\'s "odd" #1 \\ $x', username="me", note=None, owner=None
    )
    claude, loose = by_service(library)["anthropic"]["id"], library.add_pasted(read_pasted(OPENAI))
    text = library.as_env([claude, *aws, typed, *loose["added"]])
    values = {i.name: i.value.reveal() for i in assignments(text)}
    assert values == {
        "ANTHROPIC_API_KEY": CLAUDE,
        "AWS_ACCESS_KEY_ID": key_id,
        "AWS_SECRET_ACCESS_KEY": fake("", 40),
        "SHOP_ADMIN": 'it\'s "odd" #1 \\ $x',
        "OPENAI_API_KEY": OPENAI,
    }


CHROME = """name,url,username,password,note
github.com,https://github.com/session,octo@example.com,Tr0ub4dor&3,
Shop admin,https://shop.example.com/admin?x=1,admin,"with, comma",second floor
blog.example.com,https://blog.example.com/,octo@example.com,Tr0ub4dor&3,
empty,https://empty.example.com/,me,,
"""


def test_passwords_exported_from_a_browser_are_added_by_website(library):
    result = library.add_pasted(read_pasted(CHROME), "Mine")
    assert len(result["added"]) == 3 and not result["existing"]
    keys = {key["label"]: key for key in library.all_keys()}
    assert set(keys) == {"github.com", "Shop admin", "blog.example.com"}
    github, shop = keys["github.com"], keys["Shop admin"]
    assert (github["email"], github["site"]) == ("octo@example.com", "https://github.com")
    assert (shop["username"], shop["note"]) == ("admin", "second floor")
    assert library.reveal(shop["id"]) == "with, comma"
    # The same email and password on two websites are two logins, and that is worth a warning.
    assert github["reused"] == 1 and keys["blog.example.com"]["reused"] == 1
    assert library.add_pasted(read_pasted(CHROME))["added"] == []
    with pytest.raises(LibraryError, match="website's address"):
        library.update_key(shop["id"], {"site": "javascript:alert(1)"})


@pytest.mark.parametrize(
    "head,row",
    [
        ('"url","username","password","httpRealm"', '"https://a.example.com","me","pw-12345",""'),
        ("Title,Url,Username,Password,OTPAuth", "Acme,https://a.example.com,me,pw-12345,"),
        (
            "folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,login_password",
            ",,login,Acme,,,0,https://a.example.com,me,pw-12345",
        ),
        ("url,username,password,totp,extra,name", "https://a.example.com,me,pw-12345,,,Acme"),
    ],
)
def test_exports_of_other_password_managers_are_read(head, row):
    found = read_pasted(f"\ufeff{head}\r\n{row}\r\n").found[0]
    assert (found.username, found.value.reveal()) == ("me", "pw-12345")
    assert found.site == "https://a.example.com" and found.label in {"Acme", "a.example.com"}


def test_many_new_entries_are_one_line_of_news(library):
    rows = "".join(f"s{n},https://s{n}.example.com,me,password-{n}\n" for n in range(9))
    library.add_pasted(read_pasted("name,url,username,password\n" + rows))
    assert [e["detail"] for e in library.events()] == ["9 entries added"]


def test_an_end_date_is_announced_once(library, shop):
    scan(library, shop.parent)
    now = datetime.now(UTC)
    library.update_key(
        only(library, "anthropic")["id"], {"expires": f"{now + timedelta(3):%Y-%m-%d}"}
    )
    last, _ = library.news(None)
    for _ in range(2):
        library.note_endings()
    last, text = library.news(last)
    assert text == "Claude expires within a week." and library.news(last)[1] is None
    library.note_endings(now + timedelta(days=10))
    library.event("empty", only(library, "stripe")["id"])
    assert library.news(last)[1] == "2 keys need attention: Claude, Stripe."


# --- Code and Git ----------------------------------------------------------------------------------


def test_keys_in_code_are_found_once_and_followed(library, shop):
    code = write(shop / "src/app.js", f'const key = "{GITHUB}";\n')
    write(shop / "src/other.js", "const x = 1;\n")
    scan(library, shop.parent)
    place = next(k for k in library.all_keys() if k["hint"].startswith("ghp"))["places"][0]
    assert (place["file"], place["code"], place["name"]) == ("src/app.js", True, "key")
    # Unchanged code is not read again, and stays known.
    os.utime(code, (1_700_000_000, 1_700_000_000))
    scan(library, shop.parent)
    assert str(code) in library.known_files()
    code.write_text("const key = process.env.KEY;\n")
    library.scan_file(str(code))
    assert str(code) not in library.known_files()
    code.write_text(f'const key = "{GITHUB}";\n')
    scan(library, shop.parent, everything=True)
    assert str(code) in library.known_files()
    code.unlink()
    scan(library, shop.parent)
    assert str(code) not in library.known_files()
    library.store.set_setting("scan_code", "0")
    write(shop / "src/app.js", f'const key = "{GITHUB}";\n')
    scan(library, shop.parent, everything=True)
    assert str(code) not in library.known_files()


@pytest.mark.skipif(not any(Path(p, "git").exists() for p in os.get_exec_path()), reason="no Git")
def test_files_in_git_are_marked(library, home):
    root = home / "code/app"
    write(root / ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    write(root / ".env.local", f"GEMINI_API_KEY={GOOGLE}\n")

    def git(*arguments):
        subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True)

    git("init", "-q")
    git("remote", "add", "origin", "https://user:secret-token@github.com/Acme/Shop.git")
    git("config", "user.email", "dev@example.com")
    git("add", ".env")
    assert tracked(root) == {".env"} and remote(root) == "github.com/acme/shop"
    scan(library, root.parent)
    keys = by_service(library)
    assert keys["anthropic"]["places"][0]["tracked"] and not keys["gemini"]["places"][0]["tracked"]
    project = library.projects()[0]
    assert (project["remote"], project["git_email"]) == ("github.com/acme/shop", "dev@example.com")


@pytest.mark.parametrize(
    "address,expected",
    [
        ("git@github.com:Acme/Shop.git", "github.com/acme/shop"),
        ("ssh://git@github.com:22/acme/shop.git", "github.com/acme/shop"),
        ("https://gitlab.example.com/a/b/c", "gitlab.example.com/a/b/c"),
        ("../other", None),
        ("", None),
    ],
)
def test_git_addresses_are_the_same_for_every_way_to_clone(tmp_path, address, expected):
    write(tmp_path / ".git/config", f'[remote "origin"]\n\turl = {address}\n')
    assert remote(tmp_path) == expected
    assert tracked(tmp_path) == frozenset()


# --- Kept .env files --------------------------------------------------------------------------------


def files(library):
    return {f["file"]: f for p in library.projects() for f in p["files"]}


def test_env_files_are_kept_encrypted_with_their_versions(library, shop):
    scan(library, shop.parent)
    kept = files(library)
    assert set(kept) == {".env", "web/.env.local"}  # also the one without a key
    assert library.kept_file(kept[".env"]["id"])["content"] == exact(shop / ".env")
    database = (library.store.data_dir / "quotamesh.db").read_bytes()
    assert CLAUDE.encode() not in database and b"GITHUB_CLIENT_SECRET=" not in database
    for number in range(12):
        (shop / ".env").write_text(f"ANTHROPIC_API_KEY={CLAUDE}\nN={number}\n")
        library.scan_file(str(shop / ".env"))
    versions = library.file_versions(files(library)[".env"]["id"])
    assert len(versions) == 10 and versions[0]["current"] and not versions[1]["current"]
    assert library.kept_file(versions[1]["id"])["content"].splitlines()[-1] == "N=10"


def test_a_missing_env_file_is_put_back_and_never_overwritten(library, shop):
    scan(library, shop.parent)
    text = exact(shop / ".env")
    identifier = files(library)[".env"]["id"]
    with pytest.raises(LibraryError, match="already exists"):
        library.put_back(identifier)
    (shop / ".env").unlink()
    library.scan_file(str(shop / ".env"))
    assert files(library)[".env"]["missing"] is True
    library.put_back(identifier)
    assert exact(shop / ".env") == text and not files(library)[".env"]["missing"]
    if os.name != "nt":
        assert (shop / ".env").stat().st_mode & 0o777 == 0o600


def test_the_env_file_of_a_deleted_project_comes_back_in_a_new_folder(library, shop, tmp_path):
    scan(library, shop.parent)
    text = exact(shop / ".env")
    shutil.rmtree(shop)
    scan(library, shop.parent)
    project = next(p for p in library.projects() if p["name"] == shop.name)
    assert not project["exists"] and all(file["missing"] for file in project["files"])
    again = tmp_path / "fresh-clone"
    again.mkdir()
    library.put_back(files(library)[".env"]["id"], str(again))
    assert exact(again / ".env") == text
    assert "fresh-clone" in {p["name"] for p in library.projects() if p["exists"]}


def test_a_kept_file_cannot_leave_its_folder(library, shop, tmp_path):
    scan(library, shop.parent)
    identifier = files(library)[".env"]["id"]
    for bad in ("../../evil.env", "../.ssh/authorized_keys", "src/app.js"):
        with library.store.connection() as conn:
            conn.execute("UPDATE env_files SET file=? WHERE id=?", (bad, identifier))
        with pytest.raises(LibraryError, match="cannot be put there"):
            library.put_back(identifier)


def test_the_copy_of_a_connected_file_has_the_real_lines(library, shop):
    scan(library, shop.parent)
    original = exact(shop / ".env")
    project = library.projects()[0]["id"]
    library.update_project(project, {"owner": "Company"})
    library.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    site = "http://127.0.0.1:8787"
    plan = wiring.plan_connect(library, project, site)
    wiring.connect(library, project, site, plan.version(library))
    assert exact(shop / ".env") != original
    assert library.kept_file(files(library)[".env"]["id"])["content"] == original
    assert files(library)[".env"]["versions"] == 1

    # Put back, the file no longer goes through QuotaMesh, so the project must not say it does.
    (shop / ".env").unlink()
    library.scan_file(str(shop / ".env"))
    assert library.project(project)["connected_at"]
    _, disconnected = library.put_back(files(library)[".env"]["id"])
    assert disconnected and exact(shop / ".env") == original
    assert library.projects()[0]["connected_at"] is None
    assert library.projects()[0]["connections"] == []
    plan = wiring.plan_connect(library, project, site)
    wiring.connect(library, project, site, plan.version(library))
    wiring.disconnect(library, project)
    assert exact(shop / ".env") == original


# --- Tools on this computer -----------------------------------------------------------------------


def test_tool_files_are_read_only_after_permission(library, home):
    key_id = fake("AK" + "IA", 16, UPPER)
    write(
        home / ".aws/credentials",
        f"[default]\naws_access_key_id = {key_id}\naws_secret_access_key = {fake('', 40)}\n",
    )
    write(home / ".npmrc", f"//registry.npmjs.org/:_authToken={fake('npm' + '_', 36)}\n")
    write(home / ".zshrc", f'export OPENAI_API_KEY="{OPENAI}"\nalias ll="ls -l"\n')
    write(home / ".config/hcloud/cli.toml", f'[[contexts]]\nname = "x"\ntoken = "{fake("", 64)}"\n')
    write(home / ".kaggle/kaggle.json", json.dumps({"username": "octo", "key": fake("", 32, HEX)}))
    write(home / ".cache/huggingface/token", fake("hf" + "_", 34))
    session = {
        "OPENAI_API_KEY": None,
        "tokens": {"access_token": token(sub="x"), "refresh_token": "rt_x"},
    }
    write(home / ".codex/auth.json", json.dumps(session))
    subscription = {"claudeAiOauth": {"accessToken": fake("sk-ant-" + "oat01-", 90)}}
    write(home / ".claude.json", json.dumps(subscription))
    write(home / ".ssh/id_ed25519", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n")
    assert library.scan_tools()["keys"] == 0 and not library.all_keys()

    library.store.set_setting("tool_files", "1")
    assert library.scan_tools()["keys"] == 6
    keys = by_service(library)
    assert set(keys) == {"aws", "npm", "openai", "hetzner", "kaggle", "huggingface"}
    assert keys["aws"]["username"] == key_id and keys["kaggle"]["username"] == "octo"
    assert keys["aws"]["places"][0]["file"] == ".aws/credentials"
    project = library.projects()[0]
    assert project["name"] == "This computer" and project["computer"]
    with pytest.raises(LibraryError, match="project folders"):
        wiring.plan_connect(library, project["id"], "http://127.0.0.1:8787")

    # A changed file is read in its own format, and its key goes when it is removed there.
    write(home / ".npmrc", "save-exact=true\n")
    library.scan_file(str(home / ".npmrc"))
    assert by_service(library)["npm"]["places"][0]["gone"]
    # Adding the home as a folder does not take them over.
    scan(library, home)
    assert not by_service(library)["aws"]["places"][0]["gone"]
    library.forget_tools()
    assert all(p["gone"] for k in library.all_keys() for p in k["places"])


def test_the_settings_of_claude_code_and_codex_are_read(library, home):
    login = fake("sk-ant-" + "oat01-", 90)
    settings = {
        "env": {"ANTHROPIC_API_KEY": CLAUDE, "CLAUDE_CODE_OAUTH_TOKEN": login},
        "apiKeyHelper": "print-the-key-2024.sh",
        "permissions": {"allow": [f"Bash(STRIPE_API_KEY={STRIPE} stripe events list:*)"]},
    }
    write(home / ".claude/settings.json", json.dumps(settings))
    write(
        home / ".codex/config.toml",
        'model = "gpt-5"\n[mcp_servers.github]\nbearer_token_env_var = "GITHUB_PRIVATE_TOKEN"\n'
        f'env = {{ GITHUB_TOKEN = "{GITHUB}" }}\nenv_http_headers = {{ X-Api-Key = "MY_API_KEY_1" }}\n'
        f'[mcp_servers.linear.http_headers]\nAuthorization = "Bearer {fake("lin" + "_api_", 40)}"\n'
        '[model_providers.acme]\nenv_key = "ACME_PRIVATE_API_KEY"\n',
    )
    library.store.set_setting("tool_files", "1")
    assert library.scan_tools()["keys"] == 4
    keys = by_service(library)
    assert set(keys) == {"anthropic", "stripe", "github", "linear"}
    assert keys["stripe"]["places"][0]["file"] == ".claude/settings.json"
    assert keys["github"]["places"][0]["file"] == ".codex/config.toml"
    # The same file in a project, where only its folder tells what it is.
    shop = home / "code/shop"
    write(shop / ".codex/config.toml", (home / ".codex/config.toml").read_text())
    found = read_file(shop / ".codex/config.toml").found
    assert [f.name for f in found] == ["GITHUB_TOKEN", "linear_Authorization"]


def test_tool_files_keep_their_name_where_case_does_not_matter(library, home, monkeypatch):
    monkeypatch.setattr(os.path, "normcase", lambda path: str(path).lower())  # as on Windows
    file = home / "Rahul/.zshrc"
    write(file, f"export OPENAI_API_KEY={OPENAI}\n")
    library.store.set_setting("tool_files", "1")
    library.scan_tools(file.parent)
    assert library.known_files() == [str(file)]


def test_windows_variables_are_shown_by_name(library, home, monkeypatch):
    rows = [("OPENAI_API_KEY", OPENAI, 1, False), ("Path", "C:\\Windows", 1, False)]
    monkeypatch.setattr(tools, "_variables", lambda: rows)
    library.store.set_setting("tool_files", "1")
    library.scan_tools()
    place = by_service(library)["openai"]["places"][0]
    assert place["file"] == "Windows user variables" and not place["code"]
    assert library.known_files() == []  # there is no file to watch


def test_every_tool_file_has_a_reader():
    for system in (tools.EVERYWHERE, *tools.BY_SYSTEM.values()):
        for path, how in system.items():
            kind = how.split()[0]
            assert not path.startswith("/") and "\\" not in path
            assert kind in {
                "lines",
                "tree",
                "shell",
                "env",
                "plain",
                "netrc",
                "pgpass",
                "git",
                "docker",
                "codex",
            }
