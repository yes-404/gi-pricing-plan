"""`06` FR-372 and §4.5: the numbers an audit event carries, and the report a verification gives.

Against a real PostgreSQL, because the claim is about what the store hands back. Two halves:

* **What `record()` writes verifies.** The `before` and `after` of an event are hashed as the
  caller's values and stored as JSONB. Every number written through `record()` must read back
  as the value it was hashed as, so the chain verifies; a number that cannot be stored (a
  non-finite float, a `Decimal`) is refused with `AUDIT_VALUE_NOT_REPRESENTABLE`, naming the
  path and never the value (NFR-499).
* **A verification lists every broken row.** `GET /api/v1/audit/verify` walks the whole span,
  judges each row on its own (after a break it carries on from that row's stored hash), and
  gives each break a class: `number_form` (the row's hash matches when its stored numbers are
  read as a float or `-0.0` again) or `content` (every other break). Both are failures.

The defective chains are seeded at insert time, as `test_audit._seed` seeds them: the login
role holds INSERT only, so a defect is written, not done to a stored row.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from backend.tests.test_api_datasets import _headers
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import AuditEventRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import audit
from model_schema import (
    AuditEventCore,
    JobSource,
    Principal,
    compute_event_hash,
    new_uuid7,
)

_CODE = "AUDIT_VALUE_NOT_REPRESENTABLE"


async def _record(database: Database, workspace_id, principal, after: dict[str, Any]) -> None:
    async with database.unit_of_work() as session:
        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=principal,
            source=JobSource.API,
            action="setting.updated",
            entity_ref="setting:workspace",
            after=after,
        )


async def _rows(database: Database, workspace_id) -> int:
    async with database.session() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(AuditEventRow)
                    .where(AuditEventRow.workspace_id == workspace_id)
                )
            ).scalar_one()
        )


@pytest_asyncio.fixture
async def auditor(workspace_id, principal, grant) -> dict[str, str]:
    await grant("auditor")
    return _headers(principal.id, workspace_id)


# --- what record() writes verifies -----------------------------------------------------------


@pytest.mark.req("FR-372")
@pytest.mark.parametrize(
    "after",
    [
        {"x": 1e20},
        {"x": -0.0},
        {"a": {"b": 1e20}},
        {"l": [1e20, 0.5]},
        {"x": 1e16},
        {"x": -1e20},
        {"x": 1.7976931348623157e308},
    ],
    ids=["1e20", "negative-zero", "nested", "in-a-list", "1e16", "minus-1e20", "largest-finite"],
)
async def test_a_number_the_store_reads_back_as_another_form_still_verifies(
    database: Database, workspace_id, principal, after: dict[str, Any]
) -> None:
    """An integral float of 1e16 or more comes back from JSONB as an int, and `-0.0` as `0.0`.

    The event must verify all the same: the value hashed is the value stored.
    """
    await _record(database, workspace_id, principal, after)
    async with database.session() as session:
        assert await audit.verify_chain(session, workspace_id) == 1


@pytest.mark.req("FR-372")
@pytest.mark.parametrize("value", [1.0, 0.1, 1e-7, 1.5, 5e-324, 1e15, 2.0**53 - 1])
async def test_an_ordinary_float_verifies_as_before(
    database: Database, workspace_id, principal, value: float
) -> None:
    await _record(database, workspace_id, principal, {"x": value})
    async with database.session() as session:
        assert await audit.verify_chain(session, workspace_id) == 1


@pytest.mark.req("FR-372")
@pytest.mark.req("NFR-499")
@pytest.mark.parametrize(
    ("after", "path"),
    [
        ({"x": math.inf}, "after.x"),
        ({"x": -math.inf}, "after.x"),
        ({"x": math.nan}, "after.x"),
        ({"a": {"b": [0.5, math.inf]}}, "after.a.b[1]"),
        ({"x": Decimal("1.5")}, "after.x"),
    ],
    ids=["inf", "minus-inf", "nan", "nested-in-a-list", "decimal"],
)
async def test_a_value_the_store_cannot_hold_is_refused_by_name_and_no_row_is_written(
    database: Database, workspace_id, principal, after: dict[str, Any], path: str
) -> None:
    with pytest.raises(PlatformError) as refused:
        await _record(database, workspace_id, principal, after)
    assert refused.value.code == _CODE
    assert refused.value.status_code == 422
    assert refused.value.location is not None
    assert refused.value.location.field == path
    text = f"{refused.value.title} {refused.value.detail}".lower()
    assert "inf" not in text
    assert "nan" not in text
    assert "1.5" not in text
    assert await _rows(database, workspace_id) == 0


# --- the routes that carry such a number ------------------------------------------------------


@pytest.mark.req("FR-372")
async def test_a_workspace_setting_of_1e20_leaves_the_chain_intact(
    api_client: TestClient, database: Database, workspace_id, principal, grant
) -> None:
    await grant("admin")
    response = api_client.put(
        "/api/v1/settings",
        json={"values": {"modelling.min_exposure_per_parameter": 1e20}},
        headers=_headers(principal.id, workspace_id),
    )
    assert response.status_code == 200, response.text
    async with database.session() as session:
        assert await audit.verify_chain(session, workspace_id) >= 1


_METRIC = {
    "template": "focal_binomial",
    "applicability": {
        "responses": ["conversion"],
        "backends": ["xgboost"],
        "offset_required": False,
        "y_domain": {"min_inclusive": 0.0, "max_inclusive": 1.0},
    },
    "direction": "lower_is_better",
}


def _metric(client: TestClient, headers: dict[str, str], gamma_json: str):
    body = json.dumps({**_METRIC, "slug": f"focal-{new_uuid7().hex[-10:]}"})
    body = body[:-1] + f', "params": {{"gamma": {gamma_json}}}}}'
    return client.post(
        "/api/v1/custom-metrics",
        content=body,
        headers={**headers, "Content-Type": "application/json"},
    )


@pytest.mark.req("FR-372")
async def test_a_custom_metric_with_gamma_1e20_or_negative_zero_leaves_the_chain_intact(
    api_client: TestClient, database: Database, workspace_id, principal, grant
) -> None:
    await grant("analyst")
    headers = _headers(principal.id, workspace_id)
    for gamma in ("1e20", "-0.0"):
        response = _metric(api_client, headers, gamma)
        assert response.status_code == 201, response.text
    async with database.session() as session:
        assert await audit.verify_chain(session, workspace_id) >= 2


# --- a verification lists every broken row ------------------------------------------------------


def _core(workspace_id, principal: Principal, sequence: int, after: dict[str, Any]):
    return AuditEventCore(
        id=new_uuid7(),
        workspace_id=workspace_id,
        at=audit_at(sequence),
        actor=principal,
        source=JobSource.API,
        action="setting.updated",
        entity_ref=f"setting:seed@{sequence}",
        after=after,
    )


def audit_at(sequence: int):
    from datetime import UTC, datetime, timedelta

    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=sequence)


async def _seed(database: Database, workspace_id, principal: Principal, rows: list[tuple]) -> None:
    """A chain of `rows`, each `(kind, hashed_after, stored_after)`.

    `kind` is `ok` (hashed and stored the same), `number_form` (hashed as `hashed_after`, stored
    as `stored_after`: the pre-fix write of a float the store reads back as an int, or of `-0.0`)
    or `content` (hashed as written, stored with another action), or `unreadable` (stored with an
    actor the models refuse). Each row's link names the previous row's STORED hash, as a write
    leaves it.
    """
    prev: str | None = None
    out: list[AuditEventRow] = []
    for sequence, (kind, hashed_after, stored_after) in enumerate(rows, start=1):
        core = _core(workspace_id, principal, sequence, hashed_after)
        event_hash = compute_event_hash(core, prev_event_hash=prev)
        stored = core.model_dump(exclude={"actor"})
        stored["after"] = stored_after
        if kind == "content":
            stored["action"] = "setting.deleted"
        out.append(
            AuditEventRow(
                **stored,
                actor={} if kind == "unreadable" else principal.model_dump(mode="json"),
                prev_event_hash=prev,
                event_hash=event_hash,
                sequence=sequence,
            )
        )
        prev = event_hash
    async with database.unit_of_work() as session:
        session.add_all(out)


def _ok(n: int) -> tuple:
    return ("ok", {"n": n}, {"n": n})


def _verify(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.get("/api/v1/audit/verify", headers=headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.mark.req("FR-372")
async def test_a_break_in_the_middle_is_listed_and_the_rows_after_it_verify(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    await _seed(
        database,
        workspace_id,
        principal,
        [_ok(1), _ok(2), ("content", {"n": 3}, {"n": 3}), _ok(4), _ok(5)],
    )
    body = _verify(api_client, auditor)
    assert body["intact"] is False
    assert body["broken_at_sequence"] == 3
    assert [(b["sequence"], b["kind"]) for b in body["breaks"]] == [(3, "content")]
    assert body["break_count"] == 1
    assert body["breaks_truncated"] is False


@pytest.mark.req("FR-372")
async def test_a_number_form_break_and_a_later_content_break_are_both_listed_each_in_its_class(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    await _seed(
        database,
        workspace_id,
        principal,
        [
            _ok(1),
            ("number_form", {"x": 1e20}, {"x": 1e20}),
            _ok(3),
            ("number_form", {"z": -0.0}, {"z": -0.0}),
            ("content", {"n": 5}, {"n": 5}),
            _ok(6),
        ],
    )
    body = _verify(api_client, auditor)
    assert body["intact"] is False
    assert body["broken_at_sequence"] == 2
    assert [(b["sequence"], b["kind"]) for b in body["breaks"]] == [
        (2, "number_form"),
        (4, "number_form"),
        (5, "content"),
    ]
    assert body["break_count"] == 3


@pytest.mark.req("FR-372")
async def test_a_row_mixing_float_and_int_forms_is_classed_within_the_cap_and_as_content_beyond_it(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    """Reading the pre-fix form back is a set of candidates: a row can hold several big numbers,
    some written as an int and some as a float. Within the cap of candidates per row the row is
    `number_form`; beyond it, `content`. The candidates tried per row are capped."""
    few = {f"f{i}": 1e20 for i in range(2)} | {f"i{i}": 10**20 for i in range(2)}
    many = {f"f{i}": 1e20 for i in range(6)} | {f"i{i}": 10**20 for i in range(6)}
    await _seed(
        database,
        workspace_id,
        principal,
        [_ok(1), ("number_form", few, few), ("number_form", many, many), _ok(4)],
    )
    body = _verify(api_client, auditor)
    assert [(b["sequence"], b["kind"]) for b in body["breaks"]] == [
        (2, "number_form"),
        (3, "content"),
    ]


@pytest.mark.req("FR-372")
async def test_the_list_of_breaks_is_bounded_with_its_count_and_a_truncated_flag(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    rows = [_ok(1)] + [("content", {"n": n}, {"n": n}) for n in range(2, 1003)]
    await _seed(database, workspace_id, principal, rows)
    body = _verify(api_client, auditor)
    assert len(body["breaks"]) == 1000
    assert body["break_count"] == 1001
    assert body["breaks_truncated"] is True
    assert body["breaks"][0]["sequence"] == 2


@pytest.mark.req("FR-372")
async def test_the_cap_searches_ten_candidates_and_reads_eleven_in_one_form_only(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    """2**10 readings is the cap (`READINGS_PER_ROW`): ten candidates are searched, eleven are
    read in the one all-converted form, which a row mixing the two forms does not match."""
    ten = {f"f{i}": 1e20 for i in range(5)} | {f"i{i}": 10**20 for i in range(5)}
    eleven = {f"f{i}": 1e20 for i in range(6)} | {f"i{i}": 10**20 for i in range(5)}
    await _seed(
        database,
        workspace_id,
        principal,
        [_ok(1), ("number_form", ten, ten), ("number_form", eleven, eleven), _ok(4)],
    )
    body = _verify(api_client, auditor)
    assert [(b["sequence"], b["kind"]) for b in body["breaks"]] == [
        (2, "number_form"),
        (3, "content"),
    ]


@pytest.mark.req("FR-372")
async def test_a_stored_big_int_no_float_holds_is_a_content_break(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    """A row hashed with 1e20 and stored as 10**20 + 1: no float is 10**20 + 1, so the stored
    number was never the float, and the break is `content`."""
    await _seed(
        database,
        workspace_id,
        principal,
        [_ok(1), ("number_form", {"x": 1e20}, {"x": 10**20 + 1}), _ok(3)],
    )
    body = _verify(api_client, auditor)
    assert [(b["sequence"], b["kind"]) for b in body["breaks"]] == [(2, "content")]


@pytest.mark.req("FR-372")
async def test_a_stored_row_the_models_refuse_after_a_break_is_listed_and_the_first_break_kept(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    await _seed(
        database,
        workspace_id,
        principal,
        [
            _ok(1),
            ("content", {"n": 2}, {"n": 2}),
            _ok(3),
            ("unreadable", {"n": 4}, {"n": 4}),
            _ok(5),
        ],
    )
    body = _verify(api_client, auditor)
    assert body["broken_at_sequence"] == 2
    assert [(b["sequence"], b["kind"]) for b in body["breaks"]] == [(2, "content"), (4, "content")]
    assert body["breaks"][1]["reason"] == "stored row does not validate"
    assert (body["first_sequence"], body["last_sequence"], body["events_checked"]) == (1, 1, 1)


@pytest.mark.req("FR-372")
async def test_a_range_lists_the_breaks_inside_it_only(
    api_client: TestClient, database: Database, workspace_id, principal, auditor
) -> None:
    """Rows 1..8 at 00:01..00:08; content breaks at 3, 5 and 7; the range 00:02..00:06 holds
    rows 2..6, so it lists 3 and 5 and not 7."""
    rows = [_ok(n) if n not in (3, 5, 7) else ("content", {"n": n}, {"n": n}) for n in range(1, 9)]
    await _seed(database, workspace_id, principal, rows)
    response = api_client.get(
        "/api/v1/audit/verify",
        params={"from": "2026-01-01T00:02:00Z", "to": "2026-01-01T00:06:00Z"},
        headers=auditor,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["whole_chain"] is False
    assert body["first_sequence"] == 2
    assert [b["sequence"] for b in body["breaks"]] == [3, 5]
    assert body["break_count"] == 2
    assert (body["last_sequence"], body["events_checked"]) == (2, 1)


# --- a seeded corpus: every number through record() verifies, and the threshold is measured ----

_SEED = 20261214


def _corpus() -> list[Any]:
    """The same values every run (`random.Random(_SEED)`): boundaries, 1e15..1e17 densely, every
    float next to 1e16, a spread of exponents, their negatives, big ints, strings, nesting."""
    import random

    rng = random.Random(_SEED)
    floats = [
        0.0,
        -0.0,
        5e-324,
        2.2250738585072014e-308,
        1.7976931348623157e308,
        2.0**53 - 1,
        2.0**53,
        2.0**53 + 2,
        1e15,
        1e16,
        1e17,
        0.1,
        1.5,
        1e-7,
    ]
    floats += [10 ** rng.uniform(15, 17) for _ in range(2000)]
    below = above = 1e16
    for _ in range(64):
        below, above = math.nextafter(below, 0.0), math.nextafter(above, math.inf)
        floats += [below, above]
    floats += [rng.uniform(-1, 1) * 10 ** rng.randint(-300, 300) for _ in range(500)]
    floats += [-x for x in floats]
    ints = [2**63 - 1, 2**63, 2**64, 10**30]
    ints += [-i for i in ints]
    values: list[Any] = [*floats, *ints, "unicode é", "1e20", "-0.0", True, False, None]
    values += [{"a": {"b": {"c": {"d": v}}}} for v in (1e20, -0.0, 0.5, 10**20)]
    values += [[1e20, 0.5, [-0.0, 3]], [1e15, "x"]]
    return values


def _changes_form(value: Any) -> bool:
    """Whether a value, written unchanged, is handed back by the store in another form."""
    if isinstance(value, float):
        return (value == 0.0 and math.copysign(1.0, value) < 0) or abs(value) >= 1e16
    if isinstance(value, dict):
        return any(_changes_form(v) for v in value.values())
    if isinstance(value, list):
        return any(_changes_form(v) for v in value)
    return False


@pytest.mark.req("FR-372")
async def test_a_seeded_corpus_written_through_record_verifies_whole(
    database: Database, principal
) -> None:
    values = _corpus()
    workspace = new_uuid7()
    async with database.unit_of_work() as session:
        for value in values:
            await audit.record(
                session,
                workspace_id=workspace,
                actor=principal,
                source=JobSource.API,
                action="setting.updated",
                entity_ref="setting:corpus",
                after={"v": value},
            )
    async with database.session() as session:
        scan = await audit.verify_scan(session, workspace)
    assert scan.breaks == []
    assert scan.span.events_checked == len(values)


@pytest.mark.req("FR-372")
async def test_the_same_corpus_written_unchanged_breaks_exactly_the_predicted_rows(
    database: Database, principal
) -> None:
    """The threshold is measured, not assumed: written as given (the form before 2026-12-14),
    exactly the values `_changes_form` names fail to verify, and each is classed `number_form`.
    The corpus is seeded in chunks of 900 rows, one workspace each, so every break of a chunk is
    listed and classed (at most `BREAKS_LISTED` are)."""
    values = _corpus()
    total = 0
    for start in range(0, len(values), 900):
        chunk = values[start : start + 900]
        workspace = new_uuid7()
        await _seed(database, workspace, principal, [("ok", {"v": v}, {"v": v}) for v in chunk])
        async with database.session() as session:
            scan = await audit.verify_scan(session, workspace)
        predicted = {i for i, v in enumerate(chunk, start=1) if _changes_form(v)}
        assert scan.break_count == len(predicted)
        assert {b.sequence for b in scan.breaks} == predicted
        assert {b.kind for b in scan.breaks} <= {"number_form"}
        total += len(predicted)
    assert total > audit.BREAKS_LISTED
