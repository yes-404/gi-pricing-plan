"""FR-450: a request body past the stated limit is a 413 before the handler (FD-1802).

DB-free: a small app carries the middleware, the trace middleware outside it, the error
handlers, one `File()` upload route and one JSON route on every body method, with
sentinels that record whether a dependency or a handler ran.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from collections.abc import AsyncIterator
from typing import Annotated, Any, get_type_hints

import httpx
import pytest
from fastapi import Depends, FastAPI, File, Request, UploadFile
from fastapi.routing import APIRoute

from app.api.body_limit import BODY_METHODS, MIB, UPLOAD_ROUTES, BodyLimitMiddleware
from app.config import Environment, Settings
from app.errors import install_error_handlers
from app.main import create_app
from app.observability.middleware import TraceMiddleware

#: The upload routes' limit and the default limit, apart so a class mix-up is visible.
LIMIT = 4096
SMALL = 1024
CHUNK = 512
PATH = "/api/v1/sources/abc/preview"
JSON_PATH = "/api/v1/things"
BODILESS_PATH = "/api/v1/things/abc/act"
STREAM_PATH = "/api/v1/things/abc/stream"
TRACEPARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"


def _app(entered: list[str]) -> FastAPI:
    app = FastAPI()

    def dependency() -> None:
        entered.append("dependency")

    @app.post(PATH, dependencies=[Depends(dependency)])
    async def preview(file: Annotated[UploadFile, File()]) -> dict[str, int]:
        entered.append("handler")
        return {"size": len(await file.read())}

    @app.api_route(
        JSON_PATH, methods=["POST", "PUT", "PATCH"], dependencies=[Depends(dependency)]
    )
    async def things(body: dict[str, Any]) -> dict[str, int]:
        entered.append("handler")
        return {"keys": len(body)}

    @app.api_route(JSON_PATH, methods=["GET", "DELETE"])
    async def read_things() -> dict[str, int]:
        entered.append("handler")
        return {"keys": 0}

    # An action route with no body parameter: FastAPI never reads its body.
    @app.post(BODILESS_PATH, dependencies=[Depends(dependency)])
    async def act() -> dict[str, int]:
        entered.append("handler")
        return {"acted": 1}

    # A route that acts before it reads its own body stream.
    @app.post(STREAM_PATH, dependencies=[Depends(dependency)])
    async def stream(request: Request) -> dict[str, int]:
        entered.append("handler")
        return {"size": len(await request.body())}

    # The order the application uses: the trace middleware is the outermost.
    app.add_middleware(BodyLimitMiddleware, upload_bytes=LIMIT, default_bytes=SMALL)
    app.add_middleware(TraceMiddleware)
    install_error_handlers(app)
    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def _multipart(total: int) -> tuple[bytes, str]:
    """A valid multipart body of exactly `total` bytes."""

    def build(n: int) -> tuple[bytes, str]:
        request = httpx.Request("POST", "http://t/", files={"file": ("f.csv", b"x" * n)})
        return request.read(), request.headers["content-type"]

    overhead = len(build(0)[0])
    body, content_type = build(total - overhead)
    assert len(body) == total
    return body, content_type


def _json(total: int) -> bytes:
    """A valid JSON object of exactly `total` bytes."""
    body = b'{"pad":"' + b"x" * (total - 10) + b'"}'
    assert len(body) == total
    return body


def _chunked(payload: bytes) -> AsyncIterator[bytes]:
    """The payload with no declared length: httpx sends it as `Transfer-Encoding: chunked`."""

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(payload), CHUNK):
            yield payload[start : start + CHUNK]

    return chunks()


@pytest.mark.req("FR-450")
async def test_a_declared_length_over_the_limit_is_refused_before_the_handler() -> None:
    entered: list[str] = []
    body, content_type = _multipart(LIMIT + 1)
    async with _client(_app(entered)) as client:
        response = await client.post(
            PATH, content=body, headers={"content-type": content_type, "traceparent": TRACEPARENT}
        )
    assert response.status_code == 413
    problem = response.json()
    assert problem["code"] == "PAYLOAD_TOO_LARGE"
    assert problem["trace_id"] == "0af7651916cd43dd8448eb211c80319c"
    assert response.headers["content-type"].startswith("application/problem+json")
    assert entered == []


@pytest.mark.req("FR-450")
async def test_a_declared_length_over_the_limit_reads_no_body_before_the_refusal() -> None:
    """The ordering proof (PL-2074 A4): the cap sits before body consumption.

    Green at its base by design (the middleware already checks `Content-Length` first); the
    break that turns it red is a `receive()` ahead of that check.
    """
    reads = 0
    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": b"x" * 10, "more_body": True}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    async def inner(scope: object, receive: object, send: object) -> None:
        raise AssertionError("the app was entered")

    scope = {
        "type": "http",
        "method": "POST",
        "path": PATH,
        "headers": [(b"content-length", str(LIMIT + 1).encode())],
    }
    await BodyLimitMiddleware(inner, upload_bytes=LIMIT, default_bytes=SMALL)(  # type: ignore[arg-type]
        scope, receive, send
    )
    assert reads == 0
    assert sent[0]["status"] == 413


@pytest.mark.req("FR-450")
async def test_the_refusals_trace_header_is_the_problems_trace_id() -> None:
    """Trace propagation survives the cap (PL-2074 A4): `x-trace-id` equals `trace_id`."""
    entered: list[str] = []
    body, content_type = _multipart(LIMIT + 1)
    async with _client(_app(entered)) as client:
        response = await client.post(
            PATH, content=body, headers={"content-type": content_type, "traceparent": TRACEPARENT}
        )
    assert response.status_code == 413
    assert response.headers["x-trace-id"] == response.json()["trace_id"]
    assert response.headers["x-trace-id"] == "0af7651916cd43dd8448eb211c80319c"


@pytest.mark.req("FR-450")
async def test_a_chunked_body_over_the_limit_is_refused() -> None:
    entered: list[str] = []
    pulled = 0
    payload, content_type = _multipart(LIMIT * 10)

    async def body() -> AsyncIterator[bytes]:
        nonlocal pulled
        for start in range(0, len(payload), CHUNK):
            pulled += 1
            yield payload[start : start + CHUNK]

    async with _client(_app(entered)) as client:
        response = await client.post(
            PATH,
            content=body(),
            headers={"content-type": content_type, "traceparent": TRACEPARENT},
        )
    assert response.status_code == 413
    problem = response.json()
    assert problem["code"] == "PAYLOAD_TOO_LARGE"
    # The ordering trap, part 1: the cap is raised from `receive` as `HTTPException` (a
    # `PlatformError` there would be rewritten as a 400 by FastAPI's body parsing), and
    # part 2: the problem still carries the trace id, because the trace middleware is outside.
    assert problem["trace_id"] == "0af7651916cd43dd8448eb211c80319c"
    # The body was not read to its end: the refusal came as the limit was passed.
    assert pulled <= LIMIT // CHUNK + 2
    assert entered == []


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(("size", "status"), [(LIMIT - 1, 200), (LIMIT, 200), (LIMIT + 1, 413)])
@pytest.mark.parametrize("declared", [True, False])
async def test_a_body_at_the_limit_passes(size: int, status: int, declared: bool) -> None:
    entered: list[str] = []
    body, content_type = _multipart(size)
    async with _client(_app(entered)) as client:
        response = await client.post(
            PATH,
            content=body if declared else _chunked(body),
            headers={"content-type": content_type},
        )
    assert response.status_code == status
    assert bool(entered) == (status == 200)


@pytest.mark.req("FR-450")
@pytest.mark.parametrize("method", sorted(BODY_METHODS))
@pytest.mark.parametrize(("size", "status"), [(SMALL - 1, 200), (SMALL, 200), (SMALL + 1, 413)])
@pytest.mark.parametrize("declared", [True, False])
async def test_a_json_body_at_the_default_limit_passes_and_one_byte_more_is_refused(
    method: str, size: int, status: int, declared: bool
) -> None:
    """Both checks, both ways: exactly the limit passes, one byte more is a 413 before any
    dependency or the handler runs, with a declared length and with a chunked body."""
    entered: list[str] = []
    body = _json(size)
    async with _client(_app(entered)) as client:
        response = await client.request(
            method,
            JSON_PATH,
            content=body if declared else _chunked(body),
            headers={"content-type": "application/json", "traceparent": TRACEPARENT},
        )
    assert response.status_code == status, response.text
    if status == 200:
        assert entered == ["dependency", "handler"]
        return
    assert entered == []
    problem = response.json()
    assert problem["code"] == "PAYLOAD_TOO_LARGE"
    assert problem["trace_id"] == "0af7651916cd43dd8448eb211c80319c"
    assert response.headers["x-trace-id"] == problem["trace_id"]
    assert response.headers["content-type"].startswith("application/problem+json")
    assert "limit" in problem["detail"]
    assert "blob" not in problem["detail"]


@pytest.mark.req("FR-450")
async def test_a_chunked_json_body_over_the_default_limit_is_not_read_to_its_end() -> None:
    entered: list[str] = []
    pulled = 0
    payload = _json(SMALL * 10)

    async def body() -> AsyncIterator[bytes]:
        nonlocal pulled
        for start in range(0, len(payload), CHUNK):
            pulled += 1
            yield payload[start : start + CHUNK]

    async with _client(_app(entered)) as client:
        response = await client.post(
            JSON_PATH, content=body(), headers={"content-type": "application/json"}
        )
    assert response.status_code == 413
    assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert pulled <= SMALL // CHUNK + 2
    assert entered == []


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(("size", "status"), [(SMALL, 200), (SMALL + 1, 413)])
@pytest.mark.parametrize("declared", [True, False])
async def test_a_route_with_no_body_parameter_refuses_a_body_past_the_limit(
    size: int, status: int, declared: bool
) -> None:
    """The limit holds on a route that never reads its body: one byte past it is a 413 before
    any dependency or the handler runs, with a declared length and with a chunked body."""
    entered: list[str] = []
    body = _json(size)
    async with _client(_app(entered)) as client:
        response = await client.post(
            BODILESS_PATH,
            content=body if declared else _chunked(body),
            headers={"content-type": "application/json", "traceparent": TRACEPARENT},
        )
    assert response.status_code == status, response.text
    if status == 200:
        assert entered == ["dependency", "handler"]
        return
    assert entered == []
    assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert response.json()["trace_id"] == "0af7651916cd43dd8448eb211c80319c"


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(("size", "status"), [(SMALL, 200), (SMALL + 1, 413)])
async def test_a_route_reading_its_own_stream_is_refused_before_its_handler(
    size: int, status: int
) -> None:
    """A chunked body past the limit is refused before the handler runs, even where the
    handler reads the stream itself; a body at the limit reaches it whole."""
    entered: list[str] = []
    body = _json(size)
    async with _client(_app(entered)) as client:
        response = await client.post(
            STREAM_PATH, content=_chunked(body), headers={"content-type": "application/json"}
        )
    assert response.status_code == status, response.text
    if status == 200:
        assert entered == ["dependency", "handler"]
        assert response.json() == {"size": size}
        return
    assert entered == []
    assert response.json()["code"] == "PAYLOAD_TOO_LARGE"


@pytest.mark.req("FR-450")
async def test_a_declared_json_length_over_the_default_limit_reads_no_body() -> None:
    reads = 0
    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": b"x" * 10, "more_body": True}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    async def inner(scope: object, receive: object, send: object) -> None:
        raise AssertionError("the app was entered")

    scope = {
        "type": "http",
        "method": "PATCH",
        "path": JSON_PATH,
        "headers": [(b"content-length", str(SMALL + 1).encode())],
    }
    await BodyLimitMiddleware(inner, upload_bytes=LIMIT, default_bytes=SMALL)(  # type: ignore[arg-type]
        scope, receive, send
    )
    assert reads == 0
    assert sent[0]["status"] == 413


@pytest.mark.req("FR-450")
async def test_a_content_length_of_non_ascii_digits_is_not_parsed() -> None:
    """`str.isdigit` accepts a superscript two, which `int` cannot parse: such a header is not
    a declared length, so the body is counted as read, and a small one passes."""
    sent: list[dict[str, object]] = []
    messages = [{"type": "http.request", "body": b"{}", "more_body": False}]

    async def receive() -> dict[str, object]:
        return messages.pop(0)

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    async def inner(scope: object, receive: Any, send: Any) -> None:
        assert (await receive())["body"] == b"{}"
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    scope = {
        "type": "http",
        "method": "POST",
        "path": JSON_PATH,
        "headers": [(b"content-length", "\u00b2".encode("latin-1"))],
    }
    await BodyLimitMiddleware(inner, upload_bytes=LIMIT, default_bytes=SMALL)(  # type: ignore[arg-type]
        scope, receive, send
    )
    assert sent[0]["status"] == 200


@pytest.mark.req("FR-450")
async def test_an_upload_route_keeps_its_own_limit() -> None:
    """A body past the default limit and under the upload limit passes an upload route."""
    entered: list[str] = []
    body, content_type = _multipart(SMALL + 1)
    async with _client(_app(entered)) as client:
        response = await client.post(PATH, content=body, headers={"content-type": content_type})
        assert response.status_code == 200
        body, content_type = _multipart(LIMIT + 1)
        response = await client.post(PATH, content=body, headers={"content-type": content_type})
    assert response.status_code == 413
    assert "blob store" in response.json()["detail"]


@pytest.mark.req("FR-450")
@pytest.mark.parametrize("method", ["GET", "DELETE"])
async def test_a_get_or_delete_is_not_capped(method: str) -> None:
    entered: list[str] = []
    async with _client(_app(entered)) as client:
        response = await client.request(
            method, JSON_PATH, content=_json(SMALL + 1),
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 200
    assert entered == ["handler"]


def _reads_request_body(call: Any) -> bool:
    """A callable reads the body of a `Request` it takes, under whatever parameter name."""
    function = call if inspect.isfunction(call) or inspect.ismethod(call) else type(call).__call__
    hints = get_type_hints(function)
    requests = {name for name, hint in hints.items() if hint is Request}
    if not requests:
        return False
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    return any(
        isinstance(node, ast.Attribute)
        and node.attr in {"body", "stream", "json", "form"}
        and isinstance(node.value, ast.Name)
        and node.value.id in requests
        for node in ast.walk(tree)
    )


def _reads_a_body(route: APIRoute) -> bool:
    """A route takes a body parameter, or its handler or any dependency it solves reads a
    `Request`'s body itself."""
    if route.body_field is not None or _reads_request_body(route.endpoint):
        return True
    pending = list(route.dependant.dependencies)
    while pending:
        dependant = pending.pop()
        if dependant.body_params or (
            dependant.call is not None and _reads_request_body(dependant.call)
        ):
            return True
        pending.extend(dependant.dependencies)
    return False


