"""Spec validation, and FR-185's gate (`02` FR-153, FR-185, `WF-698` D2).

Two things are being proved, and the second is the one that was missing:

* a spec that cannot be fitted is refused **before any compute**, reporting every reason at
  once rather than the first;
* the complexity limits are a **gate**, not only a diagnostic. The diagnostics slice
  recorded the counts and shipped no gate, and FR-185 counted as evidenced anyway
  because a test marked it — `CLAUDE.md` §13's "a marker is a claim, not a proof".
"""

from __future__ import annotations

import pytest
from backend.tests.test_model_jobs import (
    _actuary,
    _dataset,
    _factor,
    _spec,
    _split,
    _validated_version,
)
from backend.tests.test_model_offset_jobs import (
    _base_spec,
    _residual_spec,
    _residual_version,
)
from backend.tests.test_prediction import _fitted_residual_pair

from app.config import Settings
from app.errors import PlatformError
from app.platform import model_specs as spec_service
from app.platform import modelling as model_service
from app.platform import settings as settings_service
from app.platform import workspaces
from model_schema import (
    SURROGATE_RESPONSE_COLUMN,
    Factor,
    FactorType,
    SpecProblemKind,
    new_uuid7,
)


async def _set(database, workspace_id, actor, key, value) -> None:
    async with database.unit_of_work() as session:
        # `workspace_settings` references `workspaces` (FR-395) and this helper does
        # not go through `grant`, so the workspace row arrives here.
        await workspaces.ensure_workspace(session, workspace_id=workspace_id)
        await settings_service.set_workspace_setting(session, workspace_id, key, value)


async def _ready(database, blob_store, workspace_id):
    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _validated_version(
        database, blob_store, workspace_id, actor, dataset_id
    )
    area = await _factor(database, workspace_id, actor, dataset_id, "area", "area")
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    return actor, dataset_id, version_id, area, split


async def _validate(database, workspace_id, actor, spec):
    async with database.unit_of_work() as session:
        return await spec_service.validate_spec(
            session, Settings(), workspace_id=workspace_id, actor=actor, spec=spec
        )


@pytest.mark.req("FR-141")
async def test_a_surrogate_spec_is_not_reported_as_missing_its_response(
    database, blob_store, workspace_id
) -> None:
    """`__gbm_prediction__` is not in any dataset version, and never will be."""
    actor, _, version_id, area, split = await _ready(database, blob_store, workspace_id)
    spec = _spec(
        version_id,
        (area,),
        split_ref=split,
        response_column=SURROGATE_RESPONSE_COLUMN,
        approximates_model_id=new_uuid7(),
        approximates_model={
            "model_slug": "motor-ad-frequency",
            "model_version": 1,
        },
    )
    result = await _validate(database, workspace_id, actor, spec)
    assert not [p for p in result.problems if p.kind is SpecProblemKind.RESPONSE_MISSING]


@pytest.mark.req("FR-141")
async def test_an_ordinary_spec_still_reports_a_response_column_it_does_not_have(
    database, blob_store, workspace_id
) -> None:
    """The carve-out is for surrogates only — the check it relaxes is the one that catches
    a typo in a response column, and losing it wholesale would be a worse defect than the
    one it fixes."""
    actor, _, version_id, area, split = await _ready(database, blob_store, workspace_id)
    spec = _spec(version_id, (area,), split_ref=split, response_column="claims_kount")
    result = await _validate(database, workspace_id, actor, spec)
    assert [p for p in result.problems if p.kind is SpecProblemKind.RESPONSE_MISSING]


@pytest.mark.req("FR-153")
async def test_a_sound_spec_validates(database, blob_store, workspace_id) -> None:
    actor, _, version_id, area, split = await _ready(database, blob_store, workspace_id)
    result = await _validate(
        database, workspace_id, actor, _spec(version_id, (area,), split_ref=split)
    )
    assert result.ok is True
    assert result.problems == ()
    assert result.factor_count == 1
    assert result.estimated_parameter_count >= 2  # intercept + at least one level


