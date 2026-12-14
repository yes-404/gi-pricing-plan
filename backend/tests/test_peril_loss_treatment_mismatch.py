"""ADR-2179: a reconciliation request refuses a peril whose `large_loss` does not state its
models' own loss treatment, with `409 LOSS_TREATMENT_MISMATCH`, naming the peril, the model and
the field and never a value. No database: the resolved models are stand-ins holding a spec.
"""

from __future__ import annotations

import ast
import inspect
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

import app.platform.perils as perils_module
from app.errors import PlatformError
from app.platform.perils import _refuse_loss_treatment_mismatch
from model_schema import LargeLossKind, LargeLossTreatment, PerilComponent, PerilStructure
from model_schema.perils import PerilMethod
from model_schema.refs import ArtifactRef

EVIDENCE = {"sha256": "b" * 64, "bytes": 10, "media_type": "application/json"}
SEVERITY = "model:sev-capped@1"
FREQUENCY = "model:freq-model@1"


def _structure(large_loss: LargeLossTreatment) -> PerilStructure:
    return PerilStructure.model_validate(
        PerilStructure(
            id="00000000-0000-7000-8000-000000000001",
            slug="probe-perils",
            version=1,
            perils=(
                PerilComponent(
                    peril="AD",
                    method=PerilMethod.FREQUENCY_SEVERITY,
                    frequency_model=ArtifactRef.model_validate(FREQUENCY),
                    severity_model=ArtifactRef.model_validate(SEVERITY),
                    large_loss=large_loss,
                ),
            ),
            created_at="2026-11-22T12:00:00Z",
        ).model_dump(mode="json")
    )


def _rows(severity_treatment: dict[str, Any] | None) -> dict[str, Any]:
    spec: dict[str, Any] = {}
    if severity_treatment is not None:
        spec["loss_treatment"] = severity_treatment
    return {FREQUENCY: SimpleNamespace(spec={}), SEVERITY: SimpleNamespace(spec=spec)}


def _capped(cap: int, loading: str) -> LargeLossTreatment:
    return LargeLossTreatment(
        kind=LargeLossKind.CAPPED,
        cap_minor=cap,
        restoration_loading=Decimal(loading),
        evidence_blob=EVIDENCE,  # type: ignore[arg-type]
    )


def _model_capped(cap: int = 10000, loading: float = 1.15) -> dict[str, Any]:
    return {
        "kind": "capped",
        "cap_minor": cap,
        "restoration_loading": loading,
        "evidence_blob": EVIDENCE,
    }


@pytest.mark.req("FR-189")
def test_a_structure_that_states_the_models_treatment_is_accepted() -> None:
    _refuse_loss_treatment_mismatch(
        _structure(_capped(10000, "1.150")), _rows(_model_capped()),
        exposure_column=None,
    )


@pytest.mark.req("FR-189")
def test_a_none_structure_over_a_treated_model_is_a_409_mismatch() -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _structure(LargeLossTreatment(kind=LargeLossKind.NONE)), _rows(_model_capped()),
            exposure_column=None,
        )
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    assert refused.value.status_code == 409
    assert "'AD'" in (refused.value.detail or "")
    assert SEVERITY in (refused.value.detail or "")


@pytest.mark.req("FR-189")
def test_another_loading_is_a_409_mismatch_naming_the_field_and_no_value() -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _structure(_capped(10000, "1.40")), _rows(_model_capped()),
            exposure_column=None,
        )
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    detail = refused.value.detail or ""
    assert "restoration_loading" in detail
    assert "1.40" not in detail
    assert "1.15" not in detail


@pytest.mark.req("FR-189")
def test_a_capped_structure_over_untreated_models_is_a_409_mismatch() -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _structure(_capped(10000, "1.15")), _rows(None),
            exposure_column=None,
        )
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"


@pytest.mark.req("FR-189")
def test_a_reconciliation_request_runs_the_check_after_it_resolves_the_models() -> None:
    """The check is wired into `request_reconciliation`, after `_resolve_models` (a source
    check: the request needs a session, which the database tests below drive)."""
    tree = ast.parse(inspect.getsource(perils_module))
    request = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "request_reconciliation"
    )
    lines = {
        n.func.id: n.lineno
        for n in ast.walk(request)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert lines["_resolve_models"] < lines["_refuse_loss_treatment_mismatch"]


# -- NFR-499: a value in a stored treatment, or in a foreign exception, reaches no detail --------

SENTINEL = "SENTINEL-quote-input-4c91a7d2"


def _rows_with_a_malformed_treatment() -> dict[str, Any]:
    """A stored treatment whose cap is a string carrying a value: it cannot validate."""
    bad = {"kind": "capped", "cap_minor": SENTINEL, "restoration_loading": 1.15}
    return _rows(bad)


@pytest.mark.req("NFR-499")
def test_a_malformed_stored_treatment_is_a_409_whose_detail_carries_no_value() -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _structure(_capped(10000, "1.15")), _rows_with_a_malformed_treatment(),
            exposure_column=None,
        )
    assert refused.value.status_code == 409
    assert refused.value.code == "BUNDLE_COMPILE_FAILED"
    assert SENTINEL not in (refused.value.detail or "")
    assert SENTINEL not in str(refused.value)


