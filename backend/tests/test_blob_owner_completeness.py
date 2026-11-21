"""FR-420, #1901 — the owner list is complete against the published schema.

`BLOB_OWNERS` names the places a blob digest is held, and the collector's function reads exactly
that list. A new blob field in `model_schema` that nobody listed is a place the function would not
read, so this test walks every model in `model_schema`, finds each field that is typed `BlobRef` or
is named like a digest (`*_blob`, `*_blob_sha256`, `sha256`), and requires it to be either mapped to
an owner in `BLOB_OWNERS` or listed in `NOT_AN_OWNER` with its reason. A field in neither fails
here, by name, on the day it is added.

It reads the schema's fields. It does not read raw SQL or a JSON path built from a string: those
are read by hand at review (FR-420). The column-level twin is `test_blob_owner_registry.py`, which
does the same over the ORM's columns.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re
import typing

import pytest
from pydantic import BaseModel

import model_schema
from app.platform.blobs import BLOB_OWNERS
from model_schema.refs import BlobRef

_DIGEST_NAME = re.compile(r"(^|_)(blob|sha256)(_|$)")

#: `module.Class.field` -> the `BLOB_OWNERS` name that holds it. A copy of a digest kept in a JSON
#: document is mapped to the owner of the scalar written from the same object.
OWNED: dict[str, str] = {
    "datasets.DatasetTable.blob": "dataset_versions.tables[*].blob",
    "diagnostics.GlmDiagnostics.leverage_blob": "diagnostics.payload.glm.leverage_blob",
    "diagnostics.GlmDiagnostics.residual_blob": "diagnostics.payload.glm.residual_blob",
    "dislocation.DislocationRun.largest_movers_blob": "dislocation_runs.movers_blob_sha256",
    "modelling.GbmFitResult.booster_blob": "models.fit_result.booster_blob",
    "modelling.GlmFitResult.covariance_blob": "models.fit_result.covariance_blob",
    "modelling.LossTreatment.evidence_blob": "models.spec.loss_treatment.evidence_blob",
    "perils.LargeLossTreatment.evidence_blob": (
        "peril_structures.perils[*].large_loss.evidence_blob"
    ),
    "rating.BundleMetadata.blob_sha256": "rating_versions.bundle.blob_sha256",
    "rating.RateTableVersion.cells": "rate_table_versions.cells",
    "rating.RatingVersionEvidence.structural_diff_blob": (
        "rating_versions.evidence.structural_diff_blob"
    ),
    "regression.RegressionRun.cases_blob": "regression_runs.cases_blob_sha256",
    "transparency.GlmApproximation.relativity_table_blob": (
        "transparency_artifacts.payload.glm_approximation.relativity_table_blob"
    ),
    "transparency.ShapSummary.dependence_blob": (
        "transparency_artifacts.payload.shap_summary.dependence_blob"
    ),
}

#: `module.Class.field` -> why a digest-named field is not an owner. Reasoned, never silent.
NOT_AN_OWNER: dict[str, str] = {
    "refs.BlobRef.sha256": "the reference type's own digest field: it is the value an owner holds",
    "rating.ImportVerdict.content_sha256": (
        "the hash of an imported file's content, reported in a verdict; it names no `blobs` row"
    ),
    "transparency.EbmShapeFunctions.terms_blob": (
        "inline JSON text (the shape functions), not a digest"
    ),
}


def _mentions_blob_ref(annotation: object) -> bool:
    if annotation is BlobRef:
        return True
    return any(_mentions_blob_ref(arg) for arg in typing.get_args(annotation))


def _fields() -> dict[str, str]:
    """`{module.Class.field: annotation text}` for every blob-looking field in `model_schema`."""
    found: dict[str, str] = {}
    modules = [
        importlib.import_module(info.name)
        for info in pkgutil.iter_modules(model_schema.__path__, "model_schema.")
    ]
    for module in modules:
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if not (issubclass(cls, BaseModel) and cls.__module__ == module.__name__):
                continue
            for name, field in cls.model_fields.items():
                if _mentions_blob_ref(field.annotation) or _DIGEST_NAME.search(name):
                    key = f"{module.__name__.rsplit('.', 1)[-1]}.{cls.__name__}.{name}"
                    found[key] = str(field.annotation)
    return found


@pytest.mark.req("FR-420")
def test_every_blob_field_in_the_schema_is_an_owner_or_says_why_not() -> None:
    unlisted = sorted(set(_fields()) - set(OWNED) - set(NOT_AN_OWNER))
    assert unlisted == [], (
        "a blob field in model_schema is not in BLOB_OWNERS (map it in OWNED, after adding its "
        "owner place and the migration that makes the collector's function read it) and not in "
        "NOT_AN_OWNER (say why it names no blob)"
    )


@pytest.mark.req("FR-420")
def test_every_mapped_field_exists_and_names_a_real_owner() -> None:
    fields = set(_fields())
    owners = {owner.name for owner in BLOB_OWNERS}
    assert sorted(set(OWNED) - fields) == [], "OWNED names a field the schema no longer has"
    assert sorted(set(NOT_AN_OWNER) - fields) == []
    assert sorted(owner for owner in OWNED.values() if owner not in owners) == []
    assert all(NOT_AN_OWNER.values())


@pytest.mark.req("FR-420")
def test_the_walk_would_see_a_new_blob_field() -> None:
    """Positive control: a planted model with a `BlobRef` field and a digest-named field is found
    by the same predicate the walk uses."""

    class _Planted(BaseModel):
        evidence: BlobRef | None = None
        extra_blob: str | None = None
        unrelated: int = 0

    seen = {
        name
        for name, field in _Planted.model_fields.items()
        if _mentions_blob_ref(field.annotation) or _DIGEST_NAME.search(name)
    }
    assert seen == {"evidence", "extra_blob"}