@pytest.mark.req("FR-153")
async def test_every_problem_is_reported_not_only_the_first(
    database, blob_store, workspace_id
) -> None:
    """`02` §5.3 wants live validation as the form is edited. A validator that stopped at
    the first failure would make a ten-factor spec a ten-round conversation."""
    actor, dataset_id, version_id, _, split = await _ready(
        database, blob_store, workspace_id
    )
    ghost = await _factor(
        database, workspace_id, actor, dataset_id, "ghost", "no_such_column"
    )
    spec = _spec(
        version_id, (ghost, new_uuid7()), split_ref=split, response_column="not_a_column"
    )
    result = await _validate(database, workspace_id, actor, spec)

    kinds = {p.kind for p in result.problems}
    assert result.ok is False
    assert SpecProblemKind.FACTOR_MISSING in kinds
    assert SpecProblemKind.FACTOR_UNRESOLVABLE in kinds
    assert SpecProblemKind.RESPONSE_MISSING in kinds


@pytest.mark.req("FR-90")
async def test_a_prohibited_factor_is_named_in_the_problems(
    database, blob_store, workspace_id
) -> None:
    actor, dataset_id, version_id, _, split = await _ready(
        database, blob_store, workspace_id
    )
    async with database.unit_of_work() as session:
        row = await model_service.create_factor(
            session,
            workspace_id=workspace_id,
            actor=actor,
            factor=Factor(
                id=new_uuid7(), slug="postcode", dataset_id=dataset_id, version=1,
                type=FactorType.IDENTITY, source_columns=("area",),
                prohibited=True, prohibited_reason="a protected-characteristic proxy",
            ),
        )
        prohibited = row.id

    result = await _validate(
        database, workspace_id, actor, _spec(version_id, (prohibited,), split_ref=split)
    )
    assert result.ok is False
    problem = next(p for p in result.problems if p.kind is SpecProblemKind.FACTOR_PROHIBITED)
    assert problem.subject == "postcode"


@pytest.mark.req("FR-183")
async def test_a_spec_with_no_split_is_reported_before_the_job(
    database, blob_store, workspace_id
) -> None:
    """The fit handler refuses this too, but only after the Job has been queued, accepted
    and started. A `202` followed by a failure is a worse answer to "is this valid?"."""
    actor, _, version_id, area, _ = await _ready(database, blob_store, workspace_id)
    result = await _validate(database, workspace_id, actor, _spec(version_id, (area,)))
    assert result.ok is False
    assert {p.kind for p in result.problems} == {SpecProblemKind.SPLIT_MISSING}


# -- FR-185: the gate, not only the diagnostic -----------------------------------------


@pytest.mark.req("FR-185")
async def test_no_limit_is_set_by_default(database, blob_store, workspace_id) -> None:
    """OQ-580 refused a platform-wide constant. Unset means no gate — not a gate at
    zero, which nothing could satisfy."""
    actor, _, version_id, area, split = await _ready(database, blob_store, workspace_id)
    result = await _validate(
        database, workspace_id, actor, _spec(version_id, (area,), split_ref=split)
    )
    assert result.max_factor_count is None
    assert result.min_exposure_per_parameter is None
    assert result.ok is True


@pytest.mark.req("FR-185")
async def test_a_workspace_factor_limit_refuses_a_breaching_spec(
    database, blob_store, workspace_id
) -> None:
    """The same spec, accepted and then refused when the limit moves below it.

    Both directions matter: a test that only saw the refusal would pass against a gate
    that refused everything, and one that only saw the acceptance would pass against a
    gate that never fired."""
    actor, dataset_id, version_id, area, split = await _ready(
        database, blob_store, workspace_id
    )
    second = await _factor(
        database, workspace_id, actor, dataset_id, "amount", "claim_amount_minor"
    )
    spec = _spec(version_id, (area, second), split_ref=split)

    assert (await _validate(database, workspace_id, actor, spec)).ok is True

    await _set(database, workspace_id, actor, "modelling.max_factor_count", 1)
    refused = await _validate(database, workspace_id, actor, spec)

    assert refused.ok is False
    problem = next(p for p in refused.problems if p.kind is SpecProblemKind.COMPLEXITY_LIMIT)
    assert problem.subject == "modelling.max_factor_count"
    assert refused.factor_count == 2
    assert refused.max_factor_count == 1


