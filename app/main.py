"""FastAPI HTTP service exposing GET /tools, POST /tools/<name>, and POST /reset."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth import authenticate_caller
from app.models import ToolApiError, error_response, ok_response
from app.store import DataStore
from app.catalog import TOOL_SPECS, validate_args
from app.tools import TOOL_HANDLERS


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # A duplicated caller_id or session_id makes it unclear who or what to act on.
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ToolApiError("invalid_request", "Repeated JSON fields are not allowed.")
    return obj


def create_app(store: DataStore | None = None) -> FastAPI:
    """Create a configured FastAPI application bound to the provided DataStore."""
    app_store = store or DataStore()
    app = FastAPI(
        title="Alcovia AI Assistant Tool Service",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
    )
    app.state.store = app_store

    @app.exception_handler(ToolApiError)
    async def handle_tool_api_error(_: Request, exc: ToolApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content=error_response(exc.code, exc.message),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "invalid_request"
        return JSONResponse(
            status_code=exc.status_code,
            content=error_response(code, str(exc.detail)),
        )

    @app.exception_handler(OSError)
    async def handle_storage_error(_: Request, exc: OSError) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content=error_response(
                "invalid_request", "Storage unavailable. Check the current state before retrying."
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content=error_response("invalid_request", "Internal server error while executing tool."),
        )

    @app.get("/tools")
    async def list_tools() -> dict[str, Any]:
        return {"tools": TOOL_SPECS}

    @app.post("/reset")
    async def reset_state(request: Request) -> dict[str, Any]:
        request.app.state.store.reset()
        return ok_response({"reset": True})

    @app.post("/tools/{tool_name}")
    async def call_tool(tool_name: str, request: Request) -> JSONResponse:
        handler = TOOL_HANDLERS.get(tool_name)
        if handler is None:
            return JSONResponse(
                status_code=404,
                content=error_response(
                    "not_found",
                    "Unknown tool. Call GET /tools to list available tools.",
                ),
            )

        try:
            body = json.loads(await request.body(), object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            return JSONResponse(
                status_code=200,
                content=error_response("invalid_request", "Request body must be valid JSON."),
            )

        if not isinstance(body, dict):
            return JSONResponse(
                status_code=200,
                content=error_response("invalid_request", "Request body must be a JSON object."),
            )

        if body.keys() - {"caller_id", "role", "args"}:
            raise ToolApiError("invalid_request", "Pass tool arguments inside 'args' only.")

        caller = authenticate_caller(
            request.app.state.store,
            body.get("caller_id"),
            body.get("role"),
        )

        args = validate_args(tool_name, body.get("args", {}))
        data = handler(request.app.state.store, caller, args)
        return JSONResponse(status_code=200, content=ok_response(data))

    return app


app = create_app()
