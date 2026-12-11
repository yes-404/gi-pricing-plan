"""A workbook upload is bounded where the routes read it (FR-2188).

The DB-free file `test_xlsx_bounded_read.py` holds the rules on the public reader. These hold
that the preview route and the rate-table import route reach the bound: an honest workbook is
read, an expansion bomb is refused 413 and a full reader pool is refused 503 with Retry-After.
"""

from __future__ import annotations

import hashlib

import pytest
import pytest_asyncio
from backend.tests.test_api_rate_tables import _seeded_table
from backend.tests.test_xlsx_bounded_read import _bomb, _small_workbook
from fastapi.testclient import TestClient

from app.api.deps import DEV_PRINCIPAL_HEADER
from app.config import load_settings
from model_schema import new_uuid7

MIB = 1024 * 1024


def _headers(principal_id, workspace_id) -> dict[str, str]:
    return {DEV_PRINCIPAL_HEADER: str(principal_id), "Workspace-Id": str(workspace_id)}


@pytest_asyncio.fixture
async def analyst(workspace_id, principal, grant) -> dict[str, str]:
    await grant("analyst")
    return _headers(principal.id, workspace_id)


@pytest_asyncio.fixture
async def actuary(workspace_id, principal, grant) -> dict[str, str]:
    await grant("analyst")
    return _headers(principal.id, workspace_id)


_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _source(client: TestClient, headers: dict[str, str]) -> str:
    created = client.post(
        "/api/v1/sources",
        json={"slug": f"src-{new_uuid7().hex[-8:]}", "kind": "upload"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _preview(client: TestClient, headers: dict[str, str], source: str, body: bytes):
    return client.post(
        f"/api/v1/sources/{source}/preview",
        files={"file": ("book.xlsx", body, _XLSX)},
        headers=headers,
    )


@pytest.mark.req("FR-2188")
def test_the_preview_route_reads_an_honest_workbook_through_the_bound(
    api_client: TestClient, analyst: dict[str, str]
) -> None:
    source = _source(api_client, analyst)
    response = _preview(api_client, analyst, source, _small_workbook())
    assert response.status_code == 200, response.text
    assert [c["name"] for c in response.json()["columns"]] == ["a", "b"]


@pytest.mark.req("FR-2188")
def test_the_preview_route_refuses_an_expansion_bomb_with_413(
    api_client: TestClient, analyst: dict[str, str]
) -> None:
    over = (
        getattr(load_settings(), "upload_xlsx_max_expanded_mib", 128) + 1
    )  # one MiB past the shipped limit
    source = _source(api_client, analyst)
    response = _preview(api_client, analyst, source, _bomb(over * MIB))
    assert response.status_code == 413, response.text
    assert response.json()["code"] == "REJECT_RATE_EXCEEDED"


@pytest.mark.req("FR-2188")
def test_the_preview_route_answers_503_with_retry_after_when_the_pool_is_full(
    api_client: TestClient, analyst: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.data import xlsx_bound

    monkeypatch.setattr(xlsx_bound, "MAX_IN_FLIGHT", 0)
    source = _source(api_client, analyst)
    response = _preview(api_client, analyst, source, _small_workbook())
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "UPLOAD_READ_BUSY"
    assert response.headers["Retry-After"]


@pytest.mark.req("FR-2188")
def test_the_rate_table_import_reads_its_own_export_through_the_bound(
    api_client: TestClient, workspace_id, actuary: dict[str, str]
) -> None:
    slug, _ = _seeded_table(api_client, workspace_id, actuary)
    exported = api_client.get(f"/api/v1/rate-tables/{slug}@1/export/xlsx", headers=actuary)
    assert exported.status_code == 200, exported.text
    response = api_client.post(
        f"/api/v1/rate-tables/{slug}@1/import",
        files={"file": ("table.xlsx", exported.content, _XLSX)},
        headers=actuary,
    )
    assert response.status_code == 200, response.text
    assert response.json()["diff"]["changed_cells"] == 0


@pytest.mark.req("FR-2188")
def test_the_rate_table_import_refuses_an_expansion_bomb_and_creates_nothing(
    api_client: TestClient, workspace_id, actuary: dict[str, str]
) -> None:
    slug, _ = _seeded_table(api_client, workspace_id, actuary)
    files = {"file": ("table.xlsx", _bomb(33 * MIB), _XLSX)}  # one MiB past the 32 MiB constant
    for data in ({}, {"confirm": "true"}):
        response = api_client.post(
            f"/api/v1/rate-tables/{slug}@1/import", files=files, data=data, headers=actuary
        )
        assert response.status_code == 413, response.text
        assert response.json()["code"] == "REJECT_RATE_EXCEEDED"
    second = api_client.get(f"/api/v1/rate-tables/{slug}@2", headers=actuary)
    assert second.status_code == 404


@pytest.mark.req("FR-2188")
def test_the_import_routes_record_the_digest_of_the_received_workbook(
    api_client: TestClient, workspace_id, actuary: dict[str, str]
) -> None:
    slug, _ = _seeded_table(api_client, workspace_id, actuary)
    exported = api_client.get(f"/api/v1/rate-tables/{slug}@1/export/xlsx", headers=actuary)
    assert exported.status_code == 200, exported.text
    digest = hashlib.sha256(exported.content).hexdigest()
    files = {"file": ("table.xlsx", exported.content, _XLSX)}
    preview = api_client.post(f"/api/v1/rate-tables/{slug}@1/import", files=files, headers=actuary)
    assert preview.status_code == 200, preview.text
    assert preview.json()["created_by_import"]["content_sha256"] == digest
    created = api_client.post(
        f"/api/v1/rate-tables/{slug}@1/import",
        files=files,
        data={"confirm": "true"},
        headers=actuary,
    )
    assert created.status_code == 201, created.text
    assert created.json()["created_by_import"]["content_sha256"] == digest


@pytest.mark.req("FR-2188")
def test_the_preview_route_applies_the_limit_of_the_apps_own_settings(
    api_client: TestClient, analyst: dict[str, str]
) -> None:
    settings = api_client.app.state.settings
    api_client.app.state.settings = settings.model_copy(update={"upload_xlsx_max_expanded_mib": 1})
    try:
        source = _source(api_client, analyst)
        response = _preview(api_client, analyst, source, _bomb(2 * MIB))
    finally:
        api_client.app.state.settings = settings
    assert response.status_code == 413, response.text
    assert response.json()["code"] == "REJECT_RATE_EXCEEDED"