@pytest.mark.req("FR-185")
async def test_an_exposure_per_parameter_limit_refuses_and_is_audited(
    database, blob_store, workspace_id
) -> None:
    """The gate half of FR-185, which the diagnostics slice did not deliver.

    The threshold is set absurdly high rather than the spec made absurdly complex, because
    what is under test is that the limit *fires*, not that a large spec can be built."""
    from sqlalchemy import select

    from app.db.models import AuditEventRow

    actor, _, version_id, area, split = await _ready(database, blob_store, workspace_id)
    spec = _spec(version_id, (area,), split_ref=split)

    assert (await _validate(database, workspace_id, actor, spec)).ok is True

    await _set(database, workspace_id, actor, "modelling.min_exposure_per_parameter", 1e9)
    refused = await _validate(database, workspace_id, actor, spec)

    assert refused.ok is False
    problem = next(p for p in refused.problems if p.kind is SpecProblemKind.COMPLEXITY_LIMIT)
    assert problem.subject == "modelling.min_exposure_per_parameter"
    assert refused.exposure_per_parameter is not None

    # FR-185 requires the refusal to be audited.
    async with database.session() as session:
        actions = (
            await session.execute(
                select(AuditEventRow.action).where(
                    AuditEventRow.workspace_id == workspace_id,
                    AuditEventRow.action == "model_spec.refused_for_complexity",
                )
            )
        ).scalars().all()
    assert actions, "the complexity refusal is audited"


@pytest.mark.req("FR-185")
async def test_the_gate_also_refuses_at_post_models(
    database, blob_store, workspace_id
) -> None:
    """The requirement names **both** entry points. A gate on the validator alone would be
    advisory — a caller can skip validation and post the spec."""
    actor, _, version_id, area, split = await _ready(database, blob_store, workspace_id)
    spec = _spec(version_id, (area,), split_ref=split)

    await _set(database, workspace_id, actor, "modelling.min_exposure_per_parameter", 1e9)

    with pytest.raises(PlatformError) as refused:
        async with database.unit_of_work() as session:
            await spec_service.enforce_complexity(
                session, Settings(), workspace_id=workspace_id, actor=actor, spec=spec
            )
    assert refused.value.code == "MODEL_SPEC_EXCEEDS_COMPLEXITY_LIMIT"
    assert refused.value.status_code == 422


@pytest.mark.req("FR-185")
async def test_the_gate_costs_nothing_when_no_limit_is_set(
    database, blob_store, workspace_id
) -> None:
    """Negative of the gate: with both settings unset it must not refuse, and must not
    read the version or its profile to decide that."""
    actor, _, version_id, area, split = await _ready(database, blob_store, workspace_id)
    async with database.unit_of_work() as session:
        await spec_service.enforce_complexity(
            session, Settings(), workspace_id=workspace_id, actor=actor,
            spec=_spec(version_id, (area,), split_ref=split),
        )


# -- FR-116: a `kind="model"` offset's ref resolves before a job is queued ------------


async def _residual_ready(database, blob_store, workspace_id):
    """`_ready` for a model-offset spec: the residual book's validated version, its
    `resid_flag` factor and its split (FR-116)."""
    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _residual_version(
        database, blob_store, workspace_id, actor, dataset_id
    )
    resid_flag = await _factor(
        database, workspace_id, actor, dataset_id, "resid_flag", "resid_flag"
    )
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    return actor, dataset_id, version_id, resid_flag, split


