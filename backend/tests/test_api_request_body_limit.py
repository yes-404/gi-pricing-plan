"""FR-450: every body route outside the uploads is capped at the default limit (1 MiB).

DB-free, through the real application: with no credentials, a 413 (not a 401) shows the cap
ran before authentication, and a body of exactly the limit reaches the 401, which
authentication answers before any database access.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from app.api.body_limit import MIB
from app.config import Environment, Settings
from app.main import create_app

CHUNK = 64 * 1024
TRACEPARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"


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


#: Real JSON routes, one or more on each body method.
_REAL_JSON_ROUTES = (
    ("POST", "/api/v1/models"),
    ("POST", "/api/v1/score"),
    ("PUT", "/api/v1/settings"),
    ("PATCH", "/api/v1/environments/abc"),
)


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(("method", "path"), _REAL_JSON_ROUTES)
@pytest.mark.parametrize(("size", "status"), [(MIB, 401), (MIB + 1, 413)])
@pytest.mark.parametrize("declared", [True, False])
async def test_the_application_caps_each_json_body_route_before_authentication(
    method: str, path: str, size: int, status: int, declared: bool
) -> None:
    """The wiring at the default setting (1 MiB): exactly the limit passes to authentication."""
    app = create_app(Settings(environment=Environment.LOCAL, version="test"))
    body = _json(size)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.request(
            method,
            path,
            content=body if declared else _chunked(body),
            headers={"content-type": "application/json", "traceparent": TRACEPARENT},
        )
    assert response.status_code == status, response.text
    if status == 413:
        problem = response.json()
        assert problem["code"] == "PAYLOAD_TOO_LARGE"
        assert problem["trace_id"] == "0af7651916cd43dd8448eb211c80319c"
        assert "1 MiB" in problem["detail"]
        assert "blob" not in problem["detail"]


@pytest.mark.req("FR-450")
def test_the_default_limit_is_a_typed_setting_of_1_mib_at_most_64() -> None:
    assert Settings(environment=Environment.LOCAL, version="test").max_request_body_mib == 1
    for refused in (0, 65):
        with pytest.raises(
            ValueError, match=r"max_request_body_mib\n\s+Input should be (greater|less) than"
        ):
            Settings(environment=Environment.LOCAL, version="test", max_request_body_mib=refused)


@pytest.mark.req("FR-450")
@pytest.mark.parametrize(
    ("size", "status"), [(MIB + 1, 401), (2 * MIB, 401), (2 * MIB + 1, 413)]
)
@pytest.mark.parametrize("declared", [True, False])
async def test_a_reference_table_version_load_is_held_to_the_upload_limit(
    size: int, status: int, declared: bool
) -> None:
    """FR-450's named exception: past the default limit it passes to authentication, and it
    is refused only past the upload limit (set to 2 MiB here so the boundary is cheap)."""
    app = create_app(Settings(environment=Environment.LOCAL, version="test", max_upload_body_mib=2))
    body = _json(size)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.post(
            "/api/v1/reference-tables/postcode-sector/versions",
            content=body if declared else _chunked(body),
            headers={"content-type": "application/json"},
        )
    assert response.status_code == status, response.text
    if status == 413:
        assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
        assert "2 MiB" in response.json()["detail"]
        assert "blob" not in response.json()["detail"]
