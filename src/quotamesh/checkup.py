"""What is missing or odd in a project's ``.env`` files.

Everything here works on names and on the shape of values. A result never holds a value, so it can
be shown, logged and printed.
"""

from __future__ import annotations

import os
import re
import time
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from quotamesh import gitinfo
from quotamesh.envfile import (
    Assignment,
    EnvFileError,
    assignments,
    contents,
    is_placeholder,
    text_of,
)
from quotamesh.recognize import FAKE, PASSWORD_WORDS, SECRET_WORDS, service_for_name, words
from quotamesh.scan import MAX_CODE, SKIPPED, TEMPLATE_WORDS, file_kind, is_code

# --- Files -------------------------------------------------------------------------------------

MODES = {
    "production": {"production", "prod", "live"},
    "staging": {"staging", "stage", "preview"},
    "test": {"test", "testing", "ci", "e2e"},
}


def mode(name: str) -> str:
    """When a file is used: ``local`` while developing, or ``production``, ``staging``, ``test``."""
    pieces = set(re.split(r"[._-]", Path(name).name.lower()))
    return next((mode for mode, names in MODES.items() if pieces & names), "local")


def is_template(name: str) -> bool:
    """``.env.example`` and its many other names: the list of variables a project needs."""
    lower = name.lower()
    pieces = [piece for piece in re.split(r"[._-]", lower) if piece]
    return ("env" in pieces or lower.startswith(".dev.vars")) and bool(
        set(pieces) & TEMPLATE_WORDS and not is_code(lower)
    )


def parse(text: str) -> list[Assignment]:
    try:
        return list(assignments(text))
    except EnvFileError:
        return []


def values(text: str) -> dict[str, str]:
    """Every variable that is set, with the value that counts."""
    return {
        item.name: item.value.reveal()
        for item in parse(text)
        if item.value is not None and not item.commented
    }


def right_sides(text: str) -> dict[str, str]:
    """What stands after ``=`` for each variable that counts, when that is on one line."""
    lines, result = text.lstrip("\ufeff").splitlines(), {}
    for item in parse(text):
        if item.value is None or item.commented:
            continue
        if item.end_line == item.line:
            result[item.name] = lines[item.line - 1].partition("=")[2].strip()
        else:
            result.pop(item.name, None)
    return result


def is_secret_name(name: str) -> bool:
    return bool(set(words(name)) & (SECRET_WORDS | PASSWORD_WORDS))


def _unset(value: str) -> bool:
    """Still what an example says, such as ``sk_test_xxx``."""
    return is_placeholder(value) or bool(FAKE.search(value) or re.search(r"(?i)[_-]x{3,}$", value))


# --- Values that will not work --------------------------------------------------------------------

CURLY = "“”„‘’‚«»"
PROBLEMS = {
    "quote": "The quote is not closed, so programs read this line differently or not at all",
    "line": "There is no = sign, so this line is ignored",
    "example": "Still the text of the example",
    "space": "The value starts or ends with a space",
    "invisible": "There is an invisible character in the value",
    "curly": "Curly quotes became part of the value",
    "name": "The name of the variable is in its value again",
    "hash": "Some programs cut the value at the # sign. Quotes prevent that",
    "twice": "Set twice with different values. The later line counts",
}
FIXABLE = {"space", "invisible", "curly", "name", "hash"}


@dataclass(frozen=True)
class Odd:
    """One line that probably does not do what its author wanted."""

    line: int
    name: str
    kind: str

    @property
    def text(self) -> str:
        return PROBLEMS[self.kind]


def _invisible(value: str) -> bool:
    return any(
        char not in " \t\n" and unicodedata.category(char) in {"Cf", "Zs", "Zl", "Zp"}
        for char in value
    )


