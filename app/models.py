"""Shared domain errors and API response envelopes."""

from typing import Any, Literal


ErrorCode = Literal[
    "forbidden",
    "not_found",
    "invalid_request",
    "needs_clarification",
]

Role = Literal["teen", "parent", "coach"]


class ToolApiError(Exception):
    """Domain exception mapped to an error envelope."""

    def __init__(self, code: ErrorCode, message: str, http_status: int = 200) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def ok_response(data: dict[str, Any]) -> dict[str, Any]:
    """Build a success response dictionary matching the required envelope."""
    return {"ok": True, "data": data}


def error_response(code: ErrorCode, message: str) -> dict[str, Any]:
    """Build an error response dictionary matching the required envelope."""
    return {"ok": False, "error": {"code": code, "message": message}}
