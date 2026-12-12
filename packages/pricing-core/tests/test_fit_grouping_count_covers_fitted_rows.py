"""FR-109, FR-100, FR-127: `grouping_unmapped` counts the rows the fit uses, after a loss treatment
has removed its rows.

A severity fit under an `excess` treatment leaves out the rows whose average claim is at or below
the attachment (FR-127 item 3). A Grouping that does not map some of the column's values then
counts those unmapped rows over the rows the fit uses, never over the rows supplied: the rows
removed by the treatment are not in the count, beside the unmapped rows that stay.
"""

from __future__ import annotations

from uuid import uuid4

import numpy as np
import polars as pl
import pytest
from test_fit_grouping_coverage import DATASET, _factor, _grouping

from model_schema import (
    BlobRef,
    EbmSpec,
    GbmFunctionRef,
    GbmSpec,
    GlmSpec,
    LossTreatment,
    OffsetSpec,
    ResponseKind,
    SplitRef,
    UnseenLevelBehaviour,
    WeightSpec,
)
from pricing_core.modelling import fit_ebm, fit_gbm, fit_glm

pytestmark = pytest.mark.req("FR-109", "FR-127")

ATTACHMENT = 100_000
EVIDENCE = BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf")
#: Rows at or below the attachment (removed by the treatment): 6 of them in the unmapped area "ZZ".
REMOVED_UNMAPPED, REMOVED_MAPPED = 6, 14
#: Rows above the attachment (kept): 3 of them in the unmapped area "ZZ".
KEPT_UNMAPPED, KEPT_MAPPED = 3, 27


def _book() -> pl.DataFrame:
    rng = np.random.default_rng(5)
    area = (
        ["ZZ"] * REMOVED_UNMAPPED + ["AB", "CD"] * (REMOVED_MAPPED // 2)
        + ["ZZ"] * KEPT_UNMAPPED + ["AB", "CD", "AB"] * (KEPT_MAPPED // 3)
    )
    n = len(area)
    removed = REMOVED_UNMAPPED + REMOVED_MAPPED
    amount = np.concatenate(
        [rng.integers(10_000, ATTACHMENT, removed), rng.integers(150_000, 900_000, n - removed)]
    )
    return pl.DataFrame(
        {"area": area, "fuel": rng.choice(["x", "y"], n), "amount": amount, "n": [1.0] * n}
    )


def test_the_glm_unmapped_count_covers_the_rows_the_treatment_keeps() -> None:
    grouping = _grouping(UnseenLevelBehaviour.MAP_TO_DEFAULT)
    region = _factor("region", "area", type="grouping", grouping_id=grouping.id)
    fuel = _factor("fuel", "fuel")
    spec = GlmSpec(
        model_family_slug="cov", dataset_version_id=DATASET, response_column="amount",
        response=ResponseKind.CLAIM_SEVERITY, offset=OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column="n"), factors=(region.id, fuel.id),
        family="gamma", link="log",
        loss_treatment=LossTreatment(
            kind="excess", attachment_minor=ATTACHMENT, limit_minor=None,
            claim_count_column=None, evidence_blob=EVIDENCE,
        ),
    )
    result = fit_glm(_book(), spec, [region, fuel], groupings={grouping.id: grouping}).result
    assert result.rows_excluded_at_or_below_attachment == REMOVED_UNMAPPED + REMOVED_MAPPED
    assert result.grouping_unmapped is not None
    assert [(g.rows) for g in result.grouping_unmapped] == [KEPT_UNMAPPED]


def _treatment() -> LossTreatment:
    return LossTreatment(
        kind="excess", attachment_minor=ATTACHMENT, limit_minor=None,
        claim_count_column=None, evidence_blob=EVIDENCE,
    )


def test_the_gbm_unmapped_count_covers_the_rows_the_treatment_keeps() -> None:
    grouping = _grouping(UnseenLevelBehaviour.MAP_TO_DEFAULT)
    region = _factor("region", "area", type="grouping", grouping_id=grouping.id)
    fuel = _factor("fuel", "fuel")
    spec = GbmSpec(
        model_type="xgboost", model_family_slug="cov", dataset_version_id=DATASET,
        split_ref=SplitRef(split_artifact_id=uuid4()), response_column="amount",
        response=ResponseKind.CLAIM_SEVERITY, offset=OffsetSpec(kind="none"),
        weight=WeightSpec(kind="column", column="n"),
        objective=GbmFunctionRef(kind="builtin", name="reg:gamma"),
        categorical_handling="native",
        hyperparameters={"max_depth": 2, "eta": 0.1, "num_boost_round": 5},
        early_stopping=None, factors=(region.id, fuel.id), loss_treatment=_treatment(),
    )
    result = fit_gbm(_book(), spec, [region, fuel], groupings={grouping.id: grouping}).result
    assert result.rows_excluded_at_or_below_attachment == REMOVED_UNMAPPED + REMOVED_MAPPED
    assert result.grouping_unmapped is not None
    assert [g.rows for g in result.grouping_unmapped] == [KEPT_UNMAPPED]


def test_the_ebm_unmapped_count_covers_the_rows_the_treatment_keeps() -> None:
    grouping = _grouping(UnseenLevelBehaviour.MAP_TO_DEFAULT)
    region = _factor("region", "area", type="grouping", grouping_id=grouping.id)
    fuel = _factor("fuel", "fuel")
    spec = EbmSpec(
        model_family_slug="cov", dataset_version_id=DATASET,
        split_ref=SplitRef(split_artifact_id=uuid4()), response_column="amount",
        response=ResponseKind.CLAIM_SEVERITY, weight=WeightSpec(kind="column", column="n"),
        objective="rmse", factors=(region.id, fuel.id), loss_treatment=_treatment(),
    )
    result = fit_ebm(_book(), spec, [region, fuel], groupings={grouping.id: grouping})
    assert result.rows_excluded_at_or_below_attachment == REMOVED_UNMAPPED + REMOVED_MAPPED
    assert result.grouping_unmapped is not None
    assert [g.rows for g in result.grouping_unmapped] == [KEPT_UNMAPPED]