def odd_values(text: str) -> list[Odd]:
    lines, items = text.lstrip("\ufeff").splitlines(), parse(text)
    result, seen = [], {}
    for item in items:
        if item.commented:
            continue
        if item.problem:
            kind = "line" if item.problem.startswith("Expected") else None
            kind = "quote" if "quote" in item.problem else kind
            if kind:
                result.append(Odd(item.line, item.name, kind))
            continue
        value = item.value.reveal()
        raw = lines[item.line - 1].partition("=")[2].strip()
        if item.name in seen and seen[item.name] != value:
            result.append(Odd(item.line, item.name, "twice"))
        seen[item.name] = value
        secret = is_secret_name(item.name)
        if not value:
            continue
        if is_placeholder(value) or secret and _unset(value):
            if secret and value.lower() not in {"none", "null"}:
                result.append(Odd(item.line, item.name, "example"))
        elif _invisible(value) and (secret or value.strip() != value.strip("\u00a0\u200b\ufeff")):
            result.append(Odd(item.line, item.name, "invisible"))
        elif value[0] in CURLY or value[-1] in CURLY:
            result.append(Odd(item.line, item.name, "curly"))
        elif value.startswith(item.name + "="):
            result.append(Odd(item.line, item.name, "name"))
        elif secret and value != value.strip():
            result.append(Odd(item.line, item.name, "space"))
        elif secret and "#" in value and raw[:1] not in {'"', "'"}:
            result.append(Odd(item.line, item.name, "hash"))
    return result


def mended(name: str, value: str) -> str:
    """The value without what crept in."""
    value = "".join(c for c in value if unicodedata.category(c) != "Cf")
    value = "".join(" " if unicodedata.category(c) in {"Zs", "Zl", "Zp"} else c for c in value)
    return value.strip().strip(CURLY).strip().removeprefix(name + "=").strip().strip("\"'")


def quoted(value: str, shell: bool = False) -> str:
    """How a value is written into a ``.env`` file so that every program reads it alike.

    ``shell`` is for lines with ``export``, where ``&`` and the like would end the value.
    """
    plain = r"[\w./:@%+,=^-]+" if shell else r"[\w./:@%+,=~^!?&;|()\[\]{}<>*-]+"
    if value and re.fullmatch(plain, value):
        return value
    if value.startswith("-----BEGIN") and "\\n" in value and '"' not in value:
        return f'"{value}"'  # only there do programs make line breaks of the written ones
    if "'" not in value and "\n" not in value:
        return f"'{value}'" if re.search(r'[$"\\`]', value) else f'"{value}"'
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


# --- What the example file asks for ---------------------------------------------------------------


@dataclass(frozen=True)
class Missing:
    """Variables of one example file that no file beside or above it sets."""

    template: str
    target: str  # the file they belong in
    exists: bool  # whether that file is there already
    needed: tuple[str, ...]
    preset: tuple[str, ...]  # the example has a value for these, so the app may do without


def missing(root: Path, files: dict[str, str], templates: Iterable[Path]) -> list[Missing]:
    """Compare every example file with the files used while developing.

    ``files`` are the project's ``.env`` files, path to text, with ``/`` and relative to ``root``.
    """
    result = []
    for template in sorted(templates):
        try:
            wanted = values(text_of(template))
        except (OSError, ValueError):
            continue
        folder = os.path.relpath(template.parent, root).replace("\\", "/")
        above = {""} | {
            "/".join(folder.split("/")[: n + 1]) for n in range(len(folder.split("/")))
        } - {"."}
        here = "" if folder == "." else folder
        near = {
            name: text
            for name, text in files.items()
            if os.path.dirname(name) in above and mode(name) == mode(template.name)
        }
        known = {name for text in near.values() for name in values(text)}
        beside = [name for name in near if os.path.dirname(name) == here]
        plain = template_target(template.name)
        target = next((n for n in beside if os.path.basename(n) == plain), None)
        target = target or next(iter(sorted(beside)), None) or f"{here}/{plain}".lstrip("/")
        gaps = [name for name in wanted if name not in known]
        # An example's own value for a known service is never one to use.
        needed = tuple(
            n for n in gaps if _unset(wanted[n]) or is_secret_name(n) and service_for_name(n)
        )
        preset = tuple(n for n in gaps if n not in needed)
        if gaps:
            result.append(
                Missing(
                    template.relative_to(root).as_posix(), target, target in files, needed, preset
                )
            )
    return result