@pytest.mark.req("FR-116")
async def test_a_ref_naming_no_model_is_reported_before_the_job(
    database, blob_store, workspace_id
) -> None:
    """`model:ghost@1` resolves to nothing. The problem is reported here, before a Job is
    queued — the fit handler's refusal would arrive after a 202 (`WF-698` D2, FR-153)."""
    actor, _, version_id, resid_flag, split = await _residual_ready(
        database, blob_store, workspace_id
    )
    result = await _validate(
        database, workspace_id, actor,
        _residual_spec(version_id, resid_flag, split, ref="model:ghost@1"),
    )
    assert result.ok is False
    problem = next(
        p for p in result.problems
        if p.kind is SpecProblemKind.MODEL_OFFSET_UNRESOLVABLE
    )
    assert problem.subject == "model:ghost@1"


@pytest.mark.req("FR-116")
async def test_a_ref_naming_an_unfitted_model_is_reported_before_the_job(
    database, blob_store, workspace_id
) -> None:
    """A reservation with no fit has no linear predictor to offset against: the ref's
    problem, reported here rather than as a failed job."""
    actor, _, version_id, resid_flag, split = await _residual_ready(
        database, blob_store, workspace_id
    )
    async with database.unit_of_work() as session:
        unfitted, _ = await model_service.reserve_model(
            session, workspace_id=workspace_id, actor=actor,
            spec=_base_spec(version_id, resid_flag, split),
        )
        unfitted_ref = f"model:{unfitted.model_family_slug}@{unfitted.version}"

    result = await _validate(
        database, workspace_id, actor,
        _residual_spec(version_id, resid_flag, split, ref=unfitted_ref),
    )
    assert result.ok is False
    problem = next(
        p for p in result.problems
        if p.kind is SpecProblemKind.MODEL_OFFSET_UNRESOLVABLE
    )
    assert problem.subject == unfitted_ref


@pytest.mark.req("FR-116")
async def test_a_link_mismatch_is_reported_before_the_job(
    database, blob_store, workspace_id
) -> None:
    """The offset would be a number from another scale: the referenced model's link must
    equal the new spec's, and the validator says so before the job is queued."""
    pair = await _fitted_residual_pair(database, blob_store, workspace_id)
    result = await _validate(
        database, workspace_id, pair.actor,
        _residual_spec(
            pair.v2_id, pair.resid_flag_id, pair.split2, ref=pair.ref, link="identity"
        ),
    )
    assert result.ok is False
    problem = next(
        p for p in result.problems
        if p.kind is SpecProblemKind.MODEL_OFFSET_UNRESOLVABLE
    )
    assert problem.subject == pair.ref


@pytest.mark.req("FR-116")
async def test_a_valid_offset_ref_is_not_reported_as_unresolvable(
    database, blob_store, workspace_id
) -> None:
    """The clean case: the ref names a fitted GLM whose link is the new spec's, so the
    validator resolves it and reports nothing about the offset."""
    pair = await _fitted_residual_pair(database, blob_store, workspace_id)
    result = await _validate(
        database, workspace_id, pair.actor,
        _residual_spec(pair.v2_id, pair.resid_flag_id, pair.split2, ref=pair.ref),
    )
    assert result.ok is True
    assert [p for p in result.problems
            if p.kind is SpecProblemKind.MODEL_OFFSET_UNRESOLVABLE] == []


async def _ref_of(database, model_id) -> str:
    from app.db.models import ModelRow

    async with database.session() as session:
        row = await session.get(ModelRow, model_id)
    assert row is not None
    return f"model:{row.model_family_slug}@{row.version}"


@pytest.mark.req("FR-116")
async def test_a_model_offset_whose_source_has_a_model_offset_is_refused_by_validation(
    database, blob_store, workspace_id
) -> None:
    """#1943: version 1 supports one level of model offset. The residual model B (offset from
    the base A) is fitted, and a spec C offset from B is a chain: refused here, by name, so
    validation and the fit agree. The one-level case above (offset from A) stays accepted."""
    pair = await _fitted_residual_pair(database, blob_store, workspace_id)
    chained_ref = await _ref_of(database, pair.residual_id)
    result = await _validate(
        database, workspace_id, pair.actor,
        _residual_spec(pair.v2_id, pair.resid_flag_id, pair.split2, ref=chained_ref),
    )
    assert result.ok is False
    problem = next(
        p for p in result.problems
        if p.kind is SpecProblemKind.MODEL_OFFSET_UNRESOLVABLE
    )
    assert problem.subject == chained_ref
    assert "MODEL_OFFSET_REF_INVALID" in problem.message


