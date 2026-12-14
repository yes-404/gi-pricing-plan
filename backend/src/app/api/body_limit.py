"""The request-body limit on every operation that takes a body (FR-450, FD-1802).

`POST`, `PUT` and `PATCH` are capped; no `GET` or `DELETE` route reads a body (a test walks
the routes to keep it so). Two limits: the upload limit, on the two upload routes and on the
one route FR-450 names as an exception, and the default limit on every other operation.

Pure ASGI, not `BaseHTTPMiddleware` and not a dependency. FastAPI parses a body (`await
request.form()` or `await request.json()`) in `get_request_handler`, **before** the
dependencies and the handler run, so a per-route cap cannot see the request until the
whole body has been read. The cap therefore sits below routing, and the order rules in the
`fastapi-service` skill apply:

* it is added to the application **before** `TraceMiddleware`, which stays outermost, so a
  413 carries `trace_id` (FR-445);
* on the default limit the middleware reads the body itself before the application runs,
  keeping at most the limit in memory, and replays it: a route that never reads its body
  is held to the limit too;
* on the upload limit nothing is held: a limit passed while the body streams is raised from
  the wrapped `receive` as
  `fastapi.HTTPException`: FastAPI's body parsing turns any other exception into a 400,
  and `HTTPException` it re-raises to the handler `errors.py` installs.
"""

from __future__ import annotations

import re
from typing import Any, Final

from fastapi import HTTPException, status
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.responses import PROBLEM_MEDIA_TYPE, problems
from app.errors import PlatformError, problem_response

__all__ = [
    "BODY_METHODS",
    "MIB",
    "UPLOAD_LIMIT_ROUTES",
    "UPLOAD_ROUTES",
    "BodyLimitMiddleware",
    "with_body_limit_413",
]

MIB: Final = 1024 * 1024

#: The methods whose body is capped, and so the operations that declare `413` (FR-450).
BODY_METHODS: Final = frozenset({"POST", "PUT", "PATCH"})

#: The upload routes: the upload limit, and a refusal that points at the blob store.
UPLOAD_ROUTES: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^/api/v1/rate-tables/[^/]+/import$"),
    re.compile(r"^/api/v1/sources/[^/]+/preview$"),
)

#: FR-450's named exception: a JSON route held to the upload limit, not the default one.
#: A reference-table version load states no row maximum.
UPLOAD_LIMIT_ROUTES: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^/api/v1/reference-tables/[^/]+/versions$"),
)

_CODE: Final = "PAYLOAD_TOO_LARGE"
_TITLE: Final = "Request body too large"


def too_large_detail(max_bytes: int, *, upload: bool) -> str:
    """The refusal's text: the limit, never a value from the request (NFR-499)."""
    detail = f"The request body is larger than the {max_bytes // MIB} MiB limit."
    if upload:
        detail += " Upload a larger file to the blob store and ingest it from there (07 FR-1776)."
    return detail


class BodyLimitMiddleware:
    """Refuse a body past its route's limit, before any of it is held."""

    def __init__(self, app: ASGIApp, *, upload_bytes: int, default_bytes: int) -> None:
        self.app = app
        self.upload_bytes = upload_bytes
        self.default_bytes = default_bytes

    def limit(self, scope: Scope) -> tuple[int, bool] | None:
        """`(limit in bytes, is an upload route)`, or `None` when the request is not capped."""
        if scope["type"] != "http" or scope["method"] not in BODY_METHODS:
            return None
        path = scope["path"]
        if any(r.match(path) for r in UPLOAD_ROUTES):
            return self.upload_bytes, True
        if any(r.match(path) for r in UPLOAD_LIMIT_ROUTES):
            return self.upload_bytes, False
        return self.default_bytes, False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        capped = self.limit(scope)
        if capped is None:
            await self.app(scope, receive, send)
            return
        limit, upload = capped
        declared = Headers(scope=scope).get("content-length")
        # ASCII digits only: `str.isdigit` also accepts digits `int` cannot parse.
        if (
            declared is not None
            and declared.isascii()
            and declared.isdigit()
            and int(declared) > limit
        ):
            await self._refuse(scope, receive, send, limit, upload=upload)
            return
        if not self._upload_class(scope):
            await self._drained(scope, receive, send, limit)
            return
        await self._counted(scope, receive, send, limit, upload=upload)

    def _upload_class(self, scope: Scope) -> bool:
        path = scope["path"]
        return any(r.match(path) for r in (*UPLOAD_ROUTES, *UPLOAD_LIMIT_ROUTES))

    async def _refuse(
        self, scope: Scope, receive: Receive, send: Send, limit: int, *, upload: bool
    ) -> None:
        problem = PlatformError(
            _CODE,
            _TITLE,
            status.HTTP_413_CONTENT_TOO_LARGE,
            too_large_detail(limit, upload=upload),
        ).to_problem(scope["path"])
        await problem_response(problem)(scope, receive, send)

    async def _drained(self, scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        """The default class: read the body here, at most `limit` bytes kept, and refuse on
        passing it before the application runs, so a route that never reads its body (or
        reads it only in its handler) is held to the limit too. What was read is replayed."""
        chunks: list[bytes] = []
        seen = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body = message.get("body", b"")
            seen += len(body)
            if seen > limit:
                await self._refuse(scope, receive, send, limit, upload=False)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": b"".join(chunks), "more_body": False}

        await self.app(scope, replay, send)

    async def _counted(
        self, scope: Scope, receive: Receive, send: Send, limit: int, *, upload: bool
    ) -> None:
        """The upload class: count the body as the application reads it, never holding it.
        Each of these routes declares a body, which FastAPI reads whole before the
        operation's dependencies, its authorisation or its handler run."""
        seen = 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > limit:
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE, too_large_detail(limit, upload=upload)
                )
            return message

        await self.app(scope, counted, send)


def with_body_limit_413(document: dict[str, Any]) -> dict[str, Any]:
    """Declare `413` on every capped operation, in one pass over the assembled document.

    The declaration is the same as a route's `responses=problems(413)` would publish, so an
    operation declares `413` if and only if the middleware caps it, and no route declares it
    by hand.
    """
    declared = problems(413)[413]
    schema = declared["content"][PROBLEM_MEDIA_TYPE]["schema"]
    for path_item in document.get("paths", {}).values():
        for method, operation in path_item.items():
            if method.upper() in BODY_METHODS:
                # What FastAPI publishes for `responses=problems(413)`: its `model=` adds the
                # `application/json` entry beside the problem media type.
                operation.setdefault("responses", {})["413"] = {
                    "description": declared["description"],
                    "content": {
                        "application/json": {"schema": dict(schema)},
                        PROBLEM_MEDIA_TYPE: {"schema": dict(schema)},
                    },
                }
    return document