def template_target(name: str) -> str:
    """``.env.local.example`` belongs to ``.env.local``, ``example.env`` to ``.env``."""
    pieces = [piece for piece in re.split(r"[._-]", name.lower()) if piece]
    rest = [piece for piece in pieces if piece not in TEMPLATE_WORDS]
    if rest[:2] == ["dev", "vars"]:
        return ".dev.vars"
    rest = [piece for piece in rest if piece != "env"]
    return ".".join([".env", *rest])


# --- Lines that were there before -----------------------------------------------------------------


def lost(now: str, earlier: str, elsewhere: Iterable[str] = ()) -> list[str]:
    """Variables with a value in the earlier text that neither the file nor its siblings have."""
    present = values(now)
    others = {name for text in elsewhere for name in values(text)}
    kept = {value for text in (now, *elsewhere) for value in values(text).values()}
    return [
        name
        for name, value in values(earlier).items()
        if value
        and value not in kept  # it only has another name now
        and not is_placeholder(value)
        and name not in others
        and (not present.get(name) or is_placeholder(present[name]))
    ]


def is_accident(names: list[str], earlier: str) -> bool:
    """Somebody deletes a line on purpose; most of a file at once is more likely an accident."""
    return len(names) >= 2 and len(names) * 2 >= len(values(earlier))


# --- Files side by side ---------------------------------------------------------------------------


def compare(files: dict[str, str]) -> list[dict]:
    """Per folder with several files: which variable is set where. Values are only told apart."""
    folders: dict[str, dict[str, dict[str, str]]] = {}
    for name, text in sorted(files.items()):
        folders.setdefault(os.path.dirname(name), {})[os.path.basename(name)] = values(text)
    result = []
    for folder, tables in sorted(folders.items()):
        if len(tables) < 2:
            continue
        rows = []
        for name in dict.fromkeys(name for table in tables.values() for name in table):
            present = [table.get(name) for table in tables.values()]
            rows.append(
                {
                    "name": name,
                    "in": ["none" if v is None else "set" if v else "empty" for v in present],
                    "same": len({v for v in present if v}) == 1 and sum(map(bool, present)) > 1,
                }
            )
        result.append({"folder": folder, "files": list(tables), "rows": rows})
    return result


# --- Git ------------------------------------------------------------------------------------------


def _pattern(line: str) -> tuple[re.Pattern, bool, bool] | None:
    """One line of a ``.gitignore``: (pattern for a path, only folders, is an exception)."""
    line = line.rstrip("\r\n")
    line = line if line.endswith("\\ ") else line.rstrip()
    if not line or line.startswith("#"):
        return None
    exception, line = line.startswith("!"), line.removeprefix("!")
    folders, line = line.endswith("/"), line.rstrip("/")
    anchored, line = "/" in line, line.lstrip("/")
    text, index = "", 0
    while index < len(line):
        char = line[index]
        if line.startswith("**/", index):
            text, index = text + r"(?:.*/)?", index + 3
        elif line.startswith("**", index):
            text, index = text + ".*", index + 2
        elif char == "*":
            text, index = text + "[^/]*", index + 1
        elif char == "?":
            text, index = text + "[^/]", index + 1
        elif char == "[" and (end := line.find("]", index + 2)) > 0:
            group = line[index + 1 : end].replace("\\", "\\\\")
            text, index = text + "[" + re.sub("^!", "^", group) + "]", end + 1
        else:
            if char == "\\" and index + 1 < len(line):
                index, char = index + 1, line[index + 1]
            text, index = text + re.escape(char), index + 1
    try:
        return re.compile(text if anchored else r"(?:.*/)?" + text), folders, exception
    except re.error:
        return None