def _excess_spec(response, **treatment):
    from uuid import uuid4

    from model_schema import BlobRef, GlmSpec, LossTreatment, OffsetSpec, ResponseKind, WeightSpec

    return GlmSpec(
        model_family_slug="excess-validation",
        dataset_version_id=uuid4(),
        response_column="amount",
        response=response,
        offset=OffsetSpec(kind="none"),
        weight=(
            WeightSpec(kind="column", column="exposure")
            if response is ResponseKind.BURNING_COST else WeightSpec()
        ),
        family="gamma",
        link="log",
        loss_treatment=LossTreatment(
            kind="excess", attachment_minor=1000,
            evidence_blob=BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf"),
            **treatment,
        ),
    )


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    ("response", "treatment", "columns", "code"),
    [
        ("claim_count", {}, set(), "LOSS_TREATMENT_RESPONSE_UNSUPPORTED"),
        ("conversion", {}, set(), "LOSS_TREATMENT_RESPONSE_UNSUPPORTED"),
        ("retention", {}, set(), "LOSS_TREATMENT_RESPONSE_UNSUPPORTED"),
        ("burning_cost", {}, set(), "LOSS_TREATMENT_CLAIM_COUNT_MISSING"),
        (
            "burning_cost", {"claim_count_column": "n"}, {"amount", "exposure"},
            "LOSS_TREATMENT_CLAIM_COUNT_MISSING",
        ),
    ],
)
def test_validation_reports_an_excess_refusal_with_its_code_and_no_value(
    response, treatment, columns, code
) -> None:
    """FR-127 item 10: the refusals the fit raises are reported before a Job exists, each with its
    code in the message (a problem has no field for one), naming the field and never a value."""
    from model_schema import ResponseKind

    problems = spec_service._loss_treatment_problems(
        _excess_spec(ResponseKind(response), **treatment), columns
    )
    assert [p.message.split(":")[0] for p in problems] == [code]
    assert "1000" not in problems[0].message


@pytest.mark.req("FR-127")
def test_validation_accepts_an_excess_spec_whose_column_and_response_are_sound() -> None:
    from model_schema import ResponseKind

    sound = _excess_spec(ResponseKind.BURNING_COST, claim_count_column="n")
    assert spec_service._loss_treatment_problems(sound, {"amount", "n"}) == []
    assert spec_service._loss_treatment_problems(
        _excess_spec(ResponseKind.CLAIM_SEVERITY), {"amount"}
    ) == []


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "code", ["LOSS_TREATMENT_RESPONSE_UNSUPPORTED", "LOSS_TREATMENT_CLAIM_COUNT_MISSING"]
)
def test_the_codes_the_excess_fit_raises_are_registered_and_make_a_platform_error(code) -> None:
    """A code a fit raises reaches the Job through `PlatformError(code, ...)`, which refuses an
    unregistered one: without this the Job stores the generic `JOB_HANDLER_FAILED`."""
    from app.errors import MODELLING_ERROR_CODES

    assert code in MODELLING_ERROR_CODES
    assert PlatformError(code, "title", 409, "detail").code == code


# -- spliced (slice 4): the references a splice composes with ---------------------------------


def _splice_spec(point: int = 500, response="claim_severity"):
    from uuid import uuid4

    from model_schema import BlobRef, GlmSpec, LossTreatment, OffsetSpec, ResponseKind

    return GlmSpec(
        model_family_slug="spliced-lower",
        dataset_version_id=uuid4(),
        response_column="amount",
        response=ResponseKind(response),
        offset=OffsetSpec(kind="none"),
        family="gamma",
        link="log",
        loss_treatment=LossTreatment(
            kind="spliced", attachment_minor=point, excess_model="model:upper@1",
            exceed_model="model:exceed@1",
            evidence_blob=BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf"),
        ),
    )


