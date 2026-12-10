"""Explicit task preparation/start requests and passive historical projections."""

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from .task_start import MAX_COMMAND_BYTES, TaskStartError, TaskStartStore, document


def register_task_start(api: FastAPI, service: Callable[[], TaskStartStore]) -> None:
    @api.exception_handler(TaskStartError)
    async def task_start_error(_: Request, exc: TaskStartError) -> JSONResponse:
        return JSONResponse({"code": exc.code, "detail": str(exc)}, status_code=exc.status)

    async def body(request: Request) -> dict[str, Any]:
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_COMMAND_BYTES:
                raise TaskStartError("invalid_request")
            raw.extend(chunk)
        return document(bytes(raw))

    @api.post("/api/task-preview")
    async def preview(request: Request) -> dict[str, Any]:
        result: dict[str, Any] = await run_in_threadpool(service().preview, await body(request))
        return result

    @api.post("/api/task-starts")
    async def start(request: Request) -> JSONResponse:
        result, created = await run_in_threadpool(service().start, await body(request))
        return JSONResponse(result, status_code=201 if created else 200)

    @api.get("/api/task-starts")
    def catalog() -> dict[str, Any]:
        return service().catalog()

    @api.get("/api/task-starts/{identity}")
    def get(identity: str) -> dict[str, Any]:
        return service().get(identity)