def ignored(root: Path, file: str) -> bool:
    """Whether the repository's own rules keep ``file`` out of Git.

    https://git-scm.com/docs/gitignore. Rules of the whole computer are not looked at.
    """
    parts = file.split("/")
    rules: list[tuple[str, tuple]] = []
    for depth in range(len(parts)):
        base = "/".join(parts[:depth])
        places = [root / base / ".gitignore"]
        if not depth and (shared := gitinfo.exclude(root)):
            places.insert(0, shared)
        for place in places:
            try:
                text = contents(place).decode("utf-8-sig", "replace")
            except (OSError, ValueError):
                continue
            rules += [(base, rule) for line in text.splitlines() if (rule := _pattern(line))]
    # A file inside an ignored folder cannot be brought back, so look from the outside in.
    for depth in range(1, len(parts) + 1):
        path, state = "/".join(parts[:depth]), False
        for base, (pattern, folders, exception) in rules:
            if folders and depth == len(parts):
                continue
            if base and not path.startswith(base + "/"):
                continue
            if pattern.fullmatch(path[len(base) + 1 :] if base else path):
                state = not exception
        if state:
            return True
    return False


# --- Where else the values go ---------------------------------------------------------------------

COPIES_ALL = re.compile(
    r"^\s*(?:COPY|ADD)\s+(?:--(?!from)\S+\s+)*\.?/?\*?\s+\S", re.IGNORECASE | re.MULTILINE
)
HOSTS = {
    "Vercel": ("vercel.json", ".vercel"),
    "Netlify": ("netlify.toml", ".netlify"),
    "Railway": ("railway.json", "railway.toml"),
    "Render": ("render.yaml",),
    "Fly.io": ("fly.toml",),
    "Cloudflare": ("wrangler.toml", "wrangler.json", "wrangler.jsonc"),
    "Heroku": ("Procfile",),
    "Firebase": ("firebase.json",),
}


def _small(path: Path) -> str:
    try:
        return contents(path, MAX_CODE).decode("utf-8", "replace")[:200_000]
    except (OSError, EnvFileError):
        return ""


def baked(root: Path, files: Iterable[str]) -> list[str]:
    """Files that ``docker build`` copies into the image because nothing leaves them out.

    https://docs.docker.com/build/concepts/context/#dockerignore-files
    """
    if not COPIES_ALL.search(_small(root / "Dockerfile")):
        return []
    text = _small(root / "Dockerfile.dockerignore") or _small(root / ".dockerignore")
    # Unlike in a .gitignore, every pattern starts at the project.
    rules = [
        rule for line in text.splitlines() if (rule := _pattern(re.sub(r"^(!?)/*", r"\1/", line)))
    ]
    result = []
    for file in sorted(files):
        parts, state = file.split("/"), False
        for pattern, _, exception in rules:
            if any(pattern.fullmatch("/".join(parts[:n])) for n in range(1, len(parts) + 1)):
                state = not exception
        if not state:
            result.append(file)
    return result


def deployed(root: Path) -> list[dict]:
    """Where the project also runs, as its files tell: a changed key has to be changed there too."""
    result = [
        {"on": name, "names": []}
        for name, files in HOSTS.items()
        if any((root / file).exists() for file in files)
    ]
    names: set[str] = set()
    folder = root / ".github" / "workflows"
    try:
        flows = sorted(folder.iterdir())[:50]
    except OSError:
        flows = []
    for flow in flows:
        if flow.suffix in {".yml", ".yaml"}:
            names |= set(re.findall(r"\bsecrets\.([A-Za-z_]\w*)", _small(flow)))
    if names := names - {"GITHUB_TOKEN"}:
        result.append({"on": "GitHub Actions", "names": sorted(names)})
    return result


# --- What the code reads --------------------------------------------------------------------------