def _upper_spec(
    *, response="claim_severity", limit=None, attachment=500, offset=None, kind="excess",
    family="gamma", link="log",
):
    from uuid import uuid4

    from model_schema import BlobRef, GlmSpec, LossTreatment, OffsetSpec, ResponseKind, WeightSpec

    evidence = BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf")
    treatment = (
        LossTreatment(
            kind="excess", attachment_minor=attachment, limit_minor=limit, evidence_blob=evidence,
            claim_count_column="n" if response == "burning_cost" else None,
        )
        if kind == "excess"
        else LossTreatment(kind="none")
    )
    return GlmSpec(
        model_family_slug="upper",
        dataset_version_id=uuid4(),
        response_column="amount",
        response=ResponseKind(response),
        offset=offset or OffsetSpec(kind="none"),
        weight=(
            WeightSpec(kind="column", column="exposure")
            if response == "burning_cost" else WeightSpec()
        ),
        family=family,
        link=link,
        loss_treatment=treatment,
    )


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    ("upper", "needle"),
    [
        (dict(response="burning_cost"), "not a severity"),
        (dict(limit=300), "with a limit"),
        (dict(kind="none"), "does not carry an `excess`"),
        (dict(attachment=501), "not the splice point"),
    ],
)
def test_an_upper_model_that_is_not_the_excess_conditional_on_exceeding_is_refused(
    upper, needle
) -> None:
    """Rows 3, 4 and 5 of the refusals (and the two beside them), by cause, in the one rule that
    validation and the fit both read. Each message names the field and the cause, never a value."""
    why = model_service.splice_refusals(
        _splice_spec(), field="excess_model", ref_spec=_upper_spec(**upper), fitted=True,
        own_ref=None, ref="model:upper@1",
    )
    assert why is not None
    assert needle in why
    assert "500" not in why
    assert "501" not in why
    assert "300" not in why


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "offset",
    [
        {"kind": "log_column", "column": "exposure"},
        {"kind": "column", "column": "log_exposure"},
        {"kind": "model", "offset_model_ref": "model:base@1"},
    ],
    ids=["log_column", "column", "model"],
)
def test_an_upper_model_with_any_offset_is_refused(offset: dict[str, str]) -> None:
    """FR-127 item 2, item 10 (iii) and the slice-4 follow-up (c), dated 2026-12-12: the upper
    model of a splice declares no offset of any kind, because the composition has no offset to
    give it at scoring (decided by the maintainer on #2098). Each kind is refused, naming
    `offset` and the cause and never the offset's column or reference."""
    from model_schema import OffsetSpec

    why = model_service.splice_refusals(
        _splice_spec(), field="excess_model",
        ref_spec=_upper_spec(offset=OffsetSpec.model_validate(offset)), fitted=True,
        own_ref=None, ref="model:upper@1",
    )
    assert why is not None
    assert "`excess_model`" in why
    assert "an offset" in why
    assert "`offset`" in why
    assert "exposure" not in why
    assert "model:base@1" not in why


@pytest.mark.req("FR-127")
def test_an_upper_model_with_no_offset_is_accepted() -> None:
    from model_schema import OffsetSpec

    assert model_service.splice_refusals(
        _splice_spec(), field="excess_model",
        ref_spec=_upper_spec(offset=OffsetSpec(kind="none")), fitted=True, own_ref=None,
        ref="model:upper@1",
    ) is None


