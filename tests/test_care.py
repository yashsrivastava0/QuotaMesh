"""Looking after a project's files: what is noticed at a scan, and every change after a preview."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from test_library import write
from test_recognize import CLAUDE, OPENAI, fake

from quotamesh import care, checkup, fill, launch, review, wiring
from quotamesh.check import Result
from quotamesh.exchange import collect_device, join_device
from quotamesh.library import Library, LibraryError
from quotamesh.monitor import FileWatch
from quotamesh.recognize import TOKEN_PREFIX
from quotamesh.scan import read_pasted
from quotamesh.store import Store

STRIPE = fake("sk" + "_live_", 30)
STRIPE_TEST = fake("sk" + "_test_", 30)
NEW_CLAUDE = fake("sk-ant-api03-", 95) + "AA"
OTHER_CLAUDE = fake("sk-ant-api03-", 97) + "AA"
GIT = shutil.which("git")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setattr(Path, "home", lambda: path)
    return path


@pytest.fixture
def library(tmp_path):
    return Library(Store(tmp_path / "data"))


@pytest.fixture
def code(tmp_path):
    path = tmp_path / "code"
    path.mkdir()
    return path


def scan(library, code):
    known = library.folders()
    folder = known[0]["id"] if known else library.add_folder(str(code))["id"]
    return library.scan_folder(folder)


def project(library, name="shop"):
    return next(p for p in library.projects() if p["name"] == name)


def repository(root, remote="github.com/acme/shop"):
    write(root / ".git/config", f'[remote "origin"]\n\turl = https://{remote}.git\n')
    write(root / ".git/HEAD", "ref: refs/heads/main\n")


def do(library, identifier, action, **options):
    """Prepare, then apply exactly what was shown."""
    prepared = fill.prepare(library, identifier, action, options)
    view = prepared.view(library)
    fill.prepare(library, identifier, action, options).apply(library, view["version"])
    return view


# --- Noticed at a scan ------------------------------------------------------------------------


def test_variables_that_the_example_added_are_noticed_without_reading_code(library, code):
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    example = write(code / "shop/.env.example", "ANTHROPIC_API_KEY=\nRESEND_API_KEY=\nPORT=3000\n")
    os.utime(example, (4_000_000_000, 4_000_000_000))
    scan(library, code)
    assert project(library)["checkup"]["missing"] == [
        {
            "template": ".env.example",
            "target": ".env",
            "exists": True,
            "needed": ["RESEND_API_KEY"],
            "preset": ["PORT"],
            "newer": True,
        }
    ]


def test_nothing_that_is_saved_about_files_holds_a_value(library, code):
    odd = f"A_TOKEN={CLAUDE[:40]} \nB_SECRET=“{OPENAI}”\nB_SECRET={OPENAI}\nC_KEY={STRIPE}\n"
    file = write(code / "shop/.env", odd)
    scan(library, code)
    file.write_text("PORT=1\nHOST_KEY=\n")
    scan(library, code)
    with library.store.connection() as conn:
        saved = "".join(r[0] or "" for r in conn.execute("SELECT checkup FROM project_profiles"))
    assert "A_TOKEN" in saved and "vanished" not in saved
    for value in (CLAUDE[:40], OPENAI, STRIPE, STRIPE[8:20]):
        assert value not in saved


def test_lines_that_an_overwritten_file_lost_are_reported_and_come_back(library, code):
    file = write(
        code / "shop/.env",
        f"# mail\nANTHROPIC_API_KEY={CLAUDE}\nSTRIPE_SECRET_KEY={STRIPE}\nPORT=3000\n",
    )
    scan(library, code)
    file.write_text("ANTHROPIC_API_KEY=your-key-here\nPORT=3000\nNEW=1\n")
    library.scan_file(str(file))
    found = project(library)["checkup"]["lost"]
    assert [(row["file"], row["versions"][0]["names"], row["accident"]) for row in found] == [
        (".env", ["ANTHROPIC_API_KEY", "STRIPE_SECRET_KEY"], True)
    ]
    assert library.news(0)[1].startswith("shop lost lines")
    names = found[0]["versions"][0]["names"]
    view = do(library, project(library)["id"], "restore", file=".env", names=names)
    assert CLAUDE not in json.dumps(view) and STRIPE not in json.dumps(view)
    assert file.read_text() == (
        f"ANTHROPIC_API_KEY={CLAUDE}\nPORT=3000\nNEW=1\nSTRIPE_SECRET_KEY={STRIPE}\n"
    )
    assert not project(library)["checkup"]["lost"]


def test_deleting_one_line_or_renaming_one_is_no_accident(library, code):
    file = write(code / "shop/.env", f"OPENAI_API_KEY={OPENAI}\nSTRIPE_SECRET_KEY={STRIPE}\nA=1\n")
    scan(library, code)
    file.write_text(f"OPENAI_KEY={OPENAI}\nA=1\nB=2\n")
    library.scan_file(str(file))
    row = project(library)["checkup"]["lost"][0]
    assert row["versions"][0]["names"] == ["STRIPE_SECRET_KEY"] and not row["accident"]
    assert library.news(0)[1] is None


@pytest.mark.skipif(not GIT, reason="needs git")
def test_a_file_that_git_would_take_along_is_noticed_and_kept_out(library, code):
    root = code / "shop"
    write(root / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    write(root / "apps/web/.env.local", f"STRIPE_SECRET_KEY={STRIPE}\n")
    write(root / ".gitignore", "node_modules")
    subprocess.run([GIT, "init", "-q", str(root)], check=True)
    scan(library, code)
    assert project(library)["checkup"]["open"] == [".env", "apps/web/.env.local"]
    view = do(library, project(library)["id"], "ignore")
    assert [line["new"] for line in view["changes"][0]["lines"]] == [".env", ".env.local"]
    assert (root / ".gitignore").read_text() == "node_modules\n.env\n.env.local\n"
    status = subprocess.run(
        [GIT, "-C", str(root), "status", "--porcelain", "-uall"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert status.stdout.split() == ["??", ".gitignore"]
    assert not project(library)["checkup"]["open"]


@pytest.mark.parametrize(
    "docker,rules,baked",
    [
        ("FROM node\nCOPY . .\n", None, [".env"]),
        ("FROM node\nCOPY --chown=node . /app\n", "node_modules\n", [".env"]),
        ("FROM node\nADD ./ /app\n", ".env*\n", []),
        ("FROM node\nCOPY . .\n", "**/.env\n", []),
        ("FROM node\nCOPY . .\n", "*\n!src\n", []),
        ("FROM node\nCOPY . .\n", ".env\n!.env\n", [".env"]),
        ("FROM node\nCOPY package.json ./\nCOPY src ./src\n", None, []),
        ("FROM a\nCOPY --from=build . .\n", None, []),
    ],
)
def test_files_that_docker_copies_into_the_image(library, code, docker, rules, baked):
    write(code / "shop/.env", f"OPENAI_API_KEY={OPENAI}\n")
    write(code / "shop/Dockerfile", docker)
    if rules:
        write(code / "shop/.dockerignore", rules)
    scan(library, code)
    assert project(library)["checkup"]["baked"] == baked
    if baked:
        do(library, project(library)["id"], "ignore", docker=True)
        assert project(library)["checkup"]["baked"] == []


def test_where_a_project_runs_besides_here(library, code):
    root = code / "shop"
    repository(root)
    write(root / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    write(root / "vercel.json", "{}")
    flow = "env:\n  KEY: ${{ secrets.OPENAI_API_KEY }}\n  T: ${{ secrets.GITHUB_TOKEN }}\n"
    write(root / ".github/workflows/ci.yml", flow)
    scan(library, code)
    assert project(library)["checkup"]["deployed"] == [
        {"on": "Vercel", "names": []},
        {"on": "GitHub Actions", "names": ["OPENAI_API_KEY"]},
    ]


def certificate(path, days, authority=False):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "shop.example.com")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=90))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(made.public_bytes(serialization.Encoding.PEM))


def test_certificates_tell_when_they_end(library, code):
    write(code / "shop/.env", f"OPENAI_API_KEY={OPENAI}\n")
    certificate(code / "shop/certs/shop.pem", 12)
    certificate(code / "shop/certs/root-ca.crt", 900, authority=True)
    certificate(code / "shop/tests/fixture.pem", 5)
    write(code / "shop/certs/other.pem", "not a certificate")
    scan(library, code)
    found = project(library)["checkup"]["certificates"]
    assert [row["file"] for row in found] == ["certs/shop.pem"]
    assert datetime.fromisoformat(found[0]["ends"]) > datetime.now(UTC) + timedelta(days=11)


def test_a_variable_of_the_whole_computer_wins_over_the_file(library, code, home, monkeypatch):
    write(code / "shop/.env", f"OPENAI_API_KEY={OPENAI}\nSTRIPE_SECRET_KEY={STRIPE}\nPORT=1\n")
    monkeypatch.setenv("STRIPE_SECRET_KEY", STRIPE_TEST)
    monkeypatch.setenv("PORT", "2")
    write(home / ".zshrc", f"export OPENAI_API_KEY={fake('sk-proj-', 48)}\n")
    library.store.set_setting("tool_files", "1")
    library.scan_tools(home)
    scan(library, code)
    assert project(library)["checkup"]["overridden"] == [
        {"name": "STRIPE_SECRET_KEY", "file": None},
        {"name": "OPENAI_API_KEY", "file": ".zshrc"},
    ]


def test_a_terminal_that_loaded_the_file_is_no_conflict(library, code, monkeypatch):
    write(code / "shop/.env", f"STRIPE_SECRET_KEY={STRIPE_TEST}\n")
    write(code / "shop/.env.production", f"STRIPE_SECRET_KEY={STRIPE}\n")
    monkeypatch.setenv("STRIPE_SECRET_KEY", STRIPE_TEST)
    scan(library, code)
    assert project(library)["checkup"]["overridden"] == []


def test_live_and_test_keys_in_the_wrong_file(library, code):
    write(code / "shop/.env.local", f"STRIPE_SECRET_KEY={STRIPE}\n")
    scan(library, code)
    assert project(library)["checkup"]["mixed"] == []  # maybe the only file there is
    write(code / "shop/.env.production", f"STRIPE_SECRET_KEY={STRIPE_TEST}\n")
    scan(library, code)
    assert [(row["file"], row["name"]) for row in project(library)["checkup"]["mixed"]] == [
        (".env.local", "STRIPE_SECRET_KEY"),
        (".env.production", "STRIPE_SECRET_KEY"),
    ]


# --- A fresh copy -----------------------------------------------------------------------------


def test_a_new_worktree_gets_the_files_of_the_other_copy(library, code):
    repository(code / "shop")
    text = f"# company\nANTHROPIC_API_KEY={CLAUDE}\nPORT=3000\n"
    write(code / "shop/.env", text)
    write(code / "shop/apps/web/.env.local", f"STRIPE_SECRET_KEY={STRIPE}\n")
    scan(library, code)
    repository(code / "shop-2")
    scan(library, code)
    waiting = library.waiting()
    assert [row["name"] for row in waiting] == ["shop-2"]
    assert [p["name"] for p in library.projects()] == ["shop"]  # it has nothing to show yet
    source = waiting[0]["source"]
    assert source["path"] == str(code / "shop") and len(source["files"]) == 2
    view = do(library, waiting[0]["id"], "copy", files=[f["id"] for f in source["files"]])
    assert CLAUDE not in json.dumps(view) and "PORT=3000" in json.dumps(view)
    assert (code / "shop-2/.env").read_text() == text
    assert (code / "shop-2/apps/web/.env.local").exists()
    assert library.waiting() == [] and len(library.projects()) == 2
    if os.name != "nt":
        assert (code / "shop-2/.env").stat().st_mode & 0o777 == 0o600


def test_a_clone_with_only_an_example_is_filled_from_saved_keys(library, code):
    library.add_pasted(read_pasted(CLAUDE), "Company")
    write(code / "other/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    root = code / "shop"
    repository(root)
    example = "# Keys\nANTHROPIC_API_KEY=\nSTRIPE_SECRET_KEY=sk_test_xxx\nPORT=3000\nNAME=\n"
    write(root / ".env.example", example)
    scan(library, code)
    identifier = library.waiting()[0]["id"]
    library.update_project(identifier, {"owner": "Company"})
    gap = fill.report(library, identifier)["missing"][0]
    assert (gap["template"], gap["target"], gap["exists"]) == (".env.example", ".env", False)
    keys = {row["name"]: row["keys"] for row in gap["needed"]}
    assert keys["ANTHROPIC_API_KEY"][0]["sure"] and keys["NAME"] == []
    assert keys["STRIPE_SECRET_KEY"] and not keys["STRIPE_SECRET_KEY"][0]["sure"]  # nobody's yet
    values = {
        "ANTHROPIC_API_KEY": {"key": keys["ANTHROPIC_API_KEY"][0]["id"]},
        "PORT": {"example": True},
        "NAME": {"text": "Zoë's shop $5"},
    }
    view = do(library, identifier, "fill", file=".env", template=".env.example", values=values)
    assert view["changes"][0]["new"] and CLAUDE not in json.dumps(view)
    assert (root / ".env").read_text(encoding="utf-8") == (
        f"# Keys\nANTHROPIC_API_KEY={CLAUDE}\nSTRIPE_SECRET_KEY=sk_test_xxx\nPORT=3000\n"
        'NAME="Zoë\'s shop $5"\n'
    )
    assert project(library)["owner"] == "Company"


def test_every_report_has_the_same_parts(library, code):
    write(code / "clone/.env.example", "OPENAI_API_KEY=\n")
    repository(code / "clone")
    write(code / "shop/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    scan(library, code)
    [clone] = library.waiting()
    assert (
        fill.report(library, clone["id"]).keys()
        == fill.report(library, project(library)["id"]).keys()
    )


def test_folders_with_just_an_example_do_not_become_projects(library, code):
    write(code / "notes/.env.example", "A_KEY=\n")  # not a repository
    scan(library, code)
    assert library.projects() == [] and library.waiting() == []


# --- Filling and repairing ----------------------------------------------------------------------


def test_a_missing_key_is_added_and_the_rest_stays_byte_for_byte(library, code):
    text = f'\ufeff# a\r\nexport OPENAI_API_KEY="{OPENAI}"  # mine\r\nEMPTY=\r\nLAST=1'
    file = write(code / "shop/.env", text)
    write(code / "shop/.env.example", "OPENAI_API_KEY=\nEMPTY=\nANTHROPIC_API_KEY=\n")
    write(code / "bot/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    identifier = project(library)["id"]
    key = next(k["id"] for k in library.all_keys() if k["service"] == "anthropic")
    values = {"ANTHROPIC_API_KEY": {"key": key}, "EMPTY": {"text": "yes"}}
    view = do(library, identifier, "fill", file=".env", values=values)
    lines = view["changes"][0]["lines"]
    assert [(line["line"], line["old"]) for line in lines] == [(3, "EMPTY="), (5, None)]
    assert file.read_bytes().decode() == (
        text.replace("EMPTY=\r\n", "EMPTY=yes\r\n") + f"\r\nANTHROPIC_API_KEY={CLAUDE}\r\n"
    )


def test_a_file_that_changed_after_the_preview_is_left_alone(library, code):
    file = write(code / "shop/.env", f"OPENAI_API_KEY={OPENAI}\n")
    scan(library, code)
    options = {"file": ".env", "values": {"PORT": {"text": "1"}}}
    before = fill.prepare(library, project(library)["id"], "fill", options)
    version = before.view(library)["version"]
    file.write_text(f"OPENAI_API_KEY={OPENAI}\nMORE=1\n")
    again = fill.prepare(library, project(library)["id"], "fill", options)
    with pytest.raises(LibraryError, match="changed in the meantime"):
        again.apply(library, version)
    assert "PORT" not in file.read_text()


@pytest.mark.parametrize(
    "options",
    [
        {"file": "../other/.env", "values": {"A": {"text": "1"}}},
        {"file": "src/main.py", "values": {"A": {"text": "1"}}},
        {"file": ".env", "values": {"A B": {"text": "1"}}},
        {"file": ".env", "values": {"A": {}}},
        {"file": ".env", "template": "../../etc/passwd", "values": {"A": {"text": "1"}}},
        {"file": ".env", "template": ".env", "values": {"A": {"text": "1"}}},
        {"file": ".env"},
    ],
)
def test_only_env_files_of_the_project_are_filled(library, code, options):
    write(code / "shop/.env", f"OPENAI_API_KEY={OPENAI}\n")
    write(code / "shop/src/main.py", "x = 1\n")
    scan(library, code)
    with pytest.raises(LibraryError):
        fill.prepare(library, project(library)["id"], "fill", options)


def test_values_that_would_not_work_are_repaired_in_place(library, code):
    file = write(
        code / "shop/.env",
        f"OPENAI_API_KEY=“{OPENAI}”\nSTRIPE_SECRET_KEY={STRIPE}\u200b\nPASSWORD='two  words '\n"
        f"ANTHROPIC_API_KEY=ANTHROPIC_API_KEY={CLAUDE}\nPORT=3000\n",
    )
    scan(library, code)
    assert len(project(library)["checkup"]["odd"]) == 4
    view = do(library, project(library)["id"], "repair", file=".env")
    assert all(value not in json.dumps(view) for value in (OPENAI, STRIPE, CLAUDE, "two  words"))
    assert file.read_text() == (
        f'OPENAI_API_KEY={OPENAI}\nSTRIPE_SECRET_KEY={STRIPE}\nPASSWORD="two  words"\n'
        f"ANTHROPIC_API_KEY={CLAUDE}\nPORT=3000\n"
    )
    assert project(library)["checkup"]["odd"] == []


def test_an_example_file_is_made_and_extended_without_values(library, code):
    file = write(code / "shop/.env", f"# Payments\nSTRIPE_SECRET_KEY={STRIPE}\nPORT=3000\n")
    scan(library, code)
    do(library, project(library)["id"], "example", file=".env")
    made = code / "shop/.env.example"
    assert made.read_text() == "# Payments\nSTRIPE_SECRET_KEY=\nPORT=3000\n"
    file.write_text(file.read_text() + f"OPENAI_API_KEY={OPENAI}\n")
    view = do(library, project(library)["id"], "example", file=".env")
    assert not view["changes"][0]["new"]
    assert (
        made.read_text().endswith("PORT=3000\nOPENAI_API_KEY=\n") and OPENAI not in made.read_text()
    )
    with pytest.raises(LibraryError, match="every name"):
        fill.prepare(library, project(library)["id"], "example", {"file": ".env"})


def test_the_report_adds_what_the_code_says(library, code):
    root = code / "shop"
    write(root / ".env", f"OPENAI_API_KEY={OPENAI}\nOLD_FLAG=1\nPORT=1\n")
    write(root / ".env.production", f"OPENAI_API_KEY={OPENAI}\n")
    write(root / "src/app.js", "const a = process.env.OPENAI_API_KEY\nuse(process.env.MAIL_KEY)\n")
    scan(library, code)
    found = fill.report(library, project(library)["id"])
    assert found["undefined"] == [{"name": "MAIL_KEY", "file": "src/app.js", "line": 2, "keys": []}]
    assert found["unused"] == [{"name": "OLD_FLAG", "file": ".env"}]
    assert found["compare"][0]["files"] == [".env", ".env.production"]
    assert OPENAI not in json.dumps(found)


def test_a_connected_project_is_not_filled_over_its_connection(library, code):
    library.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    file = write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    identifier = project(library)["id"]
    library.update_project(identifier, {"owner": "Company"})
    site = "http://127.0.0.1:8787"
    wiring.connect(
        library, identifier, site, wiring.plan_connect(library, identifier, site).version(library)
    )
    library.look_again(identifier)
    assert not project(library)["checkup"]["odd"] and not project(library)["checkup"]["lost"]
    with pytest.raises(LibraryError, match="by hand"):
        options = {"file": ".env", "values": {"ANTHROPIC_API_KEY": {"text": "x"}}}
        fill.prepare(library, identifier, "fill", options)
    do(library, identifier, "fill", file=".env", values={"PORT": {"text": "1"}})
    wiring.disconnect(library, identifier)
    assert file.read_text() == f"ANTHROPIC_API_KEY={CLAUDE}\nPORT=1\n"


# --- A key that changes ---------------------------------------------------------------------------


def saved(library, label):
    return next(k for k in library.all_keys() if k["label"] == label)


def test_a_new_key_takes_over_everywhere_and_the_old_one_is_retired(library, code):
    for name in ("shop", "bot"):
        write(code / name / ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    old = library.all_keys()[0]["id"]
    library.update_key(old, {"owner": "Company", "email": "team@example.com", "sign_in": "Google"})
    new = library.add_successor(old, f' ANTHROPIC_API_KEY="{NEW_CLAUDE}" ')
    key = library.key(new)
    assert (key["owner"], key["email"], key["sign_in"]) == ("Company", "team@example.com", "Google")
    plan = wiring.plan_replace(library, old, new)
    assert wiring.replace(library, old, new, plan.version(library), retire=True)["retired"]
    assert (code / "bot/.env").read_text() == f"ANTHROPIC_API_KEY={NEW_CLAUDE}\n"
    assert saved(library, "Claude")["id"] == new
    before = saved(library, "Claude (old)")
    assert before["replaced_at"] and all(place["gone"] for place in before["places"])
    # The service refuses it at last: that is what was wanted, so it is no alarm.
    library.set_state(old, library.key(old)["digest"], "rejected", "auth")
    assert library.events()[0]["kind"] == "retired" and library.news(0)[1] is None


def test_a_swap_does_not_retire_and_a_wrong_key_is_not_taken(library, code):
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    old = library.all_keys()[0]["id"]
    for value, message in ((STRIPE, "Stripe"), (CLAUDE, "old key"), ("  ", "Paste")):
        with pytest.raises(LibraryError, match=message):
            library.add_successor(old, value)
    new = library.add_successor(old, NEW_CLAUDE)
    wiring.replace(library, old, new, wiring.plan_replace(library, old, new).version(library))
    assert library.key(old)["replaced_at"] is None


def test_an_account_named_at_one_key_holds_for_its_organization(library):
    first, second, other = (
        library.add_secret(name=name, value=value, username=None, note=None, owner=None)
        for name, value in {"One": CLAUDE, "Two": NEW_CLAUDE, "Other": OTHER_CLAUDE}.items()
    )
    for key, org in ((first, "org-a"), (second, "org-a"), (other, "org-b")):
        account = {"id": org, "name": f"Organisation {org}"}
        library.record_check(key, library.key(key)["digest"], Result("working", account=account))
    library.update_key(first, {"email": "work@example.com"})
    told = {key["label"]: (key["email"], key["account"].get("email")) for key in library.all_keys()}
    assert told == {
        "One": ("work@example.com", None),
        "Two": (None, "work@example.com"),
        "Other": (None, None),
    }


def test_after_paying_the_key_is_looked_at_often(library):
    library.add_pasted(read_pasted(OPENAI))
    key = library.key(1)
    empty = Result("no_credit", "funds_or_account")
    library.record_check(1, key["digest"], empty)
    assert datetime.fromisoformat(library.key(1)["next_check_at"]) > datetime.now(UTC) + timedelta(
        minutes=20
    )
    library.just_paid(1)
    assert library.due_checks() == [1]
    library.record_check(1, key["digest"], empty)
    soon = datetime.fromisoformat(library.key(1)["next_check_at"])
    assert soon < datetime.now(UTC) + timedelta(minutes=3)
    library.record_check(1, key["digest"], Result("working"))
    assert library.key(1)["paid_at"] is None and library.news(0)[1] == "OpenAI has credit again."


def test_a_pulled_example_and_a_new_file_are_noticed_within_seconds(library, code):
    write(code / "shop/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    write(code / "shop/.env.example", "STRIPE_SECRET_KEY=\n")
    write(code / "clone/.env.example", "OPENAI_API_KEY=\n")
    repository(code / "clone")
    scan(library, code)
    watch = FileWatch(library)
    assert watch.check() == 0
    write(code / "shop/.env.example", "STRIPE_SECRET_KEY=\nRESEND_API_KEY=\n")
    assert watch.check() == 1 and watch.check() == 0
    assert project(library)["checkup"]["missing"][0]["needed"] == ["RESEND_API_KEY"]
    assert [folder["name"] for folder in library.waiting()] == ["clone"]
    write(code / "clone/.env", f"OPENAI_API_KEY={OPENAI}\n")
    assert watch.check() >= 1 and not library.waiting()
    assert project(library, "clone")["keys"]


def test_notices_stay_away_until_they_are_wanted_again(library):
    library.wave_off("open:3:.env")
    library.wave_off("open:3:.env")
    library.wave_off("lost:1:x")
    library.wave_off("lost:1:x", off=False)
    assert library.waved_off() == ["open:3:.env"]
    library.show_all_again()
    assert library.waved_off() == []


def test_the_check_up_ignores_what_is_only_an_illustration(library, code):
    write(code / "shop/.env", f"OPENAI_API_KEY={OPENAI}\n")
    write(code / "shop/examples/demo/.env.example", "A_KEY=\n")
    write(code / "shop/packages/api/.env.example", "B_KEY=\n")
    scan(library, code)
    assert [m["template"] for m in project(library)["checkup"]["missing"]] == [
        "packages/api/.env.example"
    ]
    assert care.folders_of(code / "shop", [code / "elsewhere/.env"]) == [""]


# --- What is written and shown ---------------------------------------------------------------------


@pytest.mark.parametrize("value", ["ab'cd\\ef9012", "ab'c\"d-9ef0123", '"unclosed-9ef0123'])
def test_a_preview_hides_a_value_however_it_is_written(library, code, value):
    line = "DB_PASSWORD=" + (value if value[0] == '"' else checkup.quoted(value)) + "\n"
    file = write(code / "shop/.env", f"{line}ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    options = {"file": ".env", "values": {"DB_PASSWORD": {"text": "new'\\-value-1"}}}
    view = fill.prepare(library, project(library)["id"], "fill", options).view(library)
    shown = view["changes"][0]["lines"][0]
    assert shown["old"].startswith("DB_PASSWORD=") and shown["new"].startswith("DB_PASSWORD=")
    assert "9" not in shown["old"] and "value" not in shown["new"]
    assert file.read_text().startswith(line)


def test_lines_come_back_as_programs_read_them(library, code):
    """The quotes decide whether ``\\n`` is a line break, and a comment is part of the line."""
    key = "-----BEGIN PRIVATE KEY-----\\n" + fake("", 64) + "\\n-----END PRIVATE KEY-----\\n"
    text = f"FIREBASE_KEY=\"{key}\"\nexport STRIPE_SECRET_KEY='{STRIPE}'  # ask Anna\n"
    file = write(code / "shop/.env", text)
    scan(library, code)
    file.write_text("PORT=1\n")
    library.scan_file(str(file))
    names = ["FIREBASE_KEY", "STRIPE_SECRET_KEY"]
    view = do(library, project(library)["id"], "restore", file=".env", names=names)
    assert file.read_text() == "PORT=1\n" + text
    assert "Anna" not in json.dumps(view) and STRIPE not in json.dumps(view)
    with pytest.raises(LibraryError, match="there again"):
        fill.prepare(library, project(library)["id"], "restore", {"file": ".env", "names": names})
    # A saved key gets such quotes as well, in another project and when it is copied.
    number = next(k["id"] for k in library.all_keys() if k["variable"] == "FIREBASE_KEY")
    assert library.as_env([number]) == f'FIREBASE_KEY="{key}"\n'


def test_a_file_for_the_shell_gets_lines_for_the_shell(library, code):
    file = write(
        code / "shop/.envrc", f"export ANTHROPIC_API_KEY={CLAUDE}\nexport DB_PASS=a1b2c3d4\n"
    )
    scan(library, code)
    values = {"DATABASE_URL": {"text": "postgres://u:p@db.example.com/x?a=1&b=2"}}
    do(library, project(library)["id"], "fill", file=".envrc", values=values)
    assert file.read_text().endswith(
        'export DATABASE_URL="postgres://u:p@db.example.com/x?a=1&b=2"\n'
    )
    with pytest.raises(LibraryError, match="by hand"):  # the shell would run what is in ``
        values = {"MAIL_PASSWORD": {"text": "it's`id`"}}
        fill.prepare(library, project(library)["id"], "fill", {"file": ".envrc", "values": values})
    old = next(k["id"] for k in library.all_keys() if k["variable"] == "DB_PASS")
    new = library.add_successor(old, "e5&f6;g7h8")
    wiring.replace(library, old, new, wiring.plan_replace(library, old, new).version(library))
    assert "export DB_PASS='e5&f6;g7h8'\n" in file.read_text()


def test_a_comment_behind_a_value_stays(library, code):
    file = write(
        code / "shop/.env",
        f"ANTHROPIC_API_KEY={CLAUDE}\nSTRIPE_SECRET_KEY=“{STRIPE}”  # ask Anna\nMAIL_KEY=  # soon\n",
    )
    scan(library, code)
    do(library, project(library)["id"], "repair", file=".env")
    do(library, project(library)["id"], "fill", file=".env", values={"MAIL_KEY": {"text": "x1"}})
    assert file.read_text() == (
        f"ANTHROPIC_API_KEY={CLAUDE}\nSTRIPE_SECRET_KEY={STRIPE}  # ask Anna\nMAIL_KEY=x1  # soon\n"
    )


def test_a_comment_in_place_of_a_value_is_no_value(library, code):
    note = "# from the dashboard"
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\nDB_PASSWORD= {note}\nCOLOR=#fff\n")
    write(code / "shop/.env.example", f"DB_PASSWORD=\nMAIL_TOKEN=   {note}\nPORT=3000  # any\n")
    scan(library, code)
    assert [key["service"] for key in library.all_keys()] == ["anthropic"]
    gap = project(library)["checkup"]["missing"][0]
    assert (gap["needed"], gap["preset"]) == (["MAIL_TOKEN"], ["PORT"])
    assert not project(library)["checkup"]["odd"]


@pytest.mark.skipif(os.name == "nt", reason="needs named pipes")
def test_pipes_and_other_encodings_do_not_stop_a_check_up(library, code):
    root = code / "shop"
    write(root / ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    (root / ".env.example").write_bytes("ANTHROPIC_API_KEY=\nMAIL_TOKEN=\n".encode("utf-16"))
    for name in ("Dockerfile", ".env.sample"):
        os.mkfifo(root / name)
    scan(library, code)
    assert project(library)["checkup"]["missing"][0]["needed"] == ["MAIL_TOKEN"]
    assert any("MAIL_TOKEN is missing" in note.text for note in review.folder(root))
    options = {"file": ".env.local", "values": {"A": {"text": "1"}}}
    with pytest.raises(LibraryError, match="could not be read"):
        fill.prepare(library, project(library)["id"], "fill", options | {"template": ".env.sample"})
    view = do(library, project(library)["id"], "fill", **options, template=".env.example")
    assert view["changes"][0]["new"]
    assert (root / ".env.local").read_text() == "ANTHROPIC_API_KEY=\nMAIL_TOKEN=\nA=1\n"


# --- Changed keys in a connected project, and back again --------------------------------------------


def connected(library, code):
    """The project ``shop`` with one connected key, and its number."""
    library.store.set_setting("recovery_saved_at", "2999-01-01T00:00:00+00:00")
    write(code / "shop/.env", f"PORT=1\nANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    number, site = project(library)["id"], "http://127.0.0.1:8787"
    library.update_project(number, {"owner": "Company"})
    plan = wiring.plan_connect(library, number, site)
    wiring.connect(library, number, site, plan.version(library))
    return number


def takes_over(library, old, value):
    new = library.add_successor(old, value)
    plan = wiring.plan_replace(library, old, new)
    assert value not in json.dumps(plan.view(library))
    return new, wiring.replace(library, old, new, plan.version(library), retire=True)


def test_a_connected_project_gets_the_new_key_too(library, code):
    number, file = connected(library, code), code / "shop/.env"
    before, old = file.read_text(), library.all_keys()[0]["id"]
    new, result = takes_over(library, old, NEW_CLAUDE)
    assert result == {"files": 1, "retired": True}  # nothing here needs the old one any more
    [change] = wiring.plan_replace(library, new, old).view(library)["changes"]
    assert change["connected"] is True  # so the page does not ask for a restart
    assert file.read_text() == before and TOKEN_PREFIX in before
    assert [p["connected"] for p in saved(library, "Claude")["places"] if not p["gone"]] == [True]
    assert [k["id"] for k in library.keys_for(library.project(number), "anthropic")] == [new]
    started = launch.values(library.store, code / "shop")
    assert started["ANTHROPIC_API_KEY"].startswith(TOKEN_PREFIX)
    kept = library.kept_file(project(library)["files"][0]["id"])["content"]
    assert kept == f"PORT=1\nANTHROPIC_API_KEY={NEW_CLAUDE}\n"
    library.remove_key(old)  # Undo does not need it either
    assert wiring.disconnect(library, number) == {"files": 1, "missed": [], "left": []}
    assert file.read_text() == kept


def test_going_back_to_the_earlier_key_puts_it_in_use_again(library, code):
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    library.update_project(project(library)["id"], {"owner": "Company"})
    first = library.all_keys()[0]["id"]
    second, _ = takes_over(library, first, NEW_CLAUDE)
    assert takes_over(library, second, CLAUDE)[0] == first
    assert saved(library, "Claude")["id"] == first and not library.key(first)["replaced_at"]
    assert library.key(second)["replaced_at"]
    shop = library.project(project(library)["id"])
    assert [key["id"] for key in library.keys_for(shop, "anthropic")] == [first]


def test_a_replaced_key_stays_replaced_when_another_clock_is_ahead(library, code, tmp_path):
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    old, ahead = library.all_keys()[0]["id"], "2999-01-01T00:00:00+00:00"
    with library.store.connection() as conn:
        conn.execute("UPDATE credentials SET edited_at=? WHERE id=?", (ahead, old))
    other, device = Library(Store(tmp_path / "other")), {"id": "a" * 16, "name": "A", "system": ""}
    join_device(other, device, collect_device(library))
    takes_over(library, old, NEW_CLAUDE)
    join_device(other, device, collect_device(library))
    join_device(library, device | {"id": "b" * 16}, collect_device(other))
    for each in (library, other):
        assert saved(each, "Claude (old)")["replaced_at"]
        assert not saved(each, "Claude")["replaced_at"]


# --- Links, files that are there already, and news that is told once --------------------------------


@pytest.mark.skipif(os.name == "nt", reason="needs symbolic links")
def test_a_worktree_with_a_link_to_the_file_lacks_nothing(library, code):
    for name in ("shop", "shop-2"):
        repository(code / name)
        write(code / name / ".env.example", "ANTHROPIC_API_KEY=\n")
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    (code / "shop-2/.env").symlink_to(code / "shop/.env")
    scan(library, code)
    assert library.waiting() == []
    assert not any("no .env" in note.text for note in review.folder(code / "shop-2"))
    (code / "shop-2/.env").unlink()
    scan(library, code)
    assert [row["name"] for row in library.waiting()] == ["shop-2"]


def test_a_worktree_with_one_of_the_files_gets_the_others(library, code):
    for name in ("shop", "shop-2"):
        repository(code / name)
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    write(code / "shop/apps/api/.env", "PORT=1\n")
    write(code / "shop/apps/web/.env", f"STRIPE_SECRET_KEY={STRIPE}\n")
    mine = write(code / "shop-2/apps/api/.env", "PORT=2\n")
    scan(library, code)
    row = library.waiting()[0]
    files = [file["id"] for file in row["source"]["files"]]
    view = do(library, row["id"], "copy", files=files)
    assert [change["file"] for change in view["changes"]] == [".env", "apps/web/.env"]
    assert (code / "shop-2/apps/web/.env").exists() and mine.read_text() == "PORT=2\n"


def test_lost_lines_are_told_once(library, code):
    text = f"ANTHROPIC_API_KEY={CLAUDE}\nSTRIPE_SECRET_KEY={STRIPE}\nOPENAI_API_KEY={OPENAI}\n"
    file = write(code / "shop/.env", text)
    scan(library, code)

    def told(text, at):
        file.write_text(text)
        os.utime(file, (at, at))
        library.scan_file(str(file))
        return sum(event["kind"] == "lost" for event in library.events())

    left = f"OPENAI_API_KEY={OPENAI}\n"
    assert [told(left + f"PORT={n}\n", 1_900_000_000 + n) for n in range(4)] == [1, 1, 1, 1]
    assert told("PORT=9\n", 1_900_000_010) == 2  # another line went away
    assert told(text, 1_900_000_020) == 2 and told("PORT=9\n", 1_900_000_030) == 3


def test_only_what_surely_fits_is_chosen_beforehand(library, code):
    """The database of one app, or the address of another client's project, would do harm."""
    write(
        code / "shop/.env",
        f"DATABASE_URL=postgres://u:p4ssw0rd99@db.example.com/shop\nSTRIPE_SECRET_KEY={STRIPE}\n"
        "NEXT_PUBLIC_SUPABASE_URL=https://abcdefghijklmnopqrst.supabase.co\n",
    )
    write(code / "bot/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    names = ("DATABASE_URL", "STRIPE_SECRET_KEY", "NEXT_PUBLIC_SUPABASE_URL")
    write(code / "bot/.env.example", "".join(f"{name}=\n" for name in names))
    scan(library, code)
    shop, bot = project(library)["id"], project(library, "bot")["id"]

    def sure(owner):
        library.update_project(bot, {"owner": owner})
        rows = fill.report(library, bot)["missing"][0]
        rows = rows["needed"] + rows["preset"]
        assert all(len(row["keys"]) == 1 for row in rows)  # each is offered anyway
        return [row["name"] for row in rows if row["keys"][0]["sure"]]

    library.update_project(shop, {"owner": "Company"})
    assert sure("Company") == ["STRIPE_SECRET_KEY", "NEXT_PUBLIC_SUPABASE_URL"]
    assert sure("Client") == []


def test_a_typed_webhook_is_not_shown_in_full(library, code):
    write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    values = {
        "HOOK_A": {"text": "https://hooks.zapier.com/hooks/catch/1234567/abcdefg"},
        "HOOK_B": {"text": "https://flows.example.com/run/9f8e7d6c5b4a39281706"},
        "API_URL": {"text": "https://api.example.com/v1/users"},
    }
    shown = json.dumps(do(library, project(library)["id"], "fill", file=".env", values=values))
    assert "1234567" not in shown and "9f8e7d6c" not in shown
    assert "https://api.example.com/v1/users" in shown


@pytest.mark.skipif(not GIT, reason="needs git")
def test_the_repository_s_own_rules_count_in_its_worktrees(library, code):
    main = code / "main"

    def git(*command):
        who = ("-c", "user.name=a", "-c", "user.email=a@example.com")
        subprocess.run([GIT, *who, *command], cwd=main, check=True, capture_output=True)

    write(main / "a.txt", "x")
    for command in ("init -q", "add .", "commit -qm x", "worktree add -q ../copy -b copy"):
        git(*command.split())
    for root in (main, code / "copy"):
        write(root / ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    assert [p["checkup"]["open"] for p in library.projects()] == [[".env"], [".env"]]
    write(main / ".git/info/exclude", ".env\n")
    scan(library, code)
    assert [p["checkup"]["open"] for p in library.projects()] == [[], []]


def test_a_file_that_is_too_long_is_named_and_left_alone(library, code):
    file = write(code / "shop/.env", f"ANTHROPIC_API_KEY={CLAUDE}\n")
    scan(library, code)
    text = f"ANTHROPIC_API_KEY=“{CLAUDE}”\n" + "# a\n" * 1000
    write(file, text)
    library.scan_file(str(file))
    number, old = project(library)["id"], library.all_keys()[0]["id"]
    for action, options in (("fill", {"values": {"A": {"text": "1"}}}), ("repair", {})):
        with pytest.raises(LibraryError, match="1000 lines"):
            fill.prepare(library, number, action, {"file": ".env"} | options)
    with pytest.raises(LibraryError, match="could not be read"):
        fill.prepare(library, number, "example", {"file": ".env"})
    # Nobody should delete the old key because of a file that QuotaMesh did not name.
    plan = wiring.plan_replace(library, old, library.add_successor(old, NEW_CLAUDE))
    assert [row["name"] for row in plan.kept] == ["ANTHROPIC_API_KEY"] and not plan.changes
    assert "1000 lines, so change it by hand" in plan.kept[0]["reason"]
    assert file.read_text(encoding="utf-8") == text


@pytest.mark.skipif(os.name == "nt", reason="needs symbolic links")
@pytest.mark.parametrize("noticed", [True, False])
def test_a_link_made_later_stays_a_link(library, code, noticed):
    """Changing a key would otherwise put a file of its own in the place of the link."""
    for name in ("shop", "bot", "shop-2"):
        repository(code / name)
        write(code / name / ".env.example", "ANTHROPIC_API_KEY=\n")
    files = [
        write(code / name / ".env", f"ANTHROPIC_API_KEY={CLAUDE}\n") for name in ("shop", "bot")
    ]
    scan(library, code)
    watch, links = FileWatch(library), [files[1], code / "shop-2/.env"]
    watch.check()
    files[1].unlink()
    for link in links:
        link.symlink_to(files[0])
    if noticed:
        assert watch.check() == 2
    new, _ = takes_over(library, library.all_keys()[0]["id"], NEW_CLAUDE)
    assert all(link.is_symlink() for link in links)
    assert files[0].read_text() == f"ANTHROPIC_API_KEY={NEW_CLAUDE}\n"
    watch.check()
    places = next(key["places"] for key in library.all_keys() if key["id"] == new)
    assert [place["project"] for place in places if not place["gone"]] == ["shop"]