READS = re.compile(
    r"process\.env\.(\w+)"
    r"|process\.env\[\s*[\"'](\w+)"
    r"|import\.meta\.env\.(\w+)"
    r"|(?:Deno|Bun)\.env\.(?!get\b|toObject\b)(\w+)"
    r"|Deno\.env\.get\(\s*[\"'](\w+)"
    r"|os\.environ(?:\.get\(|\[)\s*[\"'](\w+)"
    r"|(?:os\.)?\bgetenv\(\s*[\"'](\w+)"
    r"|\$_(?:ENV|SERVER)\[\s*[\"'](\w+)"
    r"|\bENV(?:\.fetch\(|\[)\s*[\"'](\w+)"
    r"|os\.(?:Getenv|LookupEnv)\(\s*\"(\w+)"
    r"|\benv::var\(\s*\"(\w+)"
    r"|GetEnvironmentVariable\(\s*\"(\w+)"
    r"|(?<![\w.$])env(?:\.(?:str|int|bool|float|list|dict|url|json))?\(\s*[\"'](\w+)"
    r"|(?<![\w.])config\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']"
    r"|dotenv\.env\[\s*[\"'](\w+)"
)
DESTRUCTURED = re.compile(r"\{([^{}]{1,2000})\}\s*=\s*(?:process\.env|import\.meta\.env)\b")
FALLBACK = re.compile(r"[\"']?\s*[\])]?\s*(?:\|\||\?\?|\bor\b|,\s*[^)\s])")
# Set by systems, build tools and hosts, so nobody writes them into a file.
AUTOMATIC = re.compile(
    r"(?:NODE_ENV|PORT|HOST|HOSTNAME|HOME|PATH|PWD|USER|USERNAME|SHELL|LANG|TZ|TERM|TMPDIR|TEMP|TMP"
    r"|CI|DEBUG|LOG_LEVEL|APPDATA|LOCALAPPDATA|USERPROFILE|EDITOR|DISPLAY|BASE_URL|MODE|DEV|PROD|SSR"
    r"|NO_COLOR|FORCE_COLOR|PYTHON\w*|npm_\w+|NEXT_RUNTIME|NEXT_PHASE|ANALYZE|JEST_WORKER_ID|VITEST"
    r"|(?:VERCEL|NETLIFY|RENDER|RAILWAY|FLY|GITHUB|GITLAB|CI|CF|AWS_LAMBDA|K|XDG|LC|DYNO|HEROKU)_\w+"
    r"|DYNO|VERCEL|NETLIFY|RENDER|AWS_REGION|AWS_EXECUTION_ENV|VIRTUAL_ENV|CONDA_\w+)"
)
OTHER_TEXT = re.compile(
    r"(?:dockerfile.*|makefile|procfile|justfile|.*\.(?:ya?ml|json|jsonc|toml|ini|cfg|conf|prisma|xml"
    r"|properties|env\.d\.ts|md|graphql|ejs|hbs|liquid|erb|service|plist|gradle|cfg))"
)
MANIFESTS = re.compile(r"package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|.*\.min\.\w+")
MAX_FILES, MAX_SECONDS = 6000, 6.0


@dataclass(frozen=True)
class Code:
    """What the project's own files mention. ``complete`` is False when there was too much."""

    reads: dict[str, tuple[str, int]]  # variable -> first place without a fallback
    mentioned: frozenset[str]  # every word in capitals or snake case, in lower case
    complete: bool


def _texts(root: Path) -> Iterator[Path]:
    pending = [(str(root), 0)]
    while pending:
        directory, depth = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            name = entry.name.lower()
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth < 10 and name not in SKIPPED:
                        pending.append((entry.path, depth + 1))
                elif (
                    (is_code(name) or OTHER_TEXT.fullmatch(name))
                    and not MANIFESTS.fullmatch(name)
                    and file_kind(entry.name, os.path.basename(directory)) != "env"
                    and entry.is_file(follow_symlinks=False)
                    and entry.stat(follow_symlinks=False).st_size <= MAX_CODE
                ):
                    yield Path(entry.path)
            except OSError:
                continue


