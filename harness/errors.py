"""Error classes the executor reports back to the planner.

The planner gets a short, typed signal ("timeout", "element_missing") instead of
a stack trace, so it can decide what to do next.
"""

from __future__ import annotations

from enum import Enum


class ErrorClass(str, Enum):
    TIMEOUT = "timeout"              # call exceeded its deadline
    MALFORMED = "malformed"          # tool returned something that fails validation
    ELEMENT_MISSING = "element_missing"  # target element not on the page (often stale ids)
    TRANSIENT = "transient"          # crash / connection drop; safe to retry
    BLOCKED = "blocked"              # guardrail refused the action
    REJECTED = "rejected"            # human rejected the approval request
    FATAL = "fatal"                  # anything else; do not retry


class ToolError(Exception):
    error_class: ErrorClass = ErrorClass.FATAL


class ToolTimeout(ToolError):
    error_class = ErrorClass.TIMEOUT


class MalformedResult(ToolError):
    error_class = ErrorClass.MALFORMED


class ElementMissing(ToolError):
    error_class = ErrorClass.ELEMENT_MISSING


class TransientError(ToolError):
    error_class = ErrorClass.TRANSIENT


RETRYABLE = {ErrorClass.TIMEOUT, ErrorClass.MALFORMED, ErrorClass.TRANSIENT}


def classify(exc: BaseException) -> ErrorClass:
    if isinstance(exc, ToolError):
        return exc.error_class
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "timeout" in name or "timeout" in msg:
        return ErrorClass.TIMEOUT
    if isinstance(exc, (ConnectionError, OSError)) or "crash" in msg or "closed" in msg:
        return ErrorClass.TRANSIENT
    return ErrorClass.FATAL
