"""keys, add, why, connect, undo, status and owner. Made-up keys only, no server, no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import agent_world
import pytest
from agent_world import ANOTHER_OPENAI, GROQ, RESEND, git, write
from test_recognize import CLAUDE, HEX, OPENAI, fake

from quotamesh import assist, autostart, cli_agent, fill
from quotamesh.envfile import parse_env

world = agent_world.world


def env(path) -> dict[str, str]:
    return {
        name: item.value.reveal() for name, item in parse_env(path.read_bytes()).entries.items()
    }


def test_check_reports_every_variable_and_changes_nothing(world):
    result = world.run("keys", "--check", "--json")
    found = json.loads(result.stdout)
    assert result.exit_code == 0 and not found["ok"] and found["version"] == 1
    assert world.run("keys", "--check").exit_code == 1  # without --json a script can rely on it
    assert found["project"] == {
        "name": "shop",
        "path": str(world.shop),
        "owner": "Company",
        "known": True,
    }
    assert world.statuses(found) == {
        "ANTHROPIC_API_KEY": ("fill", "saved_key"),  # read by the code, in no example
        "APP_NAME": ("ready", None),
        "DATABASE_URL": ("fill", "example"),
        "JWT_SECRET": ("fill", "new_secret"),
        "OPENAI_API_KEY": ("fill", "saved_key"),
        "PORT": ("fill", "example"),
        "RESEND_API_KEY": ("missing", None),
    }
    resend = next(row for row in found["variables"] if row["name"] == "RESEND_API_KEY")
    assert resend["get_url"] == "https://resend.com/api-keys" and resend["service"] == "Resend"
    assert set(resend) == {
        "name", "file", "status", "source", "state", "service", "key", "get_url", "note",
    }  # fmt: skip
    assert any("keys --yes" in line for line in found["next"])
    assert found["added"] == [] and (world.shop / ".env").read_text() == "APP_NAME=shop\n"
    assert not (world.shop / ".gitignore").exists()
    assert [f["path"] for f in world.library().folders()] == [str(world.old), str(world.shop)]


def test_yes_adds_only_missing_lines_and_keeps_env_out_of_git(world):
    before = "# mine\nAPP_NAME=shop\nPORT=8080\nRESEND_API_KEY=\n"
    write(world.shop / ".env", before)
    result = world.run("keys", "--yes")
    assert result.exit_code == 1  # Resend is still missing
    text = (world.shop / ".env").read_text()
    assert text.startswith(before), "a line that was there changed"
    values = env(world.shop / ".env")
    assert values["OPENAI_API_KEY"] == OPENAI and values["ANTHROPIC_API_KEY"] == CLAUDE
    assert values["PORT"] == "8080" and values["RESEND_API_KEY"] == ""
    assert len(values["JWT_SECRET"]) > 40 and values["JWT_SECRET"] != "changeme"
    assert values["DATABASE_URL"] == "postgres://app:app@localhost:5432/app"
    assert values["JWT_SECRET"] not in result.output
    assert ".env" in (world.shop / ".gitignore").read_text().split()
    assert "quotamesh add RESEND_API_KEY" in result.output
    again = world.json("keys", "--yes", "--json")
    assert again["added"] == [] and again["problems"] == []
    assert (world.shop / ".env").read_text() == text


def test_everything_ready_ends_with_zero(world):
    write(world.shop / ".env.example", "PORT=3000\nOPENAI_API_KEY=\n")
    result = world.run("keys", "--yes")
    assert result.exit_code == 0 and "Everything this project needs is ready." in result.output
    assert world.run("keys").exit_code == 0


def test_it_asks_first_and_a_no_changes_nothing(world, monkeypatch):
    monkeypatch.setattr(cli_agent, "_interactive", lambda: True)
    result = world.run("keys", input="n\n")
    assert "Add 5 lines now?" in result.output and result.exit_code == 1
    assert (world.shop / ".env").read_text() == "APP_NAME=shop\n"
    assert world.run("keys", input="y\n").exit_code == 1
    assert env(world.shop / ".env")["OPENAI_API_KEY"] == OPENAI


def test_without_a_terminal_it_only_says_how(world):
    result = world.run("keys")
    assert result.exit_code == 1 and "quotamesh keys --yes" in result.output
    assert (world.shop / ".env").read_text() == "APP_NAME=shop\n"


def test_a_project_without_an_owner_gets_no_saved_key(world):
    world.library().set_owner_rule(str(world.work), None)
    other = world.home / "elsewhere"
    write(other / ".env.example", "OPENAI_API_KEY=\n")
    found = world.json("keys", "--check", "--json", folder=other)
    assert world.statuses(found) == {"OPENAI_API_KEY": ("missing", None)}
    assert any("quotamesh owner" in line for line in found["next"])


def test_no_key_is_written_into_a_file_that_git_has(world):
    write(world.shop / ".env", "APP_NAME=shop\n")
    git(world.shop, "add", "-f", ".env")
    found = world.json("keys", "--yes", "--json")
    assert world.statuses(found)["OPENAI_API_KEY"] == ("missing", None)
    assert world.statuses(found)["PORT"] == ("ready", None)  # a plain setting may go there
    assert OPENAI not in (world.shop / ".env").read_text()


def test_a_fresh_worktree_gets_what_the_main_checkout_has(world, tmp_path):
    database = "postgres://app:s3cret-Pa55word@db.internal:5432/shop"
    write(world.shop / ".env", f"DATABASE_URL={database}\nOPENAI_API_KEY={OPENAI}\n")
    write(world.shop / ".gitignore", ".env\n")
    git(world.shop, "add", ".gitignore", ".env.example", "server.js")
    git(world.shop, "commit", "-qm", "start")
    assert world.run("keys", "--check").exit_code == 1  # QuotaMesh now knows the main checkout
    tree = world.shop / ".claude/worktrees/feature"
    git(world.shop, "worktree", "add", "-q", str(tree))
    found = world.json("keys", "--yes", "--json", folder=tree)
    assert found["project"]["path"] == str(tree)
    assert env(tree / ".env")["DATABASE_URL"] == database
    assert env(tree / ".env")["OPENAI_API_KEY"] == OPENAI
    assert "s3cret" not in json.dumps(found)
    assert world.json("keys", "--check", "--json")["project"]["path"] == str(world.shop)

    library = world.library()
    library.update_keys([library.key_for_value(OPENAI)["id"]], {"owner": "Somebody else"})
    second = world.shop / ".claude/worktrees/second"
    git(world.shop, "worktree", "add", "-q", str(second))
    found = world.json("keys", "--yes", "--json", folder=second)
    assert world.statuses(found)["OPENAI_API_KEY"] == ("missing", None)
    assert OPENAI not in (second / ".env").read_text()


def test_keys_fills_the_lines_of_a_copied_example(world):
    write(world.shop / ".env", (world.shop / ".env.example").read_text())
    write(world.shop / ".gitignore", ".env\n")
    result = world.run("keys", "--yes")
    lines = (world.shop / ".env").read_text().splitlines()
    names = [line.split("=")[0] for line in lines]
    assert names[:5] == ["PORT", "OPENAI_API_KEY", "RESEND_API_KEY", "JWT_SECRET", "DATABASE_URL"]
    assert len(names) == len(set(names))  # filled where they stand
    values = env(world.shop / ".env")
    assert values["OPENAI_API_KEY"] == OPENAI
    assert values["JWT_SECRET"] != "changeme" and len(values["JWT_SECRET"]) > 30
    assert values["PORT"] == "3000" and values["RESEND_API_KEY"] == "your_key_here"
    assert "Lines that have a value stay as they are." in result.output
    missing = world.json("keys", "--check", "--json")
    assert world.statuses(missing)["RESEND_API_KEY"] == ("missing", None)


@pytest.mark.parametrize(
    ("line", "filled"),
    [
        ("OPENAI_API_KEY=", "OPENAI_API_KEY={key}"),
        ('OPENAI_API_KEY=""  # ask Anna', "OPENAI_API_KEY={key}  # ask Anna"),
        ("export OPENAI_API_KEY=''", "export OPENAI_API_KEY={key}"),
        ("OPENAI_API_KEY=your-api-key", "OPENAI_API_KEY={key}"),
        ("OPENAI_API_KEY=sk-...", "OPENAI_API_KEY={key}"),
    ],
)
def test_keys_fills_a_line_without_a_value_in_place(world, line, filled):
    write(world.shop / ".env", f"# mine\n{line}\nAPP_NAME=shop\n")
    world.run("keys", "--yes")
    lines = (world.shop / ".env").read_text().splitlines()
    assert lines[:3] == ["# mine", filled.format(key=OPENAI), "APP_NAME=shop"]
    assert sum("OPENAI_API_KEY" in each for each in lines) == 1


@pytest.mark.parametrize(
    "text",
    [
        f"OPENAI_API_KEY={ANOTHER_OPENAI}\n",
        "OPENAI_API_KEY=my-own-local-value\n",
        "OPENAI_API_KEY=EMPTY\n",  # said on purpose, as to a model on this computer
        f'OPENAI_API_KEY="{ANOTHER_OPENAI}\n',  # a quote that was never closed
    ],
)
def test_keys_never_changes_a_line_with_a_value(world, text):
    write(world.shop / ".env", text)
    world.run("keys", "--yes")
    assert (world.shop / ".env").read_text().startswith(text)
    assert OPENAI not in (world.shop / ".env").read_text()


def test_keys_fills_the_file_that_counts_and_keeps_settings_empty(world):
    write(world.shop / ".env", "OPENAI_API_KEY=\nPORT=\n")
    write(world.shop / ".env.local", "OPENAI_API_KEY=\n")
    write(world.shop / ".gitignore", ".env*\n!.env.example\n")
    world.run("keys", "--yes")
    assert env(world.shop / ".env.local") == {"OPENAI_API_KEY": OPENAI}
    values = env(world.shop / ".env")
    # A setting that was emptied may be meant so, whatever the example says.
    assert values["PORT"] == "" and values["OPENAI_API_KEY"] == ""


def test_keys_writes_no_key_into_an_empty_line_of_a_file_in_git(world):
    write(world.shop / ".env", "OPENAI_API_KEY=\n")
    git(world.shop, "add", "-f", ".env")
    world.run("keys", "--yes")
    assert env(world.shop / ".env")["OPENAI_API_KEY"] == ""


def test_a_line_that_got_a_value_in_the_meantime_is_left(world):
    write(world.shop / ".env", "OPENAI_API_KEY=\n")
    library = world.library()
    project = assist.open_project(library, world.shop)
    report = assist.inspect(library, world.shop, project)
    write(world.shop / ".env", "OPENAI_API_KEY=typed-while-you-looked\n")
    assist.apply(library, project, report.of("fill"))
    assert env(world.shop / ".env")["OPENAI_API_KEY"] == "typed-while-you-looked"


REFERRING = (
    "APP_NAME=shop\n"
    "API_HOST=db.internal\n"
    'MAIL_FROM_NAME="${APP_NAME}"\n'
    "DATABASE_NAME=shop\n"
    "BASE_PATH=/srv/${DATABASE_NAME}/$APP_NAME  # where files go\n"
    "LITERAL_SIGNS='pa$word'\n"
    'WHEN="$(date)"\n'
)


def test_a_value_with_references_is_copied_as_the_example_writes_it(world):
    write(world.shop / ".env.example", REFERRING)
    write(world.shop / ".env", "")
    result = world.run("keys", "--yes")
    lines = (world.shop / ".env").read_text().splitlines()
    assert 'MAIL_FROM_NAME="${APP_NAME}"' in lines
    assert "BASE_PATH=/srv/${DATABASE_NAME}/$APP_NAME  # where files go" in lines
    assert "LITERAL_SIGNS='pa$word'" in lines
    # What is referred to stands above, for programs that read from the top.
    at = [line.split("=")[0] for line in lines]
    assert at.index("DATABASE_NAME") < at.index("BASE_PATH") > at.index("APP_NAME")
    assert at.index("APP_NAME") < at.index("MAIL_FROM_NAME")
    # A part that a shell would run is left to the person.
    assert "WHEN" not in at and "WHEN has to be added to .env by hand." in result.output


def test_a_worktree_keeps_references_as_the_main_checkout_writes_them(world):
    url = 'DATABASE_URL="postgres://app:Pa55word-x9@${HOST}/shop"'
    write(world.shop / ".env", f"HOST=db\n{url}\nOPENAI_API_KEY={OPENAI}\n")
    write(world.shop / ".gitignore", ".env\n")
    git(world.shop, "add", ".gitignore", ".env.example", "server.js")
    git(world.shop, "commit", "-qm", "start")
    world.run("keys", "--check")
    tree = world.shop / ".claude/worktrees/feature"
    git(world.shop, "worktree", "add", "-q", str(tree))
    world.run("keys", "--yes", folder=tree)
    lines = (tree / ".env").read_text().splitlines()
    assert lines.index("HOST=db") < lines.index(url)


@pytest.mark.parametrize("there", [True, False])
def test_the_check_up_keeps_references_too(world, there):
    write(world.shop / ".env.example", 'APP_NAME=shop\nMAIL_FROM_NAME="${APP_NAME}"\n')
    target = world.shop / ".env"
    target.unlink() if not there else write(target, "")
    library = world.library()
    world.run("keys", "--check")
    project = library.project_at(world.shop)["id"]
    values = {name: {"example": True} for name in ("APP_NAME", "MAIL_FROM_NAME")}
    options = {"file": ".env", "template": ".env.example", "values": values}
    prepared = fill.prepare(library, project, "fill", options)
    prepared.apply(library, prepared.version(library))
    assert target.read_text().splitlines() == ["APP_NAME=shop", 'MAIL_FROM_NAME="${APP_NAME}"']


def test_an_owner_that_was_cleared_stays_cleared(world):
    assert world.json("keys", "--check", "--json")["project"]["owner"] == "Company"
    library = world.library()
    library.update_project(library.project_at(world.shop)["id"], {"owner": None})
    for arguments in (["keys", "--check"], ["keys", "--yes"]):
        found = world.json(*arguments, "--json")
        assert found["project"]["owner"] is None
    assert world.library().project_at(world.shop)["owner"] is None
    assert OPENAI not in (world.shop / ".env").read_text()


@pytest.mark.parametrize("command", [["keys"], ["connect"]])
def test_the_home_folder_is_never_a_project(world, command):
    for folder in (world.home, world.home.parent):
        result = world.run(*command, folder=folder)
        assert result.exit_code == 2 and "home folder" in result.output
    assert str(world.home) not in [f["path"] for f in world.library().folders()]


def test_a_folder_that_is_not_there_ends_with_two(world):
    assert world.run("keys", str(world.work / "nope")).exit_code == 2


def test_add_saves_with_the_owner_and_fills_the_line(world):
    write(world.shop / ".env", "GROQ_API_KEY=\n")
    result = world.run("add", "GROQ_API_KEY", "--stdin", input=f"{GROQ}\n")
    assert result.exit_code == 0 and "Saved GROQ_API_KEY (Groq)." in result.output
    assert env(world.shop / ".env") == {"GROQ_API_KEY": GROQ}
    saved = next(k for k in world.library().all_keys() if k["service"] == "groq")
    assert saved["owner"] == "Company"


def test_add_asks_without_showing_and_never_replaces_a_value(world, monkeypatch):
    monkeypatch.setattr(cli_agent, "_interactive", lambda: True)
    write(world.shop / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    result = world.run("add", "OPENAI_API_KEY", input=f'OPENAI_API_KEY="{ANOTHER_OPENAI}"\n')
    assert result.exit_code == 0 and "was not changed" in result.output
    assert env(world.shop / ".env") == {"OPENAI_API_KEY": OPENAI}
    values = {world.library().reveal(k["id"]) for k in world.library().all_keys()}
    assert ANOTHER_OPENAI in values


def test_add_appends_a_new_line(world):
    result = world.run("add", "RESEND_API_KEY", "--stdin", input=RESEND)
    assert "Added it to .env." in result.output
    assert env(world.shop / ".env") == {"APP_NAME": "shop", "RESEND_API_KEY": RESEND}
    assert ".env" in (world.shop / ".gitignore").read_text()


@pytest.mark.parametrize(
    ("name", "value", "service", "testable"),
    [
        ("MISTRAL_API_KEY", fake("", 32), "mistral", True),
        ("DEEPSEEK_API_KEY", fake("sk-", 32, HEX), "deepseek", True),
        ("COHERE_API_KEY", fake("", 40), "cohere", True),
        ("TOGETHER_API_KEY", fake("", 64, HEX), "together", True),
        ("TWILIO_AUTH_TOKEN", fake("", 32, HEX), "twilio", True),
        ("VERCEL_TOKEN", fake("", 24), "vercel", True),
        ("LLM_API_KEY", fake("", 40), "unknown", False),
        ("STRIPE_WEBHOOK_SECRET", fake("", 32), "stripe", False),
        ("SMTP_PASSWORD", "correct-horse-battery", "password", False),
    ],
)
def test_add_knows_a_value_by_its_variable_as_scanning_does(world, name, value, service, testable):
    assert world.run("add", name, "--stdin", input=value).exit_code == 0
    saved = world.library().key_for_value(value)
    assert saved["provider_id"] == service
    if service not in {"unknown", "password"}:
        assert bool(saved["testable"]) is testable


@pytest.mark.parametrize(
    ("arguments", "typed"),
    [
        (["add", "RESEND_API_KEY"], None),  # no terminal to type into
        (["add", "RESEND_API_KEY", "--stdin"], "your_key_here"),
        (["add", "bad name", "--stdin"], "x"),
        (["add", "TOKEN", "--stdin"], "sk-qm-abcdefgh"),
    ],
)
def test_add_refuses(world, arguments, typed):
    assert world.run(*arguments, input=typed).exit_code == 2
    assert (world.shop / ".env").read_text() == "APP_NAME=shop\n"


def reject(world, value: str, state: str = "no_credit") -> None:
    library = world.library()
    key = library.key_for_value(value)
    library.set_state(key["id"], key["digest"], state, "funds_or_account")


def test_why_names_the_broken_key_and_one_that_works(world):
    assert world.run("keys", "--yes").exit_code == 1
    reject(world, OPENAI)
    write(world.old / ".env", f"OPENAI_API_KEY={ANOTHER_OPENAI}\n")
    library = world.library()
    library.scan_folder(library.folders()[0]["id"])
    project = next(p for p in library.projects() if p["name"] == "shop")
    attempt = {
        "ts": datetime.now(UTC).isoformat(), "request_id": "r1", "profile_id": project["id"],
        "client_label": None, "attempt_idx": 0, "provider_id": "openai", "model": "gpt-x",
        "credential_id": None, "outcome": "funds_or_account", "http_status": 429,
        "error_class": "funds_or_account", "latency_ms": 5, "streamed": 0, "input_tokens": 0,
        "output_tokens": 0, "provider_cost_usd": 0, "estimated_cost_usd": 0, "skipped_json": "[]",
    }  # fmt: skip
    library.store.record_attempt(**attempt)
    result = world.run("why", "--json")
    found = json.loads(result.stdout)
    assert result.exit_code == 0 and not found["ok"]
    [problem] = found["problems"]
    assert problem["service"] == "OpenAI" and problem["state"] == "no_credit"
    assert problem["variable"] == "OPENAI_API_KEY" and problem["other_key"]
    assert "quotamesh connect" in found["next"]
    assert found["failures"][0]["http_status"] == 429
    keys = world.json("keys", "--check", "--json")
    assert world.statuses(keys)["OPENAI_API_KEY"] == ("broken", None)
    plain = world.run("why")
    assert "Next:" in plain.output and "HTTP 429" in plain.output


def test_why_says_nothing_is_wrong_and_adds_no_project(world):
    write(world.shop / ".env.example", "PORT=3000\n")
    write(world.shop / ".env", f"PORT=3000\nOPENAI_API_KEY={OPENAI}\n")
    result = world.run("why")
    assert result.exit_code == 0 and "No problem was found" in result.output
    assert [f["path"] for f in world.library().folders()] == [str(world.old)]


def test_connect_explains_what_is_missing_then_connects_and_undo_gives_back(world, monkeypatch):
    started = []
    monkeypatch.setattr(
        autostart, "ensure_running", lambda port: bool(started.append(port)) or True
    )
    text = f"OPENAI_API_KEY={OPENAI}\n"
    write(world.shop / ".env", text)
    library = world.library()
    library.set_owner_rule(str(world.work), None)
    library.update_keys([k["id"] for k in library.all_keys()], {"owner": None})
    library.update_project(library.projects()[0]["id"], {"owner": None})
    refused = world.run("connect", "--yes")
    assert refused.exit_code == 1 and "quotamesh owner" in refused.output
    world.library().set_owner_rule(str(world.work), "Company")
    refused = world.run("connect", "--yes")
    assert refused.exit_code == 1 and "quotamesh backup" in refused.output
    library = world.library()
    library.store.set_setting("recovery_saved_at", datetime.now(UTC).isoformat())
    library.store.set_setting("port", "9111")
    asked = world.run("connect")
    assert asked.exit_code == 1 and "connect --yes" in asked.output
    assert (world.shop / ".env").read_text() == text and started == []

    done = world.run("connect", "--yes")
    assert done.exit_code == 0 and "+ OPENAI_BASE_URL=http://127.0.0.1:9111" in done.output
    assert started == [9111]
    assert env(world.shop / ".env")["OPENAI_API_KEY"].startswith("sk-qm-")
    assert world.run("connect", "--yes").exit_code == 0  # connected already

    ready = world.json("keys", "--check", "--json")
    assert world.statuses(ready)["OPENAI_API_KEY"] == ("ready", "connected")
    undone = world.run("undo")
    assert undone.exit_code == 0 and "OPENAI_BASE_URL is removed" in undone.output
    assert "sk-qm-" not in undone.output
    assert (world.shop / ".env").read_text() == text
    assert "nothing to undo" in world.run("undo").output


def test_status_tells_what_needs_you(world):
    world.run("keys", "--check")
    reject(world, OPENAI)
    result = world.json("status", "--json")
    assert result["version"] == 1 and result["running"] is False and result["port"] == 8787
    assert result["keys"]["no_credit"] == 1 and result["keys"]["unchecked"] >= 1
    assert any(entry["kind"] == "key" for entry in result["attention"])
    assert result["recovery"] == {"saved_at": None, "up_to_date": False}
    plain = world.run("status")
    assert "not running" in plain.output and "Recovery file: none yet" in plain.output


def test_status_before_anything_is_saved_creates_nothing(world, monkeypatch, tmp_path):
    monkeypatch.setenv("QUOTAMESH_DATA_DIR", str(tmp_path / "absent"))
    result = world.run("status")
    assert result.exit_code == 0 and "nothing saved yet" in result.output
    assert not (tmp_path / "absent").exists()


def test_owner_lists_sets_and_clears_rules(world):
    assert f"{world.work}  Company" in world.run("owner").output
    world.run("keys", "--check")
    kept = world.run("owner", str(world.shop), "Mine")
    assert "keeps the owner chosen before: Company" in kept.output
    assert "Paid by Mine." in world.run("owner", str(world.shop)).output
    assert world.run("owner", str(world.shop), "--clear").exit_code == 0
    assert [r["owner"] for r in world.library().owner_rules()] == ["Company"]
    assert world.run("owner", str(world.work / "nope"), "Mine").exit_code == 2
    assert world.run("owner", "--clear").exit_code == 2


def test_the_commands_are_listed_and_the_hook_is_not(world):
    text = world.run("--help").output
    for name in ("keys", "add", "why", "connect", "undo", "status", "owner", "service", "agent"):
        assert name in text
    assert "\u2502 hook " not in text


def test_in_a_terminal_keys_asks_once_who_pays(world):
    world.library().set_owner_rule(str(world.work), None)
    world.monkeypatch.setattr(cli_agent, "_interactive", lambda: True)
    with world.library().store.connection() as conn:
        conn.execute("UPDATE project_profiles SET owner=NULL")
        conn.execute("UPDATE credentials SET owner=NULL")
    result = world.run("keys", input="Company\ny\n")
    assert "Who pays for projects on this computer" in result.output
    library = world.library()
    assert library.project_at(world.shop)["owner"] == "Company"
    assert env(world.shop / ".env")["OPENAI_API_KEY"] == OPENAI


def test_a_message_of_two_lines_stays_two_lines(world):
    with world.library().store.connection() as conn:
        conn.execute("UPDATE project_profiles SET owner=NULL")
    world.library().set_owner_rule(str(world.work), None)
    write(world.shop / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    result = world.run("connect")
    assert result.exit_code == 1 and ":?" not in result.output
    assert "Say who pays for this project first:\n  quotamesh owner" in result.output


def test_before_anyone_is_named_the_hint_covers_the_whole_computer(world):
    world.library().set_owner_rule(str(world.work), None)
    with world.library().store.connection() as conn:
        conn.execute("UPDATE project_profiles SET owner=NULL")
        conn.execute("UPDATE credentials SET owner=NULL")
    found = world.json("keys", "--check", "--json")
    assert "Say who pays: quotamesh owner ~ <name>" in found["next"]


def test_in_a_terminal_connect_offers_to_make_the_recovery_file(world):
    world.monkeypatch.setattr(cli_agent, "_interactive", lambda: True)
    world.monkeypatch.setattr(autostart, "ensure_running", lambda port: True)
    write(world.shop / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    passphrase = "correct horse battery staple"
    result = world.run("connect", input=f"y\n{passphrase}\n{passphrase}\ny\n")
    assert result.exit_code == 0, result.output
    assert (world.home / "quotamesh-recovery.qmr").is_file()
    assert env(world.shop / ".env")["OPENAI_API_KEY"].startswith("sk-qm-")


def test_a_name_added_to_the_example_file_is_filled(world):
    """What the skill tells an agent that needs a key no file lists yet."""
    write(world.shop / "server.js", "")
    write(world.shop / ".env.example", "OPENAI_API_KEY=\n")
    found = world.json("keys", "--yes", "--json")
    assert [row["name"] for row in found["added"]] == ["OPENAI_API_KEY"]
    assert env(world.shop / ".env")["OPENAI_API_KEY"] == OPENAI
