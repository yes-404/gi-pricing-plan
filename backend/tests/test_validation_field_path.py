"""A 422 names the failing field but never a dictionary key the sender chose (NFR-499, FR-403).

`_handle_validation_error` used to join the pydantic location into `FieldError.field`, so a
data-dictionary column called `Jane Smith DOB 1985-03-04` came back in the response (and from
there into a client's logs and a browser's error banner). The handler is exercised on a small
app of its own, so no database is needed.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from app.errors import install_error_handlers

_MARKER = "Jane Smith DOB 1985-03-04"


class _Column(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str


class _Dictionary(BaseModel):
    data_dictionary: dict[str, _Column]


class _Edit(BaseModel):
    relativity: int


class _Edits(BaseModel):
    edits: list[_Edit]


def _client() -> TestClient:
    app = FastAPI()
    install_error_handlers(app)

    @app.put("/dictionary")
    def put_dictionary(body: _Dictionary) -> dict[str, bool]:
        return {"ok": True}

    @app.put("/edits")
    def put_edits(body: _Edits) -> dict[str, bool]:
        return {"ok": True}

    @app.get("/page")
    def get_page(limit: int = 10) -> dict[str, int]:
        return {"limit": limit}

    return TestClient(app)


def _fields(response_json: dict[str, object]) -> list[str]:
    return [error["field"] for error in response_json["errors"]]  # type: ignore[index, attr-defined]


@pytest.mark.req("NFR-499")
def test_a_422_does_not_echo_a_dictionary_key_the_sender_chose() -> None:
    response = _client().put(
        "/dictionary", json={"data_dictionary": {_MARKER: {"descriptoin": "x"}}}
    )
    assert response.status_code == 422
    assert _MARKER not in response.text
    assert sorted(_fields(response.json())) == [
        "data_dictionary.<key>.<key>",
        "data_dictionary.<key>.description",
    ]


@pytest.mark.req("FR-403")
def test_a_422_keeps_the_dotted_list_index_the_rate_table_editor_parses() -> None:
    response = _client().put("/edits", json={"edits": [{"relativity": "not-a-number"}]})
    assert response.status_code == 422
    assert _fields(response.json()) == ["edits.0.relativity"]


@pytest.mark.req("FR-403")
def test_a_422_keeps_the_name_of_a_failing_query_parameter() -> None:
    response = _client().get("/page", params={"limit": "many"})
    assert response.status_code == 422
    assert _fields(response.json()) == ["limit"]
