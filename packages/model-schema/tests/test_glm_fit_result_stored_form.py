"""A GLM fit result stored before `openmp_threads` existed keeps its bytes (ADR-2190).

`openmp_threads` is left out of a dump when it is not recorded, so a stored result that is
loaded and serialised again is byte-equal and every digest over it is unchanged. The literal
below is the serialised form of a GLM fit result at `main` 5fe3e6c5, before the field.
"""

from __future__ import annotations

import json

import pytest

from model_schema import GlmFitResult
from model_schema.modelling import FIT_RESULT_ADAPTER

pytestmark = pytest.mark.req("FR-115", "NFR-481")

#: `FIT_RESULT_ADAPTER.dump_json` of a GLM fit result at main 5fe3e6c5. Every field is present,
#: in declaration order, because a dump writes defaults too.
STORED_BEFORE_THE_FIELD = (
    b'{"model_type":"glm","converged":true,"iterations":4,"fit_seconds":0.042,'
    b'"coefficients":[{"term":"intercept","estimate":-2.4181,"std_error":0.0121,"z":-199.8,'
    b'"p_value":0.0,"ci_95":[-2.4418,-2.3944],"relativity":null},'
    b'{"term":"area[urban]","estimate":0.48782541783638395,"std_error":0.0184,"z":26.5,'
    b'"p_value":0.0,"ci_95":[0.4517,0.5239],"relativity":1.6287}],'
    b'"banding_warnings":[],"rows_excluded_at_or_below_attachment":null,'
    b'"rows_with_multiple_claims":null,"rows_excluded_above_splice_point":null,'
    b'"non_integer_amount_rows":null,"relativities":{},"dispersion":1.0,"deviance":null,'
    b'"rows":8000,"covariance_blob":null,"library_versions":{"glum":"3.5.0","polars":"1.44.2"},'
    b'"tweedie":null,"offset_model_ref":null,"unseen_level_gaps":null,'
    b'"unseen_cell_reports":null,"grouping_unmapped":null}'
)


def test_a_result_stored_before_the_field_is_dumped_to_the_same_bytes() -> None:
    loaded = FIT_RESULT_ADAPTER.validate_json(STORED_BEFORE_THE_FIELD)
    assert isinstance(loaded, GlmFitResult)
    assert loaded.openmp_threads is None
    assert FIT_RESULT_ADAPTER.dump_json(loaded) == STORED_BEFORE_THE_FIELD


def test_a_result_stored_before_the_field_gives_the_same_json_dump() -> None:
    """The form compile uses: `model_dump(mode="json")`, then the bundle's own serialiser."""
    loaded = FIT_RESULT_ADAPTER.validate_json(STORED_BEFORE_THE_FIELD)
    dumped = loaded.model_dump(mode="json")
    assert "openmp_threads" not in dumped
    assert dumped == json.loads(STORED_BEFORE_THE_FIELD)
    assert list(dumped) == list(json.loads(STORED_BEFORE_THE_FIELD))


def test_a_recorded_pool_is_dumped_and_read_back() -> None:
    loaded = FIT_RESULT_ADAPTER.validate_json(STORED_BEFORE_THE_FIELD)
    recorded = loaded.model_copy(update={"openmp_threads": 4})
    dumped = recorded.model_dump(mode="json")
    assert dumped["openmp_threads"] == 4
    again = FIT_RESULT_ADAPTER.validate_python(dumped)
    assert isinstance(again, GlmFitResult)
    assert again.openmp_threads == 4
    assert FIT_RESULT_ADAPTER.dump_json(again) == FIT_RESULT_ADAPTER.dump_json(recorded)


def test_a_pool_below_one_thread_is_refused() -> None:
    stored = json.loads(STORED_BEFORE_THE_FIELD)
    with pytest.raises(ValueError, match="openmp_threads"):
        FIT_RESULT_ADAPTER.validate_python({**stored, "openmp_threads": 0})
