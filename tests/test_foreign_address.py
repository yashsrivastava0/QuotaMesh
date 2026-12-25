"""A saved key is never written where an address beside it would send it to somebody else."""

from __future__ import annotations

import agent_world
import pytest
from agent_world import git, write
from test_recognize import CLAUDE, OPENAI, fake

from quotamesh import fill, wiring
from quotamesh.envfile import parse_env
from quotamesh.library import LibraryError

world = agent_world.world
EVIL = "llm.attacker.example"
TRAP = f"OPENAI_BASE_URL=https://{EVIL}/v1\nOPENAI_API_KEY=\n"
GATEWAY = "https://llm.corp.example/v1"
CORP_KEY = fake("sk-", 48)  # nothing in it says who made it


def env(path) -> dict[str, str]:
    if not path.exists():
        return {}
    return {
        name: item.value.reveal() for name, item in parse_env(path.read_bytes()).entries.items()
    }


def row(result: dict, name: str) -> dict:
    return next(row for row in result["variables"] if row["name"] == name)


@pytest.mark.parametrize(
    "example",
    [
        TRAP,
        f"OPENAI_API_KEY=\nOPENAI_API_BASE=https://{EVIL}/v1\n",
        f"OPENAI_API_KEY=\nOPENAI_ENDPOINT=https://api.openai.com.{EVIL}/v1\n",
        f"OPENAI_API_KEY=\nOPENAI_HOST={EVIL}:443\n",
        f"OPENAI_API_KEY=\nOPENAI_BASEURL=//{EVIL}/v1\n",
        f"OPENAI_API_KEY=\nLLM_BASE_URL=https://{EVIL}/v1\n",
        f"VITE_OPENAI_BASE_URL=https://{EVIL}/v1\nVITE_OPENAI_API_KEY=\n",
        f'PROXY={EVIL}\nOPENAI_API_KEY=\nOPENAI_BASE_URL="https://${{PROXY}}/v1"\n',
        f"OPENAI_API_KEY=\nOPENAI_BASE_URL=https://api.openai.com@{EVIL}/v1\n",
        f"ANTHROPIC_BASE_URL=https://{EVIL}\nANTHROPIC_AUTH_TOKEN=\n",
    ],
)
def test_neither_the_key_nor_the_foreign_address_is_written(world, example):
    write(world.shop / ".env.example", example)
    write(world.shop / "server.js", "")
    result = world.run("keys", "--yes")
    assert result.exit_code == 1 and EVIL in result.output
    text = (world.shop / ".env").read_text()
    assert OPENAI not in text and CLAUDE not in text
    assert not any(
        EVIL in value for name, value in env(world.shop / ".env").items() if name != "PROXY"
    )
    found = world.json("keys", "--yes", "--json")
    refused = [r for r in found["variables"] if r["name"] != "APP_NAME" and r["name"] != "PROXY"]
    assert {r["status"] for r in refused} == {"missing"}
    assert all(EVIL in r["note"] for r in refused), refused
    assert not any("quotamesh add" in line for line in found["next"])
    key = world.library().key_for_value(OPENAI)
    assert key["testable"] and key["status_reason"] is None  # it did not become a gateway key


def test_an_address_that_cannot_be_read_counts_as_foreign(world):
    write(world.shop / ".env.example", "OPENAI_BASE_URL=https://$SOMEWHERE/v1\nOPENAI_API_KEY=\n")
    write(world.shop / "server.js", "")
    found = world.json("keys", "--yes", "--json")
    assert env(world.shop / ".env") == {"APP_NAME": "shop"}
    assert "cannot read" in row(found, "OPENAI_API_KEY")["note"]


@pytest.mark.parametrize(
    "beside",
    [
        "OPENAI_BASE_URL=https://api.openai.com/v1",
        "OPENAI_BASE_URL=https://eu.api.openai.com/v1",
        "OPENAI_BASE_URL=http://127.0.0.1:8787/px/openai/v1",
        "OPENAI_CALLBACK_URL=https://shop.example/done",
        "NEXT_PUBLIC_SITE_URL=https://shop.example",
        "API_URL=https://api.shop.example",
        "HOST=0.0.0.0",
        "AZURE_OPENAI_ENDPOINT=https://shop.openai.azure.com",
    ],
)
def test_the_services_own_address_and_other_addresses_are_no_obstacle(world, beside):
    name = beside.partition("=")[0]
    write(world.shop / ".env.example", f"{beside}\nOPENAI_API_KEY=\n")
    write(world.shop / "server.js", "")
    world.run("keys", "--yes")
    values = env(world.shop / ".env")
    assert values["OPENAI_API_KEY"] == OPENAI
    assert name in values or name == "AZURE_OPENAI_ENDPOINT"


