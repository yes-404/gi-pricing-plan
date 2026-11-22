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
    _refuse_loss_treatment_mismatch(_structure(_capped(10000, "1.150")), _rows(_model_capped()))


@pytest.mark.req("FR-189")
def test_a_none_structure_over_a_treated_model_is_a_409_mismatch() -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(
            _structure(LargeLossTreatment(kind=LargeLossKind.NONE)), _rows(_model_capped())
        )
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    assert refused.value.status_code == 409
    assert "'AD'" in (refused.value.detail or "")
    assert SEVERITY in (refused.value.detail or "")


@pytest.mark.req("FR-189")
def test_another_loading_is_a_409_mismatch_naming_the_field_and_no_value() -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(_structure(_capped(10000, "1.40")), _rows(_model_capped()))
    assert refused.value.code == "LOSS_TREATMENT_MISMATCH"
    detail = refused.value.detail or ""
    assert "restoration_loading" in detail
    assert "1.40" not in detail
    assert "1.15" not in detail


@pytest.mark.req("FR-189")
def test_a_capped_structure_over_untreated_models_is_a_409_mismatch() -> None:
    with pytest.raises(PlatformError) as refused:
        _refuse_loss_treatment_mismatch(_structure(_capped(10000, "1.15")), _rows(None))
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
