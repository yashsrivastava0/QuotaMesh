"""Files to take along: end dates, handover lists, and everything for another password manager."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import Field

from quotamesh import lists
from quotamesh.library import LibraryError
from quotamesh.routes.library import NO_STORE, Body, in_browser, signed_in

router = APIRouter(dependencies=[Depends(signed_in)])


class Handover(Body):
    project: int | None = None
    owner: str | None = Field(None, max_length=100)
    csv: bool = False


class Understood(Body):
    understood: bool = Field(False, strict=True)

    def confirmed(self) -> None:
        if not self.understood:
            raise LibraryError("Confirm first that anyone who opens this file can read it.")


def sent(file: lists.File) -> Response:
    headers = NO_STORE | {"Content-Disposition": f'attachment; filename="{file.name}"'}
    return Response(file.content, media_type=file.media_type, headers=headers)


@router.get("/api/calendar")
def calendar(request: Request):
    """End dates of keys, credit, certificates and models, for the person's own calendar."""
    return sent(lists.calendar(request.app.state.library))


@router.get("/api/handover")
def handover(
    request: Request,
    project: int | None = None,
    owner: str | None = None,
    csv: bool = False,
    show: bool = False,
):
    """What a project uses or an owner pays for. ``show`` opens the page, ready to print."""
    file = lists.handover(request.app.state.library, project, owner, table=csv)
    if show and not csv:
        headers = NO_STORE | {"Content-Security-Policy": f"{lists.POLICY}; frame-ancestors 'none'"}
        return Response(file.content, media_type=file.media_type, headers=headers)
    return sent(file)


@router.post("/api/passwords", dependencies=[Depends(in_browser)])
def passwords(request: Request, body: Understood):
    """Every saved value in readable text, to move to a password manager."""
    body.confirmed()
    return sent(lists.passwords(request.app.state.library))