def read_code(root: Path) -> Code:
    reads: dict[str, tuple[str, int]] = {}
    mentioned: set[str] = set()
    started, count = time.monotonic(), 0
    for path in _texts(root):
        count += 1
        if count > MAX_FILES or time.monotonic() - started > MAX_SECONDS:
            return Code(reads, frozenset(mentioned), False)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        mentioned.update(word.lower() for word in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,79}", text))
        if not is_code(path.name):
            continue
        inside = path.relative_to(root).as_posix()
        for found in READS.finditer(text):
            name = next(group for group in found.groups() if group)
            if not FALLBACK.match(text, found.end()):
                reads.setdefault(name, (inside, text.count("\n", 0, found.start()) + 1))
        for found in DESTRUCTURED.finditer(text):
            line = text.count("\n", 0, found.start()) + 1
            for part in found[1].split(","):
                name = part.split(":")[0].strip()
                if re.fullmatch(r"[A-Za-z_]\w{1,79}", name) and "=" not in part:
                    reads.setdefault(name, (inside, line))
    return Code(reads, frozenset(mentioned), True)


def undefined(code: Code, files: dict[str, str], templates: Iterable[Path] = ()) -> list[dict]:
    """Variables the code needs and no file sets. Those in an example file are told elsewhere."""
    known = {name for text in files.values() for item in parse(text) if (name := item.name)}
    for template in templates:
        try:
            known |= {item.name for item in parse(text_of(template))}
        except (OSError, ValueError):
            continue
    return [
        {"name": name, "file": file, "line": line}
        for name, (file, line) in sorted(code.reads.items())
        if name not in known and name.isupper() and not AUTOMATIC.fullmatch(name)
    ]


def unused(code: Code, files: dict[str, str]) -> list[dict]:
    """Variables no other file mentions. Libraries may still read them without naming them."""
    result = []
    for file, text in sorted(files.items()):
        for name, value in values(text).items():
            if not value or name.lower() in code.mentioned or AUTOMATIC.fullmatch(name):
                continue
            known = service_for_name(name)
            # `openai` in the code is enough: its package reads OPENAI_API_KEY by itself.
            if known and {known.id.split("_")[0], *known.name.lower().split()} & code.mentioned:
                continue
            result.append({"name": name, "file": file})
    return result


# --- An example file ------------------------------------------------------------------------------

SAFE = re.compile(
    r"true|false|yes|no|on|off|\d{1,5}|development|production|staging|test|local|debug|info|warn(?:ing)?"
    r"|error|utf-?8|(?:https?://)?(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d{1,5})?/?",
    re.IGNORECASE,
)


def example(text: str) -> str:
    """The same variables without their values, safe to share and to keep in Git.

    A value stays only when it is a plain setting such as a port. Comments that hold an email
    address, a password or an old value are left out.
    """
    result = []
    items = {item.line: item for item in parse(text)}
    lines = text.lstrip("\ufeff").splitlines()
    number = 0
    while (number := number + 1) <= len(lines):
        line, item = lines[number - 1].strip(), items.get(number)
        if item and not item.commented and item.name:
            value = item.value.reveal() if item.value is not None else ""
            keep = value if SAFE.fullmatch(value) and not is_secret_name(item.name) else ""
            prefix = "export " if re.match(r"export\s", line) else ""
            result.append(f"{prefix}{item.name}={keep}")
            number = max(number, item.end_line)
        elif not line:
            result.append("")
        elif (
            line.startswith("#") and not item and re.fullmatch(r"#[\w\s.,:;()'/&!?-]{0,120}", line)
        ):
            private = re.search(
                r"pass|pwd|\bpw\b|\bpin\b|secret|key\s*[:=]|token\s*[:=]|\w{20,}|\d{5,}"
                r"|\b(?=\w*\d)(?=\w*[a-z])\w{6,}",  # "hunter2" looks like no ordinary word
                line,
                re.IGNORECASE,
            )
            if not private:
                result.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(result)).strip("\n") + "\n"