@pytest.mark.req("FR-127")
def test_a_sound_upper_model_and_a_binomial_logit_exceed_model_are_accepted() -> None:
    spec = _splice_spec()
    assert model_service.splice_refusals(
        spec, field="excess_model", ref_spec=_upper_spec(), fitted=True, own_ref=None,
        ref="model:upper@1",
    ) is None
    assert model_service.splice_refusals(
        spec, field="exceed_model",
        ref_spec=_upper_spec(kind="none", family="binomial", link="logit"), fitted=True,
        own_ref=None, ref="model:exceed@1",
    ) is None


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    ("family", "link"), [("gamma", "log"), ("binomial", "log"), ("binomial", "identity")]
)
def test_an_exceed_model_that_is_not_a_binomial_with_a_logit_link_is_refused(
    family, link
) -> None:
    """Item 2: the probability of exceeding is binomial with FR-111's logit link. Any other fitted
    model would be read as a probability by the combination and would not be one."""
    why = model_service.splice_refusals(
        _splice_spec(), field="exceed_model",
        ref_spec=_upper_spec(kind="none", family=family, link=link), fitted=True, own_ref=None,
        ref="model:exceed@1",
    )
    assert why is not None
    assert "`exceed_model`" in why
    assert "binomial" in why
    assert "logit" in why
    assert "500" not in why


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("field", ["excess_model", "exceed_model"])
def test_a_reference_that_is_not_fitted_or_is_the_model_itself_or_is_a_splice_is_refused(
    field,
) -> None:
    spec = _splice_spec()
    not_fitted = model_service.splice_refusals(
        spec, field=field, ref_spec=_upper_spec(), fitted=False, own_ref=None, ref="model:x@1"
    )
    assert not_fitted is not None
    assert "not fitted" in not_fitted
    itself = model_service.splice_refusals(
        spec, field=field, ref_spec=_upper_spec(), fitted=True, own_ref="model:x@1",
        ref="model:x@1",
    )
    assert itself is not None
    assert "being fitted" in itself
    deeper = model_service.splice_refusals(
        spec, field=field, ref_spec=spec, fitted=True, own_ref=None, ref="model:y@1"
    )
    assert deeper is not None
    assert "one level" in deeper


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("response", ["burning_cost", "claim_count", "conversion", "retention"])
def test_validation_refuses_a_splice_on_a_response_that_is_not_a_severity(response) -> None:
    problems = spec_service._loss_treatment_problems(_splice_spec(response=response), set())
    assert [p.message.split(":")[0] for p in problems] == ["LOSS_TREATMENT_RESPONSE_UNSUPPORTED"]


@pytest.mark.req("FR-127")
def test_the_splice_code_is_registered_and_makes_a_platform_error() -> None:
    from app.errors import MODELLING_ERROR_CODES

    assert "SPLICE_EXCESS_MODEL_INVALID" in MODELLING_ERROR_CODES
    assert PlatformError("SPLICE_EXCESS_MODEL_INVALID", "t", 409, "d").code == (
        "SPLICE_EXCESS_MODEL_INVALID"
    )


@pytest.mark.req("FR-127")
def test_a_backtest_of_a_spliced_model_is_refused_by_name_until_it_is_built() -> None:
    """Its fit is the lower part alone, so scoring it would price every row at the lower mean:
    refused with the registered unbuilt code, whose message names the treatment and no value."""
    from app.platform.backtests import refuse_unbuilt_backtest

    with pytest.raises(PlatformError) as refused:
        refuse_unbuilt_backtest(_splice_spec())
    assert refused.value.code == "LOSS_TREATMENT_UNIMPLEMENTED"
    assert refused.value.status_code == 409
    assert "spliced" in refused.value.detail
    assert "500" not in refused.value.detail


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("kind", ["none", "excess"])
def test_a_backtest_of_a_model_that_is_not_spliced_is_not_refused_by_that_rule(kind) -> None:
    from app.platform.backtests import refuse_unbuilt_backtest

    refuse_unbuilt_backtest(_upper_spec(kind=kind))


