"""`quotamesh agent on|off` for Claude Code and Codex, and the dashboard's setup routes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import agent_world
import httpx
import pytest
from agent_world import write

from quotamesh import agents, autostart
from quotamesh.app import create_app

FOREIGN = {
    "permissions": {"allow": ["Bash(ls)"]},
    "model": "opus",
    "note": "café",
    "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "./mine.sh"}]}],
    },
}

world = agent_world.world


def settings(world, agent: str) -> Path:
    name = {"claude": ".claude/settings.json", "codex": ".codex/hooks.json"}[agent]
    return world.home / name


def skill(world, agent: str) -> Path:
    base = {"claude": ".claude", "codex": ".agents"}[agent]
    return world.home / base / "skills/keys/SKILL.md"


def commands(data: dict) -> list[str]:
    return [
        handler["command"]
        for groups in data["hooks"].values()
        for group in groups
        for handler in group["hooks"]
    ]


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_on_and_off_keep_everything_that_was_there(world, agent):
    write(settings(world, agent), json.dumps(FOREIGN, ensure_ascii=False))
    result = world.run("agent", "on", f"--{agent}")
    assert result.exit_code == 0 and "on." in result.output
    data = json.loads(settings(world, agent).read_text(encoding="utf-8"))
    assert {k: v for k, v in data.items() if k != "hooks"} == {
        k: v for k, v in FOREIGN.items() if k != "hooks"
    }
    assert data["hooks"]["Stop"] == FOREIGN["hooks"]["Stop"]
    assert data["hooks"]["PreToolUse"][0] == FOREIGN["hooks"]["PreToolUse"][0]
    ours = [line for line in commands(data) if "quotamesh" in line]
    assert {line.split()[-1] for line in ours} == {"session-start", "plan", "commit"}
    program = Path(sys.executable).as_posix()  # forward slashes on Windows, for Git Bash and cmd
    assert all(line.startswith(f'"{program}" -P -m quotamesh hook ') for line in ours)
    matchers = [group.get("matcher") for group in data["hooks"]["PreToolUse"]]
    wanted = {"claude": "ExitPlanMode", "codex": "^update_plan$"}[agent]
    assert wanted in matchers
    text = skill(world, agent).read_text(encoding="utf-8")
    assert text.startswith("---\nname: keys\ndescription: ") and "keys --check --json" in text
    assert "add NAME" in text and "Never ask the user to paste a key" in text

    written = settings(world, agent).read_bytes()
    assert world.run("agent", "on", f"--{agent}").exit_code == 0
    assert settings(world, agent).read_bytes() == written  # twice is the same as once
    assert f"{agents.AGENTS[agent][0]}: on" in world.run("agent", "status").output

    assert world.run("agent", "off").exit_code == 0
    assert json.loads(settings(world, agent).read_text(encoding="utf-8")) == FOREIGN
    assert not skill(world, agent).exists() and not skill(world, agent).parent.exists()
    assert f"{agents.AGENTS[agent][0]}: off" in world.run("agent", "status").output


def test_an_entry_of_somebody_else_in_our_group_stays(world):
    world.run("agent", "on", "--claude")
    data = json.loads(settings(world, "claude").read_text())
    data["hooks"]["SessionStart"][0]["hooks"].append({"type": "command", "command": "echo hi"})
    write(settings(world, "claude"), json.dumps(data))
    world.run("agent", "off", "--claude")
    left = json.loads(settings(world, "claude").read_text())
    assert commands(left) == ["echo hi"]


def test_a_settings_file_that_did_not_exist_is_gone_again(world):
    world.run("agent", "on", "--claude")
    world.run("agent", "off", "--claude")
    assert not settings(world, "claude").exists()


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"hooks": 5}'])
def test_a_file_that_cannot_be_kept_is_left_alone(world, text):
    write(settings(world, "claude"), text)
    result = world.run("agent", "on", "--claude", "--codex")
    assert result.exit_code == 2 and "left as it is" in result.output
    assert settings(world, "claude").read_text() == text
    assert not skill(world, "claude").exists()
    assert settings(world, "codex").exists()  # the other agent was still set up


def test_a_keys_skill_of_your_own_is_never_touched(world):
    write(skill(world, "claude"), "---\nname: keys\n---\nMy own.\n")
    result = world.run("agent", "on", "--claude")
    assert "skill of your own" in result.output and settings(world, "claude").exists()
    world.run("agent", "off")
    assert skill(world, "claude").read_text() == "---\nname: keys\n---\nMy own.\n"


def test_without_a_choice_the_agents_on_this_computer_are_set_up(world, monkeypatch):
    monkeypatch.setattr(agents.shutil, "which", lambda name, **_: None)
    (world.home / ".codex").mkdir()
    write(world.home / ".codex/config.toml", "[[hooks.PreToolUse]]\n")
    result = world.run("agent", "on")
    assert "Codex: on" in result.output and "Claude Code" not in result.output
    assert "/hooks" in result.output and "two places" in result.output
    assert not (world.home / ".claude").exists()


def test_the_agents_own_folders_can_be_elsewhere(world, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    world.run("agent", "on", "--claude", "--codex")
    assert (tmp_path / "claude/settings.json").is_file()
    assert (tmp_path / "claude/skills/keys/SKILL.md").is_file()
    assert (tmp_path / "codex/hooks.json").is_file()
    assert skill(world, "codex").is_file()  # Codex reads personal skills from ~/.agents


def test_paths_with_spaces_and_signs_stay_one_word(world, monkeypatch):
    program = "/opt/My Apps/$HOME/python"
    monkeypatch.setattr(autostart, "program", lambda: [program, "-P", "-m", "quotamesh"])
    line = agents.shell_command("hook", "plan", windows=False)
    assert line == '"/opt/My Apps/\\$HOME/python" -P -m quotamesh hook plan'
    if os.name != "nt":  # a real shell reads the program as one word again
        said = subprocess.run(
            ["sh", "-c", "printf '%s|' " + line], capture_output=True, text=True, check=True
        )
        assert said.stdout.split("|")[0] == program
    world.run("agent", "on", "--claude")
    assert agents.installed("claude")
    world.run("agent", "off")
    assert not agents.installed("claude")


def test_on_windows_the_commands_run_in_git_bash_powershell_and_cmd(world, monkeypatch):
    program = "C:\\Users\\A B\\QuotaMesh\\quotamesh-cli.exe"
    monkeypatch.setattr(autostart, "program", lambda: [program])
    monkeypatch.setattr(agents, "_windows", lambda: True)
    quoted = '"C:/Users/A B/QuotaMesh/quotamesh-cli.exe" hook commit'
    monkeypatch.setattr(agents, "_git_bash", lambda: True)
    assert agents._handler("claude", "commit", 60) == {
        "type": "command",
        "command": quoted,
        "timeout": 60,
    }
    monkeypatch.setattr(agents, "_git_bash", lambda: False)
    handler = agents._handler("claude", "commit", 60)
    assert handler["command"] == "& " + quoted and handler["shell"] == "powershell"
    assert handler["onFailure"] == "continue"
    assert agents._handler("codex", "commit", 60)["commandWindows"] == quoted
    assert agents._ours(handler) and "put `&` before" in agents.skill_text()


def test_the_bash_of_windows_itself_is_not_git_bash(monkeypatch, tmp_path):
    """``System32\\bash.exe`` starts Linux, where a hook would not find this program."""
    for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path / "none"))
    monkeypatch.delenv("CLAUDE_CODE_GIT_BASH_PATH", raising=False)
    wsl = str(write(tmp_path / "Windows/System32/bash.exe", ""))
    found = {"bash": wsl}
    monkeypatch.setattr(agents.shutil, "which", found.get)
    assert not agents._git_bash()
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", str(tmp_path / "gone/bash.exe"))
    assert not agents._git_bash()
    write(tmp_path / "Tools/Git/bin/bash.exe", "")
    for git in ("Tools/Git/cmd/git.exe", "Tools/Git/mingw64/bin/git.exe"):
        found["git"] = str(write(tmp_path / git, ""))
        assert agents._git_bash()


def test_a_hook_that_cannot_run_blocks_nothing(world):
    world.run("agent", "on", "--claude")
    data = json.loads(settings(world, "claude").read_text(encoding="utf-8"))
    groups = [group for event in data["hooks"].values() for group in event]
    # Unset means the call goes ahead. No hook ever asks to block it when it cannot run.
    assert {h.get("onFailure") for group in groups for h in group["hooks"]} == {None}


def test_the_windows_uninstaller_takes_the_hooks_along():
    recipe = (Path(__file__).parents[1] / "packaging/windows/QuotaMesh.iss").read_text("utf-8")
    section = recipe.partition("[UninstallRun]")[2].partition("\n[")[0]
    assert 'Filename: "{app}\\quotamesh-cli.exe"; Parameters: "agent off"' in section


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_empty_settings_behind_a_link_are_not_taken_away(world):
    target = write(world.home / "dotfiles/claude.json", "{}\n")
    link = settings(world, "claude")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    world.run("agent", "on", "--claude")
    world.run("agent", "off")
    assert link.is_symlink() and json.loads(link.read_text(encoding="utf-8")) == {}


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_a_character_that_is_half_a_pair_stays_as_it_was(world, agent):
    write(settings(world, agent), '{"note": "\\ud800", "name": "caf\u00e9"}')
    for action in ("on", "off"):
        assert world.run("agent", action, f"--{agent}").exit_code == 0
        data = json.loads(settings(world, agent).read_text(encoding="utf-8"))
        assert (data["note"], data["name"]) == ("\ud800", "caf\u00e9")
    assert not list(settings(world, agent).parent.glob("*.quotamesh-new"))


def test_a_settings_file_that_cannot_be_replaced_leaves_nothing_behind(world, monkeypatch):
    write(settings(world, "claude"), '{"model": "opus"}')
    replace = os.replace

    def refuse(source, target):
        if str(source).endswith(".quotamesh-new"):
            raise PermissionError("locked")
        replace(source, target)

    monkeypatch.setattr(agents.os, "replace", refuse)
    assert world.run("agent", "on", "--claude").exit_code != 0
    assert settings(world, "claude").read_text() == '{"model": "opus"}'
    assert not list(settings(world, "claude").parent.glob("*.quotamesh-new"))


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_the_mac_app_makes_a_terminal_command_and_replaces_nobodys(world, monkeypatch):
    binary = "/Applications/QuotaMesh.app/Contents/MacOS/QuotaMesh"
    monkeypatch.setattr(autostart, "in_app", lambda: True)
    monkeypatch.setattr(autostart, "program", lambda: [binary])
    monkeypatch.setattr(agents.sys, "platform", "darwin")
    link = world.home / ".local/bin/quotamesh"
    result = world.run("agent", "on", "--claude")
    assert "works in a terminal" in result.output and os.readlink(link) == binary
    assert f'"{binary}" hook commit' in commands(json.loads(settings(world, "claude").read_text()))
    world.run("agent", "off")
    assert not os.path.lexists(link)
    write(link, "somebody's script\n")
    assert "left as it is" in world.run("agent", "on", "--claude").output
    world.run("agent", "off")
    assert link.read_text() == "somebody's script\n"


def test_the_windows_app_makes_a_terminal_command_and_replaces_nobodys(world, monkeypatch):
    program = "C:\\Program Files\\QuotaMesh\\quotamesh-cli.exe"
    monkeypatch.setattr(autostart, "in_app", lambda: True)
    monkeypatch.setattr(autostart, "program", lambda: [program])
    monkeypatch.setattr(agents, "_windows", lambda: True)
    path = agents.terminal_file()
    assert path.name == "quotamesh.cmd" and path.parent.name == "WindowsApps"
    agents.add_terminal_command()
    assert f'"{program}" %*' in path.read_text()
    agents.remove_terminal_command()
    assert not path.exists()
    write(path, "@echo off\nrem mine\n")
    assert "left as it is" in agents.add_terminal_command()
    agents.remove_terminal_command()
    assert path.read_text() == "@echo off\nrem mine\n"


def test_from_source_no_terminal_command_is_made(world):
    assert agents.terminal_file() is None and agents.add_terminal_command() is None


# --- The dashboard's routes -----------------------------------------------------------------


@pytest.fixture
def app(world):
    return create_app(world.data, allow_test_host=True)


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.fixture
async def browser(app):
    async with client_for(app) as client:
        await client.get("/bootstrap", params={"token": app.state.bootstrap_token})
        yield client


async def test_setup_shows_the_agents_and_switches_them(world, app, browser, monkeypatch):
    monkeypatch.setattr(agents.shutil, "which", lambda name, **_: None)
    signals = []
    monkeypatch.setattr(app.state.activity, "changed", lambda: signals.append(True))
    (world.home / ".claude").mkdir()
    shown = (await browser.get("/api/setup")).json()
    assert shown["agents"] == [
        {"id": "claude", "name": "Claude Code", "on": False, "found": True, "type": "/keys"},
        {"id": "codex", "name": "Codex", "on": False, "found": False, "type": "$keys"},
    ]
    assert shown["owner_rules"] == [{"folder": str(world.work), "owner": "Company"}]
    assert shown["terminal"]["on_path"] is False and "-m quotamesh" in shown["terminal"]["command"]
    # The page shows the rule on the home folder apart, as "everything else".
    everything = {"folder": shown["home"], "owner": "Mine"}
    assert shown["home"] == str(world.home.resolve())
    ruled = await browser.post("/api/setup/owner-rules", json=everything)
    assert everything in ruled.json()["owner_rules"]
    await browser.post("/api/setup/owner-rules", json=everything | {"owner": None})
    signals.clear()

    on = await browser.post("/api/setup/agents", json={"agent": "claude", "on": True})
    assert on.status_code == 200 and on.json()["agents"][0]["on"] is True
    assert on.json()["messages"] and skill(world, "claude").is_file()
    off = await browser.post("/api/setup/agents", json={"agent": None, "on": False})
    assert off.json()["agents"][0]["on"] is False and not skill(world, "claude").exists()
    assert len(signals) == 2
    bad = await browser.post("/api/setup/agents", json={"agent": "cursor", "on": True})
    assert bad.status_code == 400

    write(settings(world, "claude"), "{broken")
    refused = await browser.post("/api/setup/agents", json={"agent": "claude", "on": True})
    assert refused.status_code == 400 and "not valid JSON" in refused.json()["error"]["message"]


async def test_only_the_browser_can_change_the_agents(world, app):
    async with client_for(app) as script:
        # The command line's own key where there is one; the printed key is for /v1 there.
        key = getattr(app.state, "cli_key", app.state.local_key)
        script.headers["Authorization"] = "Bearer " + key
        assert (await script.get("/api/setup")).status_code == 200
        refused = await script.post("/api/setup/agents", json={"on": True})
        assert refused.status_code == 401
    assert not settings(world, "claude").exists()


async def test_setup_sets_and_forgets_folder_rules(world, app, browser):
    folder = str(world.shop)
    done = await browser.post("/api/setup/owner-rules", json={"folder": folder, "owner": "Mine"})
    assert done.status_code == 200 and done.json()["changed"] == 0
    assert {"folder": folder, "owner": "Mine"} in done.json()["owner_rules"]
    gone = await browser.post("/api/setup/owner-rules", json={"folder": folder, "owner": None})
    assert [r["owner"] for r in gone.json()["owner_rules"]] == ["Company"]
    missing = {"folder": str(world.work / "nope"), "owner": "Mine"}
    assert (await browser.post("/api/setup/owner-rules", json=missing)).status_code == 400


async def test_the_demo_leaves_your_settings_alone(world, app, browser, tmp_path):
    app.state.demo_folder = tmp_path / "demo"
    (app.state.demo_folder / "shop").mkdir(parents=True)
    (world.home / ".claude").mkdir()
    shown = (await browser.get("/api/setup")).json()
    assert not any(agent["on"] or agent["found"] for agent in shown["agents"])
    assert shown["home"] == str(app.state.demo_folder.resolve())
    refused = await browser.post("/api/setup/agents", json={"on": True})
    assert refused.status_code == 400 and "demo" in refused.json()["error"]["message"]
    outside = {"folder": str(world.work), "owner": "Mine"}
    assert (await browser.post("/api/setup/owner-rules", json=outside)).status_code == 400
    inside = {"folder": str(app.state.demo_folder / "shop"), "owner": "Mine"}
    assert (await browser.post("/api/setup/owner-rules", json=inside)).status_code == 200
    assert not settings(world, "claude").exists()


def test_the_skill_lets_looking_and_filling_run_without_a_question():
    from quotamesh import agents

    head = agents.skill_text().split("---")[1]
    allowed = [line for line in head.splitlines() if line.startswith("  - 'Bash(")]
    assert [line.rsplit(" ", 2)[1] for line in allowed] == ["keys", "why", "status"]
    assert all(line.endswith(" *)'") for line in allowed)
