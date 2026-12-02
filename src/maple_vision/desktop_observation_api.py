"""Local HTTP controls for explicitly started, bounded read-only window jobs."""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .desktop_observation_workbench import (
    DesktopObservationConflict,
    DesktopObservationUnavailable,
    DesktopObservationWorkbench,
)

ObservationId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class _EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _StartInput(_EmptyInput):
    selection_token: ObservationId


def register_desktop_observation(
    api: FastAPI, service: Callable[[], DesktopObservationWorkbench]
) -> None:
    """Register controls without constructing a native backend or taking a frame."""

    @api.exception_handler(DesktopObservationConflict)
    async def conflict(_: Request, exc: DesktopObservationConflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @api.exception_handler(DesktopObservationUnavailable)
    async def unavailable(_: Request, exc: DesktopObservationUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @api.get("/api/desktop-observation")
    def catalog() -> dict[str, Any]:
        return service().catalog()

    @api.post("/api/desktop-observation/windows")
    def windows(_: _EmptyInput) -> dict[str, Any]:
        return service().list_windows()

    @api.post("/api/desktop-observation/start", status_code=202)
    def start(config: _StartInput) -> dict[str, Any]:
        return service().start(config.selection_token)

    @api.get("/api/desktop-observation/sessions/{identity}")
    def detail(identity: ObservationId) -> dict[str, Any]:
        return service().detail(identity)

    @api.post("/api/desktop-observation/sessions/{identity}/stop", status_code=202)
    def stop(identity: ObservationId, _: _EmptyInput) -> dict[str, Any]:
        return service().stop(identity)

    @api.get("/api/desktop-observation/sessions/{identity}/files/{member:path}")
    def saved_member(identity: ObservationId, member: str) -> Response:
        # Return the exact bytes verified by the service. A FileResponse would
        # reopen the path later and could serve a different file after validation.
        raw, media_type = service().saved_member(identity, member)
        headers: dict[str, str] = {}
        if member == "index.html":
            # The immutable series viewer has inline script/style. Its own narrow
            # policy must survive the workbench's default, external-script policy.
            headers["Content-Security-Policy"] = (
                "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'"
            )
        return Response(raw, media_type=media_type, headers=headers)