@pytest.mark.req("FR-127", "FR-240", "NFR-499")
async def test_a_splice_whose_referenced_model_stored_spec_no_longer_validates_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The splice's referenced model is read through the stored-payload helper (FR-240): a stored
    spec that no longer validates answers the owned code naming the model, never a stored value."""
    from types import SimpleNamespace
    from uuid import uuid4

    from pricing_core.safe_error import CodedError

    sentinel = "SENTINEL-1507"

    async def _stored_row(_session, *, workspace_id, slug, version):
        return SimpleNamespace(
            model_family_slug=slug, version=version, spec={"family": sentinel}, fit_result={}
        )

    monkeypatch.setattr(model_service, "load_model", _stored_row)
    with pytest.raises(CodedError) as refused:
        await model_service.resolve_splice_models(
            None,  # type: ignore[arg-type]
            workspace_id=uuid4(), spec=_splice_spec(),
        )
    text = str(refused.value)
    assert text.startswith("STORED_ARTIFACT_PAYLOAD_INVALID: ")
    assert "model:upper@1" in text
    assert sentinel not in text


@pytest.mark.req("FR-127", "FR-240", "NFR-499")
def test_a_stored_burning_cost_excess_spec_without_a_weight_is_a_stored_payload_refusal() -> None:
    """The composition of #1507's weight rule and FR-240: a stored row that rule now refuses is read
    through the stored-payload helper, so the fit, the backtest and scoring answer the owned code
    naming the model, never the stored value. The same spec with its weight reads back."""
    from types import SimpleNamespace

    from app.platform.model_rows import model_spec_of
    from model_schema import ResponseKind
    from pricing_core.safe_error import CodedError

    sound = _excess_spec(ResponseKind.BURNING_COST, claim_count_column="claims").model_dump(
        mode="json"
    )
    sentinel = "SENTINEL-1507-W"
    sound["response_column"] = sentinel
    read = model_spec_of(SimpleNamespace(model_family_slug="xs", version=2, spec=sound))
    assert read.weight.kind == "column"
    stored = {**sound, "weight": {"kind": "none"}}
    with pytest.raises(CodedError) as refused:
        model_spec_of(SimpleNamespace(model_family_slug="xs", version=2, spec=stored))
    text = str(refused.value)
    assert text.startswith("STORED_ARTIFACT_PAYLOAD_INVALID: ")
    assert "model:xs@2" in text
    assert sentinel not in text


@pytest.mark.req("FR-127", "FR-240", "NFR-499")
async def test_a_fit_job_over_a_stored_burning_cost_excess_spec_without_a_weight_records_the_code(
    database, blob_store, workspace_id
) -> None:
    """Through the real fit Job: a stored spec the weight rule now refuses, written past the API by
    a raw UPDATE, fails the Job with the owned stored-payload code naming the model (FR-240), never
    `JOB_HANDLER_FAILED` and never the stored value (NFR-499)."""
    from sqlalchemy import update

    from app.db.models import JobRow, ModelRow
    from app.platform import jobs as job_service
    from app.worker.tasks import execute_job
    from model_schema import MODEL_SPEC_ADAPTER, JobKind, JobStatus, ResponseKind

    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _validated_version(database, blob_store, workspace_id, actor, dataset_id)
    async with database.unit_of_work() as session:
        row, _ = await model_service.reserve_model(
            session, workspace_id=workspace_id, actor=actor, spec=_spec(version_id, ())
        )
        model_id, slug, version = row.id, row.model_family_slug, row.version
    sentinel = "SENTINEL-1507-JOB"
    sound = _excess_spec(ResponseKind.BURNING_COST, claim_count_column="claims").model_dump(
        mode="json"
    )
    sound.update(
        model_family_slug=slug, dataset_version_id=str(version_id), response_column=sentinel
    )
    MODEL_SPEC_ADAPTER.validate_python(sound)  # the control: with its weight, the spec validates
    stored = {**sound, "weight": {"kind": "none"}}
    async with database.unit_of_work() as session:
        await session.execute(update(ModelRow).where(ModelRow.id == model_id).values(spec=stored))
        job = await job_service.submit(
            session, JobKind.MODEL_FIT,
            {"workspace_id": str(workspace_id), "actor": actor.model_dump(mode="json"),
             "model_id": str(model_id)},
            actor, workspace_id=workspace_id,
        )

    assert await execute_job(database, job.id, blob_store) is JobStatus.FAILED
    async with database.session() as session:
        job_row = await session.get(JobRow, job.id)
    assert job_row is not None
    assert job_row.error is not None
    assert job_row.error["code"] == "STORED_ARTIFACT_PAYLOAD_INVALID"
    assert f"model:{slug}@{version}" in job_row.error["message"]
    assert sentinel not in job_row.error["message"]
