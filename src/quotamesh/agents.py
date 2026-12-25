"""Teach Claude Code and Codex to use QuotaMesh: a ``keys`` skill and three hooks.

Both are written into the agents' own settings of this user. Only entries that QuotaMesh wrote
are ever changed or removed: a settings file that cannot be read is left as it is, and so is a
``keys`` skill that somebody else wrote.

Formats: https://code.claude.com/docs/en/skills, https://code.claude.com/docs/en/hooks,
https://developers.openai.com/codex/skills and https://developers.openai.com/codex/hooks,
read 2026-12-25.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

from quotamesh import autostart

AGENTS = {"claude": ("Claude Code", "/keys"), "codex": ("Codex", "$keys")}
MARK = "quotamesh:keys-skill"
TERMINAL_MARK = "Written by QuotaMesh"
OURS = re.compile(r"quotamesh.*\bhook[\"']?\s+(?:session-start|plan|commit)\b", re.IGNORECASE)


class Refused(Exception):
    """A file is left as it is. The message says why and is safe to show."""


def _windows() -> bool:
    return os.name == "nt"


# --- How to run this QuotaMesh ---------------------------------------------------------------


def _quoted(text: str, windows: bool) -> str:
    if windows:  # Git Bash and cmd both read this
        return '"' + text.replace("\\", "/") + '"'
    return '"' + re.sub(r'(["\\$`])', r"\\\1", text) + '"'


def shell_command(*arguments: str, windows: bool | None = None) -> str:
    """This QuotaMesh with arguments, as a line for a shell, from any folder."""
    program, *first = autostart.program()
    windows = _windows() if windows is None else windows
    return " ".join([_quoted(program, windows), *first, *arguments])


def _git_bash() -> bool:
    """Whether there is Git for Windows' bash. Another ``bash`` on PATH, such as the one in
    System32, starts Linux, where a hook would not find this program.
    """
    given = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if given and Path(given).is_file():
        return True
    places = [os.environ.get(name) for name in ("ProgramFiles", "ProgramFiles(x86)")]
    places = [Path(place) / "Git" for place in places if place]
    if local := os.environ.get("LOCALAPPDATA"):
        places.append(Path(local) / "Programs" / "Git")
    if git := shutil.which("git"):  # Git\cmd\git.exe or Git\mingw64\bin\git.exe
        places += list(Path(git).parents)[1:3]
    return any((place / "bin" / "bash.exe").is_file() for place in places)


# --- Where each agent keeps things ------------------------------------------------------------


def home_of(agent: str) -> Path:
    variable, folder = {
        "claude": ("CLAUDE_CONFIG_DIR", ".claude"),
        "codex": ("CODEX_HOME", ".codex"),
    }[agent]
    given = os.environ.get(variable)
    return Path(given).expanduser() if given else Path.home() / folder


def skill_file(agent: str) -> Path:
    # Codex reads personal skills from ~/.agents, whatever CODEX_HOME says.
    base = home_of("claude") if agent == "claude" else Path.home() / ".agents"
    return base / "skills" / "keys" / "SKILL.md"


def hooks_file(agent: str) -> Path:
    return home_of(agent) / ("settings.json" if agent == "claude" else "hooks.json")


def found(agent: str) -> bool:
    return home_of(agent).is_dir() or shutil.which(agent) is not None


def installed(agent: str) -> bool:
    try:
        hooks = _load(hooks_file(agent)).get("hooks")
    except Refused:
        return False
    if not isinstance(hooks, dict):
        return False
    return any(
        _ours(handler)
        for groups in hooks.values()
        if isinstance(groups, list)
        for group in groups
        if isinstance(group, dict) and isinstance(group.get("hooks"), list)
        for handler in group["hooks"]
    )


def default_agents(on: bool) -> list[str]:
    """Without a choice: those on this computer, or both when neither is found."""
    if on:
        return [agent for agent in AGENTS if found(agent)] or list(AGENTS)
    return [agent for agent in AGENTS if installed(agent) or _skill_is_ours(agent)]


# --- The settings files -----------------------------------------------------------------------


def _load(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        raise Refused(f"{path} cannot be read, so it was left as it is.") from None
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise Refused(f"{path} is not valid JSON, so it was left as it is. Fix it first.") from None
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        raise Refused(f"{path} has a shape QuotaMesh does not know, so it was left as it is.")
    return data


def _save(path: Path, data: dict) -> None:
    linked = path.is_symlink()  # settings kept with other dotfiles
    path = path.resolve() if linked else path
    if not data and not linked:  # behind a link it stays, so the link leads somewhere
        path.unlink(missing_ok=True)
        return
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # half of a pair of characters, which only an escape can hold
        text = json.dumps(data, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    temporary = path.with_name(path.name + ".quotamesh-new")
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _ours(handler) -> bool:
    if not isinstance(handler, dict):
        return False
    words = [handler.get("command"), *(handler.get("args") or [])]
    return bool(OURS.search(" ".join(str(word) for word in words if word)))


def _without_ours(data: dict) -> dict:
    """A copy without the entries of QuotaMesh, and without what only held those."""
    hooks, result = data.get("hooks"), dict(data)
    if hooks is None:
        return result
    kept, removed = {}, False
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            kept[event] = groups
            continue
        rest, changed = [], False
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if isinstance(handlers, list) and any(map(_ours, handlers)):
                changed = removed = True
                others = [handler for handler in handlers if not _ours(handler)]
                if not others:
                    continue
                group = group | {"hooks": others}
            rest.append(group)
        if rest or not changed:
            kept[event] = rest
    if kept or not removed:
        result["hooks"] = kept
    else:
        del result["hooks"]
    return result


def _handler(agent: str, event: str, seconds: int, **extra) -> dict:
    handler = {"type": "command", "command": shell_command("hook", event), "timeout": seconds}
    windows = _windows()
    if agent == "codex":
        handler["statusMessage"] = "QuotaMesh"
        if windows:
            handler["commandWindows"] = handler["command"]
        return handler
    if windows and not _git_bash():  # Claude Code then runs hooks with PowerShell
        # There a failing hook would block the call, unless told otherwise (Claude Code 2.1.295).
        powershell = {"command": "& " + handler["command"], "shell": "powershell"}
        handler |= powershell | {"onFailure": "continue"}
    return handler | extra


def _entries(agent: str) -> dict[str, list[dict]]:
    def group(event: str, seconds: int, matcher: str | None = None, **extra) -> dict:
        result = {"matcher": matcher} if matcher else {}
        return result | {"hooks": [_handler(agent, event, seconds, **extra)]}

    if agent == "codex":
        return {
            "SessionStart": [group("session-start", 30)],
            "PreToolUse": [group("plan", 20, "^update_plan$"), group("commit", 60, "^Bash$")],
        }
    return {
        "SessionStart": [group("session-start", 30)],
        "PreToolUse": [
            group("plan", 20, "ExitPlanMode"),
            # "if" keeps Python from starting for commands that are not Git.
            group("commit", 60, "Bash", **{"if": "Bash(git *)"}),
            group("commit", 60, "PowerShell", **{"if": "PowerShell(git *)"}),
        ],
    }


def _with_ours(agent: str, data: dict) -> dict:
    result = _without_ours(data)
    hooks = dict(result.get("hooks") or {})
    for event, groups in _entries(agent).items():
        there = hooks.get(event, [])
        if not isinstance(there, list):
            raise Refused(f"{hooks_file(agent)} has an unknown shape, so it was left as it is.")
        hooks[event] = [*there, *groups]
    result["hooks"] = hooks
    return result


# --- The skill ----------------------------------------------------------------------------------


def skill_text() -> str:
    run = shell_command()
    powershell = "\nIn PowerShell, put `&` before the command.\n" if _windows() else ""
    # Looking, adding lines and filling empty ones need no question. Changing a value or typing a
    # key does.
    allowed = "\n".join(
        "  - 'Bash(" + f"{run} {command}".replace("'", "''") + " *)'"
        for command in ("keys", "why", "status")
    )
    return f"""---
