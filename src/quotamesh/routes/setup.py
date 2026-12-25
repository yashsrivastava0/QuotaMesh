"""Set up coding agents and folder rules from the dashboard.

``GET /api/setup`` answers::

    {"agents": [{"id": "claude", "name": "Claude Code", "on": false, "found": true,
                 "type": "/keys"}, {"id": "codex", ..., "type": "$keys"}],
     "owner_rules": [{"folder": "/home/me/work", "owner": "Company"}],
     "home": "/home/me",
     "terminal": {"command": "quotamesh", "on_path": true}}

A rule on ``home`` says who pays for everything else on this computer.

Both changes answer the same, with ``messages`` (to show the person) after switching an agent and
``changed`` (projects that got an owner) after a folder rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from quotamesh import agents
from quotamesh.library import LibraryError
from quotamesh.routes.library import NO_STORE, Body, in_browser, signed_in

router = APIRouter(dependencies=[Depends(signed_in)])


def view(app) -> dict:
    demo = app.state.demo_folder is not None  # the demo does not look at your own settings
    return {
        "agents": [
            {
                "id": agent,
                "name": name,
                "on": not demo and agents.installed(agent),
                "found": not demo and agents.found(agent),
                "type": typed,
            }
            for agent, (name, typed) in agents.AGENTS.items()
        ],
        "owner_rules": app.state.library.owner_rules(),
        # Resolved, as folder rules are. The demo's computer is its sample folder.
        "home": str((app.state.demo_folder or Path.home()).resolve()),
        "terminal": agents.terminal(),
    }


@router.get("/api/setup")
def setup(request: Request):
    return JSONResponse(view(request.app), headers=NO_STORE)


class Agents(Body):
    agent: Literal["claude", "codex"] | None = None
    on: bool


@router.post("/api/setup/agents", dependencies=[Depends(in_browser)])
def switch_agents(request: Request, body: Agents):
    """Add or remove the skill and hooks. Only a click in the dashboard can do this."""
    if request.app.state.demo_folder:
        raise LibraryError("The demo does not change your coding agents. Run `quotamesh start`.")
    messages, refused = [], []
    for agent in [body.agent] if body.agent else agents.default_agents(body.on):
        try:
            messages += agents.switch(agent, body.on)
        except agents.Refused as exc:
            refused.append(str(exc))
        except OSError:
            refused.append("Your computer did not allow this change.")
    request.app.state.activity.changed()
    if refused:
        raise LibraryError(" ".join(refused))
    return JSONResponse(view(request.app) | {"messages": messages}, headers=NO_STORE)


class OwnerRule(Body):
    folder: str = Field(max_length=4096)
    owner: str | None = Field(default=None, max_length=40)


@router.post("/api/setup/owner-rules")
def owner_rule(request: Request, body: OwnerRule):
    """Say who pays for everything under a folder, or forget it with no owner."""
    demo = request.app.state.demo_folder
    if demo and not Path(body.folder).resolve().is_relative_to(demo):
        raise LibraryError("The demo uses its own sample folder. Run `quotamesh start` for yours.")
    changed = request.app.state.library.set_owner_rule(body.folder, body.owner)
    request.app.state.activity.changed()
    return JSONResponse(view(request.app) | {"changed": changed}, headers=NO_STORE)
