"""Local, explicit controls for the project's own bounded practice window."""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .owned_desktop_workbench import (
    OwnedDesktopConflict,
    OwnedDesktopUnavailable,
    OwnedDesktopWorkbench,
)

PracticeId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
FrameSequence = Annotated[int, Field(ge=0, lt=60)]


class _EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def register_owned_desktop_practice(
    api: FastAPI, service: Callable[[], OwnedDesktopWorkbench]
) -> None:
    @api.exception_handler(OwnedDesktopConflict)
    async def conflict(_: Request, exc: OwnedDesktopConflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @api.exception_handler(OwnedDesktopUnavailable)
    async def unavailable(_: Request, exc: OwnedDesktopUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @api.get("/api/owned-desktop-practice")
    def catalog() -> dict[str, Any]:
        return service().catalog()

    @api.post("/api/owned-desktop-practice/start", status_code=202)
    def start(_: _EmptyInput) -> dict[str, Any]:
        return service().start()

    @api.get("/api/owned-desktop-practice/sessions/{identity}")
    def detail(identity: PracticeId) -> dict[str, Any]:
        return service().detail(identity)

    @api.post("/api/owned-desktop-practice/sessions/{identity}/stop", status_code=202)
    def stop(identity: PracticeId, _: _EmptyInput) -> dict[str, Any]:
        return service().stop(identity)

    @api.get("/api/owned-desktop-practice/sessions/{identity}/review")
    def review(identity: PracticeId) -> dict[str, Any]:
        return service().review(identity)

    @api.get("/api/owned-desktop-practice/sessions/{identity}/frames/{sequence}")
    def frame(identity: PracticeId, sequence: FrameSequence) -> Response:
        return Response(service().frame(identity, sequence), media_type="image/png")