name: keys
description: Give this project its API keys and secrets with QuotaMesh. Use when a project needs \
a key, secret or environment variable, when a fresh clone or worktree has to run, or when an AI \
or API call fails with 401, 402 or 429.
allowed-tools:
{allowed}
---

# Keys for this project

QuotaMesh keeps the API keys of this computer. Run these commands in the project's folder.
Where its output says `quotamesh`, use `{run}`.
{powershell}
Rules:

- Never ask the user to paste a key into the chat.
- Never print values from `.env` files, and do not open those files to read keys.

Steps:

1. See what the project needs: `{run} keys --check --json`
   If `next` says to say who pays, ask the user that one question, then run the `owner` command
   it names with their answer. `~` there means every project on this computer.
2. Fill what can be filled: `{run} keys --yes --json`
   For OpenAI, Claude and Gemini keys you may offer `{run} connect --yes`: the project then holds
   a stand-in instead of the real key and moves to another key by itself. It needs QuotaMesh
   running, and `{run} undo` puts the line back.
   The project needs a key that no file lists yet: add a line `NAME=` (for example
   `OPENAI_API_KEY=`) to `.env.example`, then run step 2 again.
3. A call fails with 401, 402 or 429: `{run} why --json`, then do what `next` says.
4. A value is still missing: ask the user to run this in their own terminal, in this folder, and
   to paste the value there: `{run} add NAME`
   Each variable in the JSON has `get_url`, the page where the value comes from.