@pytest.mark.req("NFR-499")
def test_an_exception_that_is_not_a_coded_refusal_is_not_made_a_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def foreign(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(SENTINEL)

    monkeypatch.setattr(perils_module, "check_loss_treatment_route", foreign)
    raised: BaseException | None = None
    try:
        _refuse_loss_treatment_mismatch(
            _structure(_capped(10000, "1.15")), _rows(None),
            exposure_column=None,
        )
    except Exception as exc:  # the kind of exception is what is asserted
        raised = exc
    assert isinstance(raised, RuntimeError)
    assert not isinstance(raised, PlatformError)


def _app_refusing(rows: dict[str, Any]) -> Any:
    from fastapi import FastAPI

    from app.errors import install_error_handlers

    app = FastAPI()
    install_error_handlers(app)

    @app.post("/probe")
    def probe() -> dict[str, str]:
        _refuse_loss_treatment_mismatch(
            _structure(_capped(10000, "1.15")), rows,
            exposure_column=None,
        )
        return {"ok": "yes"}

    return app


@pytest.mark.req("NFR-499")
def test_the_response_body_of_a_refused_reconciliation_carries_no_value() -> None:
    from fastapi.testclient import TestClient

    client = TestClient(_app_refusing(_rows_with_a_malformed_treatment()))
    response = client.post("/probe")
    assert response.status_code == 409
    assert "BUNDLE_COMPILE_FAILED" in response.text
    assert SENTINEL not in response.text


@pytest.mark.req("NFR-499")
def test_the_response_body_of_a_mismatch_names_the_field_and_carries_no_value() -> None:
    from fastapi.testclient import TestClient

    client = TestClient(_app_refusing(_rows(_model_capped(cap=20000, loading=1.4))))
    response = client.post("/probe")
    assert response.status_code == 409
    assert "LOSS_TREATMENT_MISMATCH" in response.text
    assert "cap_minor" in response.text
    for shown in ("20000", "1.4", "10000", "1.15"):
        assert shown not in response.text




# -- A separate_model peril at reconciliation (FR-189 dated line (f)) ------------------------

EXCESS = "model:excess-model@1"
ATTACH = 100000
EXPOSURE = "exposure_years"


def _separate_structure() -> PerilStructure:
    """`AD` priced `separate_model`: the severity stopped at the attachment, the layer above it
    priced by `EXCESS`."""
    return PerilStructure.model_validate(
        PerilStructure(
            id="00000000-0000-7000-8000-000000000002",
            slug="probe-perils",
            version=1,
            perils=(
                PerilComponent(
                    peril="AD",
                    method=PerilMethod.FREQUENCY_SEVERITY,
                    frequency_model=ArtifactRef.model_validate(FREQUENCY),
                    severity_model=ArtifactRef.model_validate(SEVERITY),
                    large_loss=LargeLossTreatment(
                        kind=LargeLossKind.SEPARATE_MODEL,
                        excess_model=ArtifactRef.model_validate(EXCESS),
                        attachment_minor=ATTACH,
                        evidence_blob=EVIDENCE,  # type: ignore[arg-type]
                    ),
                ),
            ),
            created_at="2026-11-22T12:00:00Z",
        ).model_dump(mode="json")
    )


def _separate_rows(frequency_offset: dict[str, Any]) -> dict[str, Any]:
    return {
        FREQUENCY: SimpleNamespace(spec={"response": "claim_count", "offset": frequency_offset}),
        SEVERITY: SimpleNamespace(spec={
            "response": "claim_severity",
            "loss_treatment": {
                "kind": "capped", "cap_minor": ATTACH, "restoration_loading": 1.1,
                "evidence_blob": EVIDENCE,
            },
        }),
        EXCESS: SimpleNamespace(spec={
            "response": "burning_cost",
            "weight": {"kind": "column", "column": EXPOSURE},
            "offset": {"kind": "none"},
            "loss_treatment": {
                "kind": "excess", "attachment_minor": ATTACH, "evidence_blob": EVIDENCE,
            },
        }),
    }


@pytest.mark.req("FR-189")
def test_a_separate_model_peril_whose_columns_agree_is_accepted() -> None:
    _refuse_loss_treatment_mismatch(
        _separate_structure(), _separate_rows({"kind": "log_column", "column": EXPOSURE}),
        exposure_column=EXPOSURE,
    )


@pytest.mark.req("FR-189")
@pytest.mark.parametrize(
    "offset", [{"kind": "column", "column": EXPOSURE}, {"kind": "none"}], ids=["column", "none"]
)
def test_a_separate_model_frequency_without_a_log_column_offset_is_a_409_naming_the_offset(
    offset: dict[str, Any],
) -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _separate_structure(), _separate_rows(offset), exposure_column=EXPOSURE
        )
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    assert refused.value.status_code == 409
    assert FREQUENCY in (refused.value.detail or "")
    assert "(offset differs)" in (refused.value.detail or "")


@pytest.mark.req("FR-189")
def test_an_excess_weight_other_than_the_requests_column_is_answered_before_the_offset() -> None:
    """A structure that breaks two rules is answered by the first the guard reads. The excess
    model is weighted by `exposure_years`, the request divides by `claim_count`, and the frequency
    model declares no offset: the excess block is read before dated line (f), so the excess
    model's weight answers, not the frequency model's offset."""
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _separate_structure(), _separate_rows({"kind": "none"}), exposure_column="claim_count"
        )
    detail = refused.value.detail or ""
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    assert EXCESS in detail
    assert "(weight differs)" in detail
    assert FREQUENCY not in detail


@pytest.mark.req("FR-189")
def test_a_missing_frequency_offset_is_answered_before_the_excess_weight_against_it() -> None:
    """Dated line (f) reads the frequency model's offset before it compares the excess weight
    with the column that offset names. A frequency model with no offset breaks both, since it
    names no column for the excess weight to equal: the offset answers, naming the frequency
    model, at a reconciliation whose column is the excess model's weight."""
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _separate_structure(), _separate_rows({"kind": "none"}), exposure_column=EXPOSURE
        )
    detail = refused.value.detail or ""
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    assert FREQUENCY in detail
    assert "(offset differs)" in detail
    assert "(weight differs)" not in detail