def _uncapped_routes_reading_a_body(app: FastAPI) -> list[str]:
    return [
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in sorted(route.methods - BODY_METHODS)
        if _reads_a_body(route)
    ]


@pytest.mark.req("FR-450")
def test_no_get_or_delete_route_reads_a_body() -> None:
    """The cap covers `BODY_METHODS` only, which holds while no other method reads a body.

    A route that starts to is reported here, and the scope of the cap is decided again.
    """
    app = create_app(Settings(environment=Environment.LOCAL, version="test"))
    assert _uncapped_routes_reading_a_body(app) == []


@pytest.mark.req("FR-450")
def test_a_get_route_reading_a_body_is_caught() -> None:
    """The proof by break: one route with a body parameter, one reading the `Request`."""
    app = FastAPI()

    @app.get("/with-body")
    async def with_body(body: dict[str, Any]) -> None: ...

    @app.delete("/reads-request")
    async def reads_request(request: Request) -> None:
        await request.body()

    async def reads_in_a_dependency(req: Request) -> None:
        await req.json()

    @app.get("/reads-in-a-dependency", dependencies=[Depends(reads_in_a_dependency)])
    async def quiet() -> None: ...

    assert _uncapped_routes_reading_a_body(app) == [
        "GET /with-body", "DELETE /reads-request", "GET /reads-in-a-dependency"
    ]


