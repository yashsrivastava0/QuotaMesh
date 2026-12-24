"""Write values into a project's ``.env`` file: missing ones, vanished ones and repaired ones.

Like Connect, every change is planned first, shown with shortened values, and written only while
the file is still what was shown.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from quotamesh import checkup, envwrite
from quotamesh.envfile import EnvFileError, assignments
from quotamesh.envwrite import Edit
from quotamesh.library import Library, LibraryError
from quotamesh.recognize import mask, recognize, service_for_name, words
from quotamesh.scan import file_kind
from quotamesh.services import service
from quotamesh.vault import TOKEN_PREFIX
from quotamesh.wiring import Change, Plan, _checked, _show, _write

BROKEN = {"rejected", "expired", "no_credit", "blocked", "off"}


def _hint(name: str, value: str) -> str:
    match = recognize(name, value)
    if match is None and not checkup.is_secret_name(name):
        return value  # an ordinary setting such as a port
    return mask(value, match.kind if match else "other")


def _target(library: Library, project: int, file: str) -> Path:
    root = Path(library.project(project)["path"]).resolve()
    target = (root / file).resolve()
    if not target.is_relative_to(root) or file_kind(target.name, target.parent.name) != "env":
        raise LibraryError("This file cannot be changed.")
    if not target.parent.is_dir():
        raise LibraryError("That folder does not exist.")
    return target


def candidates(name: str, keys: Iterable[dict[str, Any]], owner: str | None) -> list[dict]:
    """Saved entries that could be the value of a variable, the best one first.

    ``sure`` marks the one that may be chosen beforehand: the same variable, paid by the same
    person as the project, and not known to be broken.
    """
    upper, known, found = name.upper(), service_for_name(name), []
    for key in keys:
        same_name = any(place["name"].upper() == upper for place in key["places"]) or any(
            place["name"].upper() == upper for place in key["elsewhere"]
        )
        half = service(key["service"]).username.upper() == upper and key["username"]
        fits = (
            known is not None
            and known.id == key["service"]
            and checkup.is_secret_name(name)
            and key["kind"] not in {"id", "password"}
            # STRIPE_WEBHOOK_SECRET is not filled with a Stripe API key.
            and "WEBHOOK" not in words(name)
            and key["testable"]
        )
        if not (same_name or half or fits) or key["kind"] == "id" and not same_name:
            continue
        works, mine = key["state"] not in BROKEN, key["owner"] == owner
        found.append(
            {
                "id": key["id"],
                "user": bool(half and not same_name),
                "rank": (not works, not mine, not (same_name or half), key["id"]),
                "sure": bool(works and mine and owner),
            }
        )
    found.sort(key=lambda item: item["rank"])
    return [
        {"id": item["id"], "user": item["user"], "sure": item["sure"] and not index}
        for index, item in enumerate(found)
    ]


def _line(prefix: str, name: str, value: str, end: str) -> str:
    return f"{prefix}{name}={checkup.quoted(value)}{end}"


def plan_values(library: Library, target: Path, wanted: dict[str, str]) -> Plan:
    """Set variables in one existing file: in their own line when there is one, else at the end."""
    lines, plan = envwrite.read(target), Plan()
    change = Change(str(target), "")
    end = next((envwrite.ending(line) for line in lines if envwrite.ending(line)), os.linesep)
    present = {
        item.name: item for item in assignments("".join(lines)) if item.name and not item.commented
    }
    added = []
    for name, value in wanted.items():
        item = present.get(name)
        hints = [(value, _hint(name, value))]
        if item is None:
            added.append((name, value))
            continue
        old = lines[item.line - 1]
        if item.end_line != item.line or TOKEN_PREFIX in old:
            raise LibraryError(f"{name} has to be changed by hand.")
        prefix = re.match(r"\ufeff?(\s*(?:export\s+)?)", old).group(1)
        mark = envwrite.BOM if old.startswith(envwrite.BOM) else ""
        new = mark + _line(prefix, name, value, envwrite.ending(old) or "")
        if new == old:
            continue
        if item.value is not None and (before := item.value.reveal()):
            hints.append((before, _hint(name, before)))
        # The longest text first, so a value inside another one is shortened as a whole.
        hints.sort(key=lambda pair: -len(pair[0]))
        change.edits.append(Edit(item.line, old, new))
        change.shown.append(_show(item.line, old, new, hints))
    if added:
        last = len(lines)
        if lines and not envwrite.ending(lines[-1]):
            # The new lines need a line break before them; it belongs to the last line.
            closed = next((e for e in change.edits if e.line == last), None)
            if closed:
                change.edits[change.edits.index(closed)] = Edit(last, closed.old, closed.new + end)
            else:
                change.edits.append(Edit(last, lines[-1], lines[-1] + end))
        for name, value in added:
            new = _line("", name, value, end)
            change.edits.append(Edit(last + 1, None, new))
            change.shown.append(_show(last + 1, None, new, [(value, _hint(name, value))]))
    if change.edits:
        plan.changes.append(change)
    return plan


def new_file(library: Library, template: str, wanted: dict[str, str]) -> tuple[str, list[dict]]:
    """The text of a new file made from an example, and how its filled lines are shown."""
    lines, shown, written = template.lstrip(envwrite.BOM).splitlines(keepends=True), [], set()
    end = next((envwrite.ending(line) for line in lines if envwrite.ending(line)), os.linesep)
    for item in assignments("".join(lines)):
        if item.commented or item.name not in wanted or item.end_line != item.line:
            continue
        old, value = lines[item.line - 1], wanted[item.name]
        prefix = re.match(r"(\s*(?:export\s+)?)", old).group(1)
        lines[item.line - 1] = _line(prefix, item.name, value, envwrite.ending(old) or end)
        shown.append(
            _show(item.line, None, lines[item.line - 1], [(value, _hint(item.name, value))])
        )
        written.add(item.name)
    if lines and not envwrite.ending(lines[-1]):
        lines[-1] += end
    for name, value in wanted.items():
        if name not in written:
            lines.append(_line("", name, value, end))
            shown.append(_show(len(lines), None, lines[-1], [(value, _hint(name, value))]))
    return "".join(lines), shown


def create(target: Path, text: str) -> None:
    """Write a file that does not exist yet, readable for its owner only."""
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise LibraryError(f"{target.name} already exists, so it was left as it is.") from None
    except OSError:
        raise LibraryError("The file could not be created there.") from None
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(text.encode("utf-8"))


def apply(library: Library, plan: Plan, version: str) -> int:
    _checked(library, plan, version)
    try:
        _write(plan.changes)
    except EnvFileError as exc:
        raise LibraryError(str(exc)) from None
    return len(plan.changes)