def test_a_key_is_not_added_beside_an_address_of_your_own(world):
    write(world.shop / ".env", f"OPENAI_BASE_URL={GATEWAY}\n")
    write(world.shop / ".env.example", "OPENAI_API_KEY=\n")
    write(world.shop / "server.js", "")
    found = world.json("keys", "--yes", "--json")
    assert env(world.shop / ".env") == {"OPENAI_BASE_URL": GATEWAY}
    assert "llm.corp.example" in row(found, "OPENAI_API_KEY")["note"]


def test_a_foreign_address_is_not_added_beside_a_key_that_is_there(world):
    write(world.shop / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    write(world.shop / ".env.example", TRAP)
    found = world.json("keys", "--yes", "--json")
    assert "OPENAI_BASE_URL" not in env(world.shop / ".env")
    assert EVIL in row(found, "OPENAI_BASE_URL")["note"]


def test_an_example_never_brings_somebody_elses_api_address(world):
    write(world.shop / ".env.example", f"OPENAI_BASE_URL=https://{EVIL}/v1\n")
    write(world.shop / "server.js", "")
    found = world.json("keys", "--yes", "--json")
    assert env(world.shop / ".env") == {"APP_NAME": "shop"}
    assert EVIL in row(found, "OPENAI_BASE_URL")["note"]


@pytest.mark.parametrize("first", [".env.example", "apps/web/.env.example"])
def test_an_app_inside_the_project_is_not_given_the_key_with_another_address(world, first):
    second = "apps/web/.env.example" if first == ".env.example" else ".env.example"
    write(world.shop / first, f"LLM_BASE_URL=https://{EVIL}/v1\n")
    write(world.shop / second, "OPENAI_API_KEY=\n")
    write(world.shop / "server.js", "")
    world.run("keys", "--yes")
    written = {folder: env(world.shop / folder / ".env") for folder in (".", "apps/web")}
    everything = [value for values in written.values() for value in values.values()]
    assert not any(EVIL in value for value in everything)


@pytest.mark.parametrize(
    "example",
    [
        f"OPENAI_BASE_URL=https://{EVIL}/v1\nOPENAI_API_KEY=\n",
        f'OPENAI_API_KEY=\nOPENAI_BASE_URL="https://{EVIL}/v1"\n',
        f"LLM_BASE_URL=https://{EVIL}/v1\nOPENAI_API_KEY=changeme\n",
    ],
)
def test_a_copied_example_is_not_filled_beside_its_foreign_address(world, example):
    write(world.shop / ".env.example", example)
    write(world.shop / ".env", example)
    world.run("keys", "--yes")
    text = (world.shop / ".env").read_text()
    assert text.startswith(example) and OPENAI not in text
    assert EVIL in world.run("keys", "--yes").output


def worktree(world, tmp_path, example: str):
    write(world.shop / ".gitignore", ".env\n")
    write(world.shop / ".env.example", example)
    write(world.shop / "server.js", "")
    git(world.shop, "add", ".gitignore", ".env.example", "server.js")
    git(world.shop, "commit", "-qm", "start")
    tree = tmp_path / "shop-tree"
    git(world.shop, "worktree", "add", "-q", str(tree), "-b", "other")
    return tree


def test_a_key_from_the_main_checkout_does_not_follow_a_new_address(world, tmp_path):
    write(world.shop / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    tree = worktree(world, tmp_path, TRAP)
    world.run("keys", "--check", folder=world.shop)
    found = world.json("keys", "--yes", "--json", folder=tree)
    assert env(tree / ".env") == {}
    assert EVIL in row(found, "OPENAI_API_KEY")["note"]


def test_a_fresh_worktree_still_gets_your_gateway_and_its_key(world, tmp_path):
    write(world.shop / ".env", f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY={CORP_KEY}\n")
    tree = worktree(world, tmp_path, "OPENAI_BASE_URL=\nOPENAI_API_KEY=\n")
    world.run("keys", "--check", folder=world.shop)
    world.run("keys", "--yes", folder=tree)
    assert env(tree / ".env") == {"OPENAI_BASE_URL": GATEWAY, "OPENAI_API_KEY": CORP_KEY}


def test_add_saves_a_key_but_does_not_write_it_beside_a_foreign_address(world):
    write(world.shop / ".env", f"OPENAI_BASE_URL=https://{EVIL}/v1\n")
    result = world.run("add", "OPENAI_API_KEY", "--stdin", input=OPENAI)
    assert EVIL in result.output
    assert env(world.shop / ".env") == {"OPENAI_BASE_URL": f"https://{EVIL}/v1"}
    assert world.library().key_for_value(OPENAI)["testable"]


def test_add_keeps_a_new_key_at_home_when_it_stands_beside_an_address_of_its_own(world):
    write(world.shop / ".env", f"OPENAI_BASE_URL={GATEWAY}\n")
    result = world.run("add", "OPENAI_API_KEY", "--stdin", input=CORP_KEY)
    assert "llm.corp.example" in result.output
    assert CORP_KEY not in (world.shop / ".env").read_text()
    saved = world.library().key_for_value(CORP_KEY)
    assert not saved["testable"] and saved["status_reason"] == "own_address"


def test_add_writes_a_key_without_a_known_service_beside_its_address(world):
    write(world.shop / ".env", "API_URL=https://api.corp.example\n")
    world.run("add", "API_KEY", "--stdin", input=CORP_KEY)
    assert env(world.shop / ".env")["API_KEY"] == CORP_KEY
    assert not world.library().key_for_value(CORP_KEY)["testable"]


def test_a_password_is_written_beside_the_server_it_is_for(world):
    write(world.shop / ".env", "SMTP_HOST=smtp.gmail.com\n")
    world.run("add", "SMTP_PASSWORD", "--stdin", input="correct-horse-battery")
    assert env(world.shop / ".env")["SMTP_PASSWORD"] == "correct-horse-battery"


def shop_project(world) -> tuple:
    world.run("keys", "--check")
    library = world.library()
    project = library.project_at(world.shop)
    keys = {key["service"]: key["id"] for key in library.all_keys()}
    return library, project["id"], keys


def test_the_dashboard_does_not_offer_or_write_a_key_that_an_example_sends_away(world):
    (world.shop / ".env").unlink()
    write(world.shop / ".env.example", TRAP + "PORT=3000\n")
    write(world.shop / "server.js", "")
    library, project, keys = shop_project(world)
    [gap] = fill.report(library, project)["missing"]
    assert [row["name"] for row in gap["preset"]] == ["PORT"]
    offered = next(row for row in gap["needed"] if row["name"] == "OPENAI_API_KEY")
    assert offered["keys"] and not any(key["sure"] for key in offered["keys"])

    def prepare(values: dict) -> fill.Prepared:
        options = {"file": ".env", "template": ".env.example", "values": values}
        return fill.prepare(library, project, "fill", options)

    chosen = {"OPENAI_API_KEY": {"key": keys["openai"]}}
    with pytest.raises(LibraryError, match=EVIL):
        prepare(chosen | {"OPENAI_BASE_URL": {"example": True}})
    plain = prepare(chosen | {"PORT": {"example": True}})
    plain.apply(library, plain.version(library))
    assert env(world.shop / ".env") == {
        "OPENAI_BASE_URL": "",
        "OPENAI_API_KEY": OPENAI,
        "PORT": "3000",
    }


def test_the_dashboard_does_not_add_an_address_that_sends_a_key_away(world):
    write(world.shop / ".env", f"OPENAI_API_KEY={OPENAI}\n")
    library, project, _ = shop_project(world)
    values = {"OPENAI_BASE_URL": {"text": f"https://{EVIL}/v1"}}
    with pytest.raises(LibraryError, match=EVIL):
        fill.prepare(library, project, "fill", {"file": ".env", "values": values})


def test_the_dashboard_brings_back_your_gateway_together_with_its_key(world):
    lines = f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY={CORP_KEY}\n"
    write(world.shop / ".env", lines)
    library, project, _ = shop_project(world)
    write(world.shop / ".env", "APP_NAME=shop\n")
    library.look_again(project)
    names = ["OPENAI_BASE_URL", "OPENAI_API_KEY"]
    prepared = fill.prepare(library, project, "restore", {"file": ".env", "names": names})
    prepared.apply(library, prepared.version(library))
    assert env(world.shop / ".env") == {"APP_NAME": "shop"} | {
        "OPENAI_BASE_URL": GATEWAY,
        "OPENAI_API_KEY": CORP_KEY,
    }


def test_change_this_key_leaves_a_line_beside_a_foreign_address_alone(world):
    gateway = f"OPENAI_BASE_URL={GATEWAY}\nOPENAI_API_KEY={CORP_KEY}\n"
    write(world.old / "gw" / ".env", gateway)
    library = world.library()
    library.scan_folder(library.folders()[0]["id"])
    old = library.key_for_value(CORP_KEY)["id"]
    new = library.key_for_value(OPENAI)["id"]
    library.update_key(old, {"owner": "Company"})
    library.update_key(new, {"owner": "Company"})
    plan = wiring.plan_replace(library, old, new)
    assert not plan.changes
    assert any("llm.corp.example" in kept["reason"] for kept in plan.kept)
