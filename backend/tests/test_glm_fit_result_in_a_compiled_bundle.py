"""A Model stored before `openmp_threads` gives its part of a bundle the same bytes (ADR-2190).

Compile resolves a pinned Model with `to_model(row).model_dump(mode="json")`
(`rating_versions.py`, the model branch of the artifact resolver) and puts the result in the
bundle's `resolved_payloads`, which the bundle serialises with the rest. The bundle's own
payload digest also covers `compiled_at`, so two compiles never share it; what the field could
change is the Model's part, and it must not. The digest below is measured on `main` 5fe3e6c5.
DB-free: the row is built in memory, as compile reads it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

import pytest
from pydantic_core import to_json

from app.db.models import ModelRow
from app.platform.modelling import to_model
from model_schema import GlmSpec, OffsetSpec

pytestmark = pytest.mark.req("FR-115", "NFR-481")

#: The model-schema test's literal: a GLM fit result as `main` 5fe3e6c5 dumps it.
_STORED_FIT_RESULT: dict[str, Any] = json.loads(
    '{"model_type":"glm","converged":true,"iterations":4,"fit_seconds":0.042,'
    '"coefficients":[{"term":"intercept","estimate":-2.4181,"std_error":0.0121,"z":-199.8,'
    '"p_value":0.0,"ci_95":[-2.4418,-2.3944],"relativity":null},'
    '{"term":"area[urban]","estimate":0.48782541783638395,"std_error":0.0184,"z":26.5,'
    '"p_value":0.0,"ci_95":[0.4517,0.5239],"relativity":1.6287}],'
    '"banding_warnings":[],"rows_excluded_at_or_below_attachment":null,'
    '"rows_with_multiple_claims":null,"rows_excluded_above_splice_point":null,'
    '"non_integer_amount_rows":null,"relativities":{},"dispersion":1.0,"deviance":null,'
    '"rows":8000,"covariance_blob":null,"library_versions":{"glum":"3.5.0","polars":"1.44.2"},'
    '"tweedie":null,"offset_model_ref":null,"unseen_level_gaps":null,'
    '"unseen_cell_reports":null,"grouping_unmapped":null}'
)

#: sha256 of `to_json(to_model(row).model_dump(mode="json"))` for the row below, on main 5fe3e6c5.
_PAYLOAD_SHA256_AT_MAIN = "d147dcd440e3b52e1f6635f3fee84a1314b337bd6a026d8ef04d0494c573b502"


def _stored_row() -> ModelRow:
    spec = GlmSpec(
        model_family_slug="motor-frequency",
        dataset_version_id=UUID("00000000-0000-7000-8000-000000000002"),
        response_column="claim_count",
        offset=OffsetSpec(kind="log_column", column="exposure_years"),
        family="poisson",
        link="log",
        factors=(UUID("00000000-0000-7000-8000-000000000003"),),
    )
    return ModelRow(
        id=UUID("00000000-0000-7000-8000-000000000001"),
        workspace_id=UUID("00000000-0000-7000-8000-000000000009"),
        model_family_slug="motor-frequency",
        version=1,
        status="fitted",
        dataset_version_id=spec.dataset_version_id,
        spec=spec.model_dump(mode="json"),
        spec_hash="v12:sha256:" + "0" * 64,
        fit_result=_STORED_FIT_RESULT,
        diagnostics_id=UUID("00000000-0000-7000-8000-000000000004"),
        parent_model_id=None,
        change_reason=None,
        approval_request_id=None,
    )


def test_the_model_part_of_a_bundle_keeps_the_stored_fit_result_bytes() -> None:
    payload = to_model(_stored_row()).model_dump(mode="json")
    assert "openmp_threads" not in payload["fit_result"]
    assert to_json(payload["fit_result"]) == to_json(_STORED_FIT_RESULT)


def test_the_model_part_of_a_bundle_has_the_digest_it_had_on_main() -> None:
    payload = to_model(_stored_row()).model_dump(mode="json")
    digest = hashlib.sha256(to_json(payload)).hexdigest()
    assert digest == _PAYLOAD_SHA256_AT_MAIN, f"measured: {digest}"
