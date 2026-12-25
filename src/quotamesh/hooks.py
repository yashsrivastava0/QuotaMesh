"""What Claude Code and Codex are told, and what is stopped, at three moments.

``quotamesh hook session-start|plan|commit`` reads the hook's JSON on stdin, in the format that
both agents use. A hook must never be in the way: it needs no server, does nothing before there
is anything saved, prints nothing on any error and always ends well. Only light modules are loaded
here, so that a shell command without a commit costs little.

Formats: https://code.claude.com/docs/en/hooks and https://developers.openai.com/codex/hooks,
read 2026-12-25.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

from quotamesh.config import data_directory

MAX_INPUT = 4 * 1024 * 1024
MAX_NOTE = 600  # characters, at the start of a session
MAX_FILES = 3000  # that one ``git add`` is looked at for
ADDED = (
    "This command would put this file into Git. Add it to .gitignore, "
    "and run `git rm --cached` on it if Git has it already."
)


def run(event: str) -> None:
    try:
        handler = HANDLERS.get(event)
        if handler is None:
            return
        data = json.loads(sys.stdin.buffer.read(MAX_INPUT).decode("utf-8-sig", "replace"))
        if isinstance(data, dict) and (text := handler(data)):
            sys.stdout.flush()
            sys.stdout.buffer.write(text.encode("utf-8", "replace"))
            sys.stdout.buffer.flush()
    except BaseException:  # noqa: BLE001, S110 - a hook never gets in the way
        pass


def _has_data() -> bool:
    return (data_directory() / "quotamesh.db").is_file()


def _folder(data: dict) -> Path:
    return Path(data.get("cwd") or os.getcwd()).resolve()


def _before_tool(**fields: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **fields}})


def _command() -> str:
    from quotamesh.agents import shell_command

    return shell_command()


# --- At the start of a session -------------------------------------------------------------


def _names(names: list[str], limit: int) -> str:
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def session_start(data: dict) -> str | None:
    if not _has_data():
        return None
    from quotamesh import assist
    from quotamesh.library import STATES, Library
    from quotamesh.store import Store

    library = Library(Store(data_directory()))
    try:
        folder = _folder(data)
        root, project = assist.locate(library, folder)
        if assist.too_wide(root):
            return None
        # A plain folder that only holds other folders is no project.
        if not project and not assist.git_root(folder) and not assist.asks_here(root):
            return None
        report = assist.inspect(library, root, project)
    finally:
        library.store.close()
    broken = [
        f"{row.name} ({STATES.get(row.state, 'not working').lower()})"
        for row in report.of("broken")
    ]
    parts = (
        ("Can be filled now", [row.name for row in report.of("fill")]),
        ("Missing", [row.name for row in report.of("missing")]),
        ("Broken", broken),
    )
    if not any(names for _, names in parts):
        return None
    command = _command()
    for limit in (8, 4, 2, 1):
        said = " ".join(f"{title}: {_names(names, limit)}." for title, names in parts if names)
        text = (
            f"QuotaMesh: this project is not ready to run. {said} "
            f"Use the keys skill (/keys or $keys), or run: {command} keys --check --json"
        )
        if len(text) < MAX_NOTE:
            return text
    return text[: MAX_NOTE - 1]


# --- When a plan is made -------------------------------------------------------------------

# Too common as words to say anything.
NEVER = frozenset(["make", "line", "stream", "teams", "modal", "cursor", "npm", "meta", "x"])
NEVER |= {"kit", "bird", "email server"}
# Ordinary words as well, so they count only when written like the service writes itself.
ORDINARY = frozenset(
    [
        "alchemy", "amplitude", "apollo", "axiom", "bland", "braintrust", "chroma", "clerk",
        "cohere", "comet", "convex", "crisp", "discord", "elastic", "exa", "expo", "fal", "ghost",
        "honeycomb", "hunter", "linear", "linkup", "loops", "mandrill", "mistral", "moonshot",
        "mux", "neon", "notion", "paddle", "pinecone", "plaid", "polar", "postman", "pusher",
        "railway", "render", "replicate", "resend", "runway", "sanity", "segment", "sentry",
        "slack", "square", "wasabi", "wise", "zoom",
    ]
)  # fmt: skip
# Places that code is often only sent to. They count when a key or an API is mentioned with them.
NEEDS_WORD = frozenset(
    ["github", "gitlab", "docker hub", "vercel", "netlify", "cloudflare", "render", "heroku"]
    + ["railway", "fly.io"]
)
ALSO = {
    "anthropic": ("Anthropic",),
    "huggingface": ("HuggingFace",),
    "xai": ("Grok",),
    "moonshot": ("Kimi",),
    "twitter": ("Twitter",),
    "meta": ("WhatsApp",),
    "convertkit": ("ConvertKit",),
    "messagebird": ("MessageBird",),
    "atlassian": ("Jira",),
    "smtp": ("SMTP",),
}
NOT_SERVICES = frozenset(["google_api", "database", "discord_webhook"])
USUAL = {
    "stripe": "STRIPE_SECRET_KEY",
    "github": "GITHUB_TOKEN",
    "gitlab": "GITLAB_TOKEN",
    "huggingface": "HF_TOKEN",
    "replicate": "REPLICATE_API_TOKEN",
    "supabase": "SUPABASE_SERVICE_ROLE_KEY",
    "slack": "SLACK_BOT_TOKEN",
    "discord": "DISCORD_TOKEN",
    "telegram": "TELEGRAM_BOT_TOKEN",
    "twilio": "TWILIO_AUTH_TOKEN",
    "aws": "AWS_SECRET_ACCESS_KEY",
    "notion": "NOTION_TOKEN",
    "vercel": "VERCEL_TOKEN",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
    "redis": "REDIS_URL",
    "neon": "DATABASE_URL",
    "sentry": "SENTRY_DSN",
}


def mentioned(text: str) -> list:
    """Services that a text names as whole words, in the order it names them."""
    from quotamesh.services import services

    found = []
    for known in services().values():
        if known.id in NOT_SERVICES or known.category in {"password", "app", "id", "other"}:
            continue
        places = []
        for name in (re.sub(r"\s*\(.*?\)", "", known.name), *ALSO.get(known.id, ())):
            lower = name.lower()
            if lower in NEVER:
                continue
            # Not a part of a file or package name, and not "Claude Code" or "GitHub Actions".
            pattern = rf"(?<![\w./@-]){re.escape(name)}(?![\w-]|\.\w|\s+(?:Code|Actions)\b)"
            flags = re.IGNORECASE
            if lower in ORDINARY:
                pattern += r"(?!\s+(?:the|a|an|this|that|all|each|every|it|them|our|your)\b)"
                flags = 0
            if lower in NEEDS_WORD:
                pattern += r"(?=[^.\n]{0,30}\b(?:API|api|[Tt]oken|[Kk]ey|SDK)\b)"
            if match := re.search(pattern, text, flags):
                places.append(match.start())
        if places:
            found.append((min(places), known))
    return [known for _, known in sorted(found, key=lambda item: item[0])]


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def plan(data: dict) -> str | None:
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict) or not _has_data():
        return None
    steps = tool_input.get("plan")
    if isinstance(steps, str):  # Claude Code: the plan as Markdown
        text = steps
    else:  # Codex calls its plan tool again after each step; the first time is enough
        if isinstance(steps, list) and any(
            isinstance(step, dict) and step.get("status") == "completed" for step in steps
        ):
            return None
        text = "\n".join(_strings(tool_input))
    named = mentioned(text)[:8]
    if not named:
        return None
    from quotamesh import assist
    from quotamesh.library import Library
    from quotamesh.store import Store

    library = Library(Store(data_directory()))
    try:
        root, project = assist.locate(library, _folder(data))
        owner = project["owner"] if project else library.owner_for(root)
        keys = library.all_keys()
    finally:
        library.store.close()
    command, lines = _command(), []
    for known in named:
        mine = [
            key
            for key in keys
            if key["service"] == known.id
            and key["kind"] not in {"id", "password"}
            and not key["replaced_at"]
        ]
        allowed = [key for key in mine if key["owner"] == owner] if owner else mine
        working = [key for key in allowed if key["state"] not in assist.BROKEN]
        if working and owner:
            said = f'a working key is saved ("{working[0]["label"]}").'
        elif working:
            said = "a key is saved, but nobody is set as paying for this project yet."
        elif allowed:
            said = f"the saved key does not work ({allowed[0]['state_name'].lower()})."
        elif mine:
            said = "saved keys belong to another owner, so none is used here."
        else:
            words = known.names[0] if known.names else (known.id.upper(),)
            variable = USUAL.get(known.id) or f"{'_'.join(words)}_API_KEY"
            page = f" (get one at {known.manage_url})" if known.manage_url else ""
            said = f"no saved key. The user can run `{command} add {variable}`{page}."
        lines.append(f"- {known.name}: {said}")
    return _before_tool(
        additionalContext=(
            "QuotaMesh, about the keys for this plan:\n"
            + "\n".join(lines)
            + f"\nTo put saved keys into this project: `{command} keys --yes`. "
            "Never ask the user to paste a key into the chat."
        )
    )


# --- Before a commit -----------------------------------------------------------------------


@dataclass(frozen=True)
class Look:
    """What to check: the staged files, or the files that ``flags`` and ``paths`` name."""

    folder: Path
    flags: tuple[str, ...] | None = None
    paths: tuple[str, ...] = ()


HEREDOC = re.compile(
    r"<<-?[ \t]*([\"']?)([A-Za-z_]\w*)\1(?P<rest>[^\n]*)\n.*?^[ \t]*\2[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
BEFORE = frozenset(["env", "command", "builtin", "exec", "time", "nohup", "nice", "sudo"])
BEFORE |= {"stdbuf", "then", "do", "else", "if", "while", "{", "!"}
# Programs that run the command after them, and their options whose value is a word of its own.
RUNNERS = {
    "nice": {"-n", "--adjustment"},
    "sudo": {"-u", "-g", "--user", "--group"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "xargs": {"-n", "-I", "-d", "-P", "-L", "-a", "-E", "-s"}
    | {"--max-args", "--max-procs", "--delimiter", "--arg-file", "--max-chars"},
}
RUNNERS["gtimeout"] = RUNNERS["timeout"]
SHELLS = frozenset(["bash", "sh", "zsh", "dash", "ash"])
GIT_VALUE = frozenset(["-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"])
COMMIT_VALUE = frozenset(
    ["--message", "--file", "--author", "--date", "--reuse-message", "--reedit-message"]
    + ["--template", "--cleanup", "--trailer", "--fixup", "--squash"]
)


def _split(command: str) -> list[list[str]]:
    """The simple commands of a shell line, each as its words."""
    command = HEREDOC.sub(lambda found: found["rest"] + "\n", command).replace("\\\n", " ")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>\n")
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
        words = list(lexer)
    except ValueError:  # quotes that do not pair up
        return [part.split() for part in re.split(r"&&|\|\||[;|\n]", command)]
    result, current, redirect = [], [], False
    for word in words:
        if word and not word.strip(";&|()<>\n"):
            if "<" in word or ">" in word:
                redirect = True
            else:
                result.append(current)
                current = []
        elif redirect:
            redirect = False  # the file of a redirection is no argument
        else:
            current.append(word)
    return [*result, current]


def _to(folder: Path, text: str) -> Path:
    if "$" in text or "`" in text or text == "-":
        return folder  # not known before the command runs
    return folder / os.path.expanduser(text)


def _add(folder: Path, arguments: list[str]) -> Look | None:
    """What ``git add`` with these arguments would stage."""
    paths, letters, words, rest = [], "", set(), False
    for argument in arguments:
        if rest or not argument.startswith("-"):
            paths.append(argument)
        elif argument == "--":
            rest = True
        elif argument.startswith("--"):
            words.add(argument)
        else:
            letters += argument[1:]
    if "n" in letters or "--dry-run" in words:
        return None
    force = "f" in letters or "--force" in words
    update = "u" in letters or "--update" in words
    partial = bool(set("pie") & set(letters) or {"--patch", "--interactive", "--edit"} & words)
    everything = "A" in letters or bool({"--all", "--no-ignore-removal"} & words)
    if any("$" in path or "`" in path for path in paths):
        paths = [":/"]
    if not paths:
        if not (update or everything or partial):
            return None
        paths = [":/"]
    flags = ["--modified"]
    if not (update or partial):
        flags += ["--others"] if force else ["--others", "--exclude-standard"]
    return Look(folder, tuple(flags), tuple(paths))


def _commit(folder: Path, arguments: list[str]) -> list[Look]:
    """What ``git commit`` takes along beside what is staged: ``-a`` and named files."""
    everything, paths, skip, rest = False, [], False, False
    for argument in arguments:
        if skip:
            skip = False
        elif rest or not argument.startswith("-"):
            paths.append(argument)
        elif argument == "--":
            rest = True
        elif argument == "--all":
            everything = True
        elif argument in COMMIT_VALUE:
            skip = True
        elif not argument.startswith("--"):
            for position, letter in enumerate(argument[1:], start=1):
                if letter == "a":
                    everything = True
                elif letter in "mFCctSu":  # the rest of this word belongs to the letter
                    skip = letter not in "Su" and position == len(argument) - 1
                    break
    looks = [Look(folder, ("--modified",), (":/",))] if everything else []
    if paths:
        looks.append(Look(folder, ("--modified",), tuple(paths)))
    return looks


def _program(word: str) -> str:
    return word.replace("\\", "/").rpartition("/")[2].lower().removesuffix(".exe")


def _unwrapped(words: list[str]) -> tuple[list[str], bool]:
    """The command without what runs it, and whether ``xargs`` gives it more words."""
    fed = False
    while words:
        runner = _program(words[0])
        if not (words[0] in BEFORE or runner in RUNNERS or re.match(r"[A-Za-z_]\w*=", words[0])):
            break
        words = words[1:]
        while words and words[0].startswith("-"):
            words = words[2 if words[0] in RUNNERS.get(runner, ()) else 1 :]
        if runner.endswith("timeout"):
            words = words[1:]  # how long to wait
        fed |= runner == "xargs"
    return words, fed


def checks(command: str, folder: Path, depth: int = 0) -> list[Look]:
    """What to look at before a shell command runs. Empty unless it makes a Git commit."""
    added: list[Look] = []
    result: list[Look] = []
    for words in _split(command):
        words, fed = _unwrapped(words)
        if not words:
            continue
        program = _program(words[0])
        if program in {"cd", "pushd"} and len(words) > 1:
            folder = _to(folder, words[-1])
        elif program in SHELLS and depth < 2:
            for position, word in enumerate(words[1:-1], start=1):
                if word.startswith("-") and "c" in word:
                    result += checks(words[position + 1], folder, depth + 1)
                    break
        elif program == "git":
            place, arguments = folder, words[1:]
            while arguments and arguments[0].startswith("-"):
                if arguments[0] == "-C" and len(arguments) > 1:
                    place = _to(place, arguments[1])
                arguments = arguments[2 if arguments[0] in GIT_VALUE else 1 :]
            if arguments[:1] in (["add"], ["stage"]):
                named = arguments[1:]
                if fed:  # which files is not known before it runs: look at all that changed
                    kept = {"-u", "--update", "-n", "--dry-run"}
                    named = [*(word for word in named if word in kept), ":/"]
                if look := _add(place, named):
                    added.append(look)
            elif arguments[:1] == ["commit"]:
                result += [Look(place), *added, *_commit(place, arguments[1:])]
    return list(dict.fromkeys(result))


def _working(review, look: Look) -> list:
    """Notes on files that are not staged yet but would be."""
    from quotamesh.scan import MAX_CODE

    code, top = review._git(look.folder, "rev-parse", "--show-toplevel")
    if code:
        return []
    root = Path(top.decode("utf-8", "surrogateescape").rstrip("\r\n"))
    listing = ("ls-files", "-z", "--full-name", *look.flags, "--", *look.paths)
    code, listed = review._git(look.folder, *listing)
    if code:
        return []
    notes = []
    for name in list(dict.fromkeys(filter(None, listed.split(b"\0"))))[:MAX_FILES]:
        relative = name.decode("utf-8", "surrogateescape")
        file = root / relative
        if file.is_symlink() or not file.is_file():
            continue
        content = file.read_bytes() if file.stat().st_size <= MAX_CODE else b""
        notes += review.leaking(look.folder, relative, content, ADDED, new_only=True)
    return notes


def commit(data: dict) -> str | None:
    tool_input, tool = data.get("tool_input"), data.get("tool_name")
    if not isinstance(tool_input, dict) or tool in {"apply_patch", "Edit", "Write"}:
        return None
    command = tool_input.get("command")
    if isinstance(command, list):
        command = shlex.join(map(str, command))
    if not isinstance(command, str) or "commit" not in command or not _has_data():
        return None
    if tool == "PowerShell" or os.name == "nt" and re.search(r"\w:\\", command):
        command = command.replace("\\", "/")
    looks = checks(command, _folder(data))
    if not looks:
        return None
    from quotamesh import review

    found: dict[str, None] = {}  # in order, without repeats
    for look in looks:
        try:
            if look.flags is None:
                notes = review.staged(look.folder, new_only=True)
            else:
                notes = _working(review, look)
        except (review.ReviewError, OSError):
            continue
        for note in notes:
            place = f"{note.file}:{note.line}" if note.line else note.file
            line = f"- {place}: {note.text}"
            found["".join(char if char.isprintable() else "?" for char in line)] = None
    if not found:
        return None
    lines = list(found)
    more = [f"- and {len(lines) - 10} more"] if len(lines) > 10 else []
    reason = (
        "QuotaMesh stopped this commit, because it would put keys into Git:\n"
        + "\n".join(lines[:10] + more)
        + "\nKeys belong in .env files that .gitignore lists. Fix this, then commit again. "
        "Do not print the values."
    )
    return _before_tool(permissionDecision="deny", permissionDecisionReason=reason)


HANDLERS = {"session-start": session_start, "plan": plan, "commit": commit}