def _document() -> dict[str, Any]:
    return create_app(Settings(environment=Environment.LOCAL, version="test")).openapi()


def _unpaired(document: dict[str, Any]) -> list[str]:
    """Operations that declare 413 and are not capped, and capped ones that do not declare it.

    Capped is asked of the middleware itself, for a concrete path of each operation.
    """
    middleware = BodyLimitMiddleware(None, upload_bytes=LIMIT, default_bytes=SMALL)  # type: ignore[arg-type]
    unpaired = []
    for path, operations in document["paths"].items():
        concrete = re.sub(r"\{[^}]+\}", "abc", path)
        for method, operation in operations.items():
            scope = {"type": "http", "method": method.upper(), "path": concrete}
            capped = middleware.limit(scope) is not None
            if capped != ("413" in operation.get("responses", {})):
                unpaired.append(f"{method.upper()} {path}")
    return unpaired


@pytest.mark.req("FR-450")
def test_the_capped_operations_are_the_operations_that_declare_413() -> None:
    document = _document()
    assert _unpaired(document) == []
    declaring = [
        method
        for operations in document["paths"].values()
        for method, operation in operations.items()
        if "413" in operation.get("responses", {})
    ]
    assert declaring
    assert set(declaring) == {m.lower() for m in BODY_METHODS}