Before a commit, QuotaMesh checks that no key goes into Git.

<!-- {MARK}: `{run} agent off` removes this file. -->
"""


def _skill_is_ours(agent: str) -> bool:
    try:
        return MARK in skill_file(agent).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _write_skill(agent: str) -> str | None:
    path = skill_file(agent)
    if os.path.lexists(path) and not _skill_is_ours(agent):
        return f"You already have a keys skill of your own, so it was left as it is: {path}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(skill_text(), encoding="utf-8")
    return None


def _remove_skill(agent: str) -> None:
    if _skill_is_ours(agent):
        path = skill_file(agent)
        path.unlink()
        with contextlib.suppress(OSError):
            path.parent.rmdir()  # only when nothing else is in it


# --- On and off -----------------------------------------------------------------------------------


def switch(agent: str, on: bool) -> list[str]:
    """Add or remove the skill and the hooks of one agent. Returns what to tell the person."""
    name, typed = AGENTS[agent]
    path = hooks_file(agent)
    before = _load(path)  # first, so nothing is written when this file cannot be kept
    after = _with_ours(agent, before) if on else _without_ours(before)
    if after != before:
        _save(path, after)
    if not on:
        _remove_skill(agent)
        messages = [f"{name}: removed."]
        if not any(map(installed, AGENTS)):
            remove_terminal_command()
        return messages
    own = _write_skill(agent)
    messages = [f"{name}: on. Type {typed} in a project. A new session loads the hooks."]
    if own:
        messages.append(own)
    if agent == "codex":
        messages.append("Codex asks you to trust new hooks: open /hooks in Codex once.")
        with contextlib.suppress(OSError, UnicodeDecodeError):
            config = (home_of("codex") / "config.toml").read_text(encoding="utf-8")
            if re.search(r"(?m)^\s*\[\[?hooks[.\]]", config):
                messages.append("Codex may warn that hooks are in two places. That is fine.")
    if message := add_terminal_command():
        messages.append(message)
    return messages


# --- A command for the terminal, for the desktop apps ---------------------------------------------


def terminal_file() -> Path | None:
    if not autostart.in_app():
        return None
    if _windows():
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local) / "Microsoft" / "WindowsApps" / "quotamesh.cmd"
    if sys.platform == "darwin":
        return Path.home() / ".local" / "bin" / "quotamesh"
    return None


def _terminal_is_ours(path: Path) -> bool:
    if _windows():
        try:
            return TERMINAL_MARK in path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
    return path.is_symlink() and os.readlink(path).endswith("/Contents/MacOS/QuotaMesh")


def add_terminal_command() -> str | None:
    """Make ``quotamesh`` work in a terminal. Someone else's file with that name stays."""
    path = terminal_file()
    if path is None:
        return None
    if os.path.lexists(path) and not _terminal_is_ours(path):
        return f"{path} exists already, so it was left as it is."
    program = autostart.program()[0]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if _windows():
            target = program.replace("%", "%%")
            text = f'@echo off\r\nrem {TERMINAL_MARK}\r\n"{target}" %*\r\n'
            path.write_bytes(text.encode("utf-8"))
        else:
            path.unlink(missing_ok=True)
            path.symlink_to(program)
    except OSError:
        return "The quotamesh terminal command could not be created."
    where = "" if shutil.which("quotamesh") else f" (add {path.parent} to your PATH)"
    return f"The quotamesh command now works in a terminal{where}."


def remove_terminal_command() -> None:
    path = terminal_file()
    if path and _terminal_is_ours(path):
        with contextlib.suppress(OSError):
            path.unlink()


def terminal() -> dict:
    """How to call this QuotaMesh in a terminal."""
    if shutil.which("quotamesh"):
        return {"command": "quotamesh", "on_path": True}
    return {"command": shell_command(), "on_path": False}
