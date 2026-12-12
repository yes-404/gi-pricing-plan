"""A model row's stored spec and fit result, read through the one stored-payload helper (FR-240).

A row whose spec or fit result no longer validates answers `STORED_ARTIFACT_PAYLOAD_INVALID`,
naming the model and never a stored value (NFR-499).
"""

from __future__ import annotations

from typing import Any, Protocol

from model_schema.modelling import FIT_RESULT_ADAPTER, MODEL_SPEC_ADAPTER, FitResult, ModelSpec
from pricing_core.rating.stored_payload import validated


class _StoredModel(Protocol):
    model_family_slug: str
    version: int
    spec: Any
    fit_result: Any


def _ref(row: _StoredModel) -> str:
    return f"model:{row.model_family_slug}@{row.version}"


def model_spec_of(row: _StoredModel) -> ModelSpec:
    return validated(MODEL_SPEC_ADAPTER, row.spec, artifact=_ref(row), name="a model spec")


def fit_result_of(row: _StoredModel) -> FitResult:
    return validated(FIT_RESULT_ADAPTER, row.fit_result, artifact=_ref(row), name="a fit result")