@pytest.mark.req("FR-450")
def test_every_capped_operation_is_in_the_document() -> None:
    """The pairing above reads the document, so it covers a capped operation only if the
    operation is published: none is hidden with `include_in_schema=False`."""
    app = create_app(Settings(environment=Environment.LOCAL, version="test"))
    hidden = [
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute) and not route.include_in_schema
        for method in sorted(route.methods & BODY_METHODS)
    ]
    assert hidden == []


@pytest.mark.req("FR-450")
def test_a_declaration_without_a_cap_or_a_cap_without_a_declaration_is_caught() -> None:
    """The proof by break: each direction of the pairing goes red when it is broken."""
    document = _document()
    put = document["paths"]["/api/v1/settings"]["put"]
    del put["responses"]["413"]
    get = document["paths"]["/api/v1/settings"]["get"]
    get["responses"]["413"] = {"description": "Payload too large"}
    assert _unpaired(document) == ["GET /api/v1/settings", "PUT /api/v1/settings"]


def _upload_paths() -> list[str]:
    """The real upload routes, from OpenAPI, with a concrete value per parameter."""
    paths = [
        re.sub(r"\{[^}]+\}", "abc", p)
        for p in _document()["paths"]
        if any(r.match(p) for r in UPLOAD_ROUTES)
    ]
    assert len(paths) == len(UPLOAD_ROUTES) == 2
    return paths


