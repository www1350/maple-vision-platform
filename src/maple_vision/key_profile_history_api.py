"""Local immutable key-profile history, with explicit saves and passive reads."""

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from .key_profile_history import (
    MAX_REQUEST_BYTES,
    KeyProfileError,
    KeyProfileHistory,
    SnapshotReader,
    _document,
)


def register_key_profile_history(
    api: FastAPI,
    service: Callable[[], KeyProfileHistory],
    snapshot_reader: SnapshotReader,
) -> None:
    @api.exception_handler(KeyProfileError)
    async def history_error(_: Request, exc: KeyProfileError) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=exc.status)

    async def command(request: Request) -> dict[str, Any]:
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_REQUEST_BYTES:
                raise KeyProfileError("invalid_request")
            data.extend(chunk)
        return _document(bytes(data))

    @api.get("/api/key-profiles")
    def catalog() -> dict[str, Any]:
        return service().catalog()

    @api.post("/api/key-profiles/sources")
    async def save_source(request: Request) -> JSONResponse:
        body = await command(request)
        result, created = await run_in_threadpool(service().save_source, body, snapshot_reader)
        return JSONResponse(result, status_code=201 if created else 200)

    @api.get("/api/key-profiles/sources/{identity}")
    def source(identity: str) -> dict[str, Any]:
        return service().source(identity)

    @api.get("/api/key-profiles/sources/{identity}/image.png")
    def image(identity: str) -> Response:
        return Response(service().source_image(identity), media_type="image/png")

    @api.post("/api/key-profiles/versions")
    async def save_version(request: Request) -> JSONResponse:
        result, created = await run_in_threadpool(service().save_version, await command(request))
        return JSONResponse(result, status_code=201 if created else 200)

    @api.get("/api/key-profiles/versions/{identity}")
    def version(identity: str) -> dict[str, Any]:
        return service().version(identity)

    @api.get("/api/key-profiles/versions/{identity}/confirmation.json")
    def confirmation(identity: str) -> Response:
        return Response(
            service().confirmation(identity),
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="input-binding-confirmation.json"'
            },
        )