@pytest.mark.req("FR-450")
@pytest.mark.parametrize("path", _upload_paths())
@pytest.mark.parametrize("declared", [True, False])
async def test_the_application_caps_each_real_upload_route_before_authentication(
    path: str, declared: bool
) -> None:
    """The wiring, both routes driven: no credentials, so a 413 (not a 401) means the cap ran first.

    DB-free: the refusal is raised before routing reaches the handler or its dependencies.
    """
    # An upload limit unlike the default (1 MiB), so a fall-through to the default would show.
    app = create_app(Settings(environment=Environment.LOCAL, version="test", max_upload_body_mib=2))
    body, content_type = _multipart(2 * MIB + 1)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 64 * 1024):
            yield body[start : start + 64 * 1024]

    async with _client(app) as client:
        response = await client.post(
            path,
            content=body if declared else chunks(),
            headers={"content-type": content_type, "traceparent": TRACEPARENT},
        )
    assert response.status_code == 413
    assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert response.json()["trace_id"] == "0af7651916cd43dd8448eb211c80319c"
    assert response.headers["x-trace-id"] == response.json()["trace_id"]
    assert "2 MiB" in response.json()["detail"]
    assert "blob store" in response.json()["detail"]


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(("size", "status"), [(2 * MIB, 401), (2 * MIB + 1, 413)])
async def test_the_reference_table_load_is_held_to_the_upload_limit_before_authentication(
    size: int, status: int
) -> None:
    """FR-450's exception, chunked: past the upload limit (not the default) is a 413 with
    no credentials, before authentication; at it, the request reaches authentication."""
    app = create_app(Settings(environment=Environment.LOCAL, version="test", max_upload_body_mib=2))
    body = _json(size)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 64 * 1024):
            yield body[start : start + 64 * 1024]

    async with _client(app) as client:
        response = await client.post(
            "/api/v1/reference-tables/abc/versions",
            content=chunks(),
            headers={"content-type": "application/json"},
        )
    assert response.status_code == status, response.text[:300]
    if status == 413:
        assert "2 MiB" in response.json()["detail"]
        assert "blob" not in response.json()["detail"]


def _bodiless_paths() -> list[str]:
    """The real capped operations that take no request body, with a value per parameter."""
    paths = sorted(
        re.sub(r"\{[^}]+\}", "abc", path)
        for path, item in _document()["paths"].items()
        for method, operation in item.items()
        if method.upper() in BODY_METHODS and "requestBody" not in operation
    )
    assert paths, "no capped operation without a request body: the walk found nothing"
    return paths


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(("size", "status"), [(MIB, 401), (MIB + 1, 413)])
@pytest.mark.parametrize("path", _bodiless_paths())
async def test_the_application_refuses_a_chunked_body_on_each_bodiless_write_route(
    path: str, size: int, status: int
) -> None:
    """A capped operation that takes no body still refuses a chunked one past the default
    limit; no credentials, so a 413 (not a 401) means the refusal came before authentication.
    A body of exactly the limit passes on, to authentication.

    DB-free: the refusal is raised before routing reaches the handler or its dependencies.
    """
    app = create_app(Settings(environment=Environment.LOCAL, version="test"))
    body = _json(size)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 64 * 1024):
            yield body[start : start + 64 * 1024]

    async with _client(app) as client:
        response = await client.post(
            path,
            content=chunks(),
            headers={"content-type": "application/json", "traceparent": TRACEPARENT},
        )
    assert response.status_code == status, response.text[:300]
    if status == 413:
        assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
        assert response.json()["trace_id"] == "0af7651916cd43dd8448eb211c80319c"


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(("size", "status"), [(MIB, 401), (MIB + 1, 413)])
async def test_the_application_replays_a_drained_body_of_exactly_the_limit(
    size: int, status: int
) -> None:
    """A body route on the default limit: a chunked body of exactly the limit is read by the
    middleware, replayed, and parsed, so the request reaches authentication; one byte more
    is a 413 before it."""
    app = create_app(Settings(environment=Environment.LOCAL, version="test"))
    body = _json(size)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 64 * 1024):
            yield body[start : start + 64 * 1024]

    async with _client(app) as client:
        response = await client.post(
            "/api/v1/approval-requests",
            content=chunks(),
            headers={"content-type": "application/json"},
        )
    assert response.status_code == status, response.text[:300]


@pytest.mark.req("FR-450")
def test_the_limit_is_a_typed_setting_defaulting_to_64_mib() -> None:
    assert Settings(environment=Environment.LOCAL, version="test").max_upload_body_mib == 64
    with pytest.raises(ValueError, match="max_upload_body_mib"):
        Settings(environment=Environment.LOCAL, version="test", max_upload_body_mib=0)
