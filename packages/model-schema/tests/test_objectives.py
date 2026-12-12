"""The custom-objective contract's invariants (`02` §3.7, §4.5, §4.7).

Four of these are the reason the module exists rather than a dict of parameters:

* **A template takes exactly its own parameters.** An unknown key is almost always a
  misspelling of a real one, and a misspelled `w_over` leaves the real parameter at its
  default — a loss asymmetric in the wrong direction, which fits and converges.
* **Money is integer minor units** (`CLAUDE.md` §7). A cap of `25000.0` beside claim
  amounts in pence is wrong by a factor of a hundred and looks entirely reasonable.
* **Applicability narrows and never widens.** The template says where `pricing-core`'s
  analytic derivatives are valid; an author may restrict that and may not extend it.
* **A certificate's verdict is the one its checks imply.** Submission reads the verdict and
  an approver reads the checks, so the artifact must make them impossible to disagree.
"""

from __future__ import annotations

import datetime as _datetime

import pydantic
import pytest

from model_schema import (
    OBJECTIVE_CERTIFICATE_CHECKS,
    OBJECTIVE_CERTIFICATE_CHECKS_SYMBOLIC,
    TEMPLATE_APPLICABILITY,
    TEMPLATE_PARAMETERS,
    VALID_OBJECTIVE_TRANSITIONS,
    Applicability,
    CertificateCheck,
    CertificateOutcome,
    CertificateResult,
    CheckStatus,
    CustomObjective,
    HessianStrategy,
    ObjectiveBackend,
    ObjectiveCertificate,
    ObjectiveKind,
    ObjectiveStatus,
    ObjectiveTemplate,
    ResponseKind,
    SamplingSpec,
    YDomain,
    new_uuid7,
)

SAMPLING = SamplingSpec(
    n_points=1000, seed=20260818, y_range=(0.0, 1e7), f_range=(-20.0, 20.0),
    w_range=(1e-3, 1e4),
)


def _battery(names: tuple[str, ...] = OBJECTIVE_CERTIFICATE_CHECKS) -> tuple[CertificateCheck, ...]:
    """A passing check per name — §4.7's nine unless a test asks for something else."""
    return tuple(
        CertificateCheck(name=name, status=CheckStatus.PASS, detail=f"{name} ran")
        for name in names
    )


def _certificate(checks: tuple[CertificateCheck, ...]) -> ObjectiveCertificate:
    return ObjectiveCertificate(
        id=new_uuid7(),
        custom_objective_id=new_uuid7(),
        objective_version=3,
        certified_at=_datetime.datetime(2026, 8, 18, tzinfo=_datetime.UTC),
        result=CertificateResult(
            checks=checks,
            sampling=SAMPLING,
            overall=CertificateResult.outcome_of(checks),
            library_versions={"numpy": "2.3.0"},
        ),
    )


def _objective(
    template: ObjectiveTemplate = ObjectiveTemplate.TWEEDIE,
    params: dict[str, int | float] | None = None,
    **kwargs: object,
) -> CustomObjective:
    return CustomObjective(
        id=new_uuid7(),
        slug="burning-cost-tweedie",
        version=1,
        template=template,
        params={"p": 1.4} if params is None else params,
        applicability=TEMPLATE_APPLICABILITY[template],
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.mark.req("FR-142")
def test_a_template_objective_is_the_artifact_a_model_can_reference() -> None:
    objective = _objective()
    assert objective.kind is ObjectiveKind.TEMPLATE
    assert objective.status is ObjectiveStatus.DRAFT
    assert objective.hessian_strategy is HessianStrategy.CLIP_TO_MIN


SPEC_LOSS = "w * where(exp(f) < y, w_under, w_over) * (y - exp(f)) ** 2"


def _expression_fields(**overrides: object) -> dict[str, object]:
    """`02` §4.6's example `expression` objective, as keyword arguments."""
    fields: dict[str, object] = {
        "kind": ObjectiveKind.EXPRESSION,
        "bound_symbols": ["y", "f", "w"],
        "parameters": [
            {"name": "w_under", "type": "float", "default": 2.0, "min": 1.0, "max": 10.0},
            {"name": "w_over", "type": "float", "default": 1.0, "min": 0.1, "max": 10.0},
        ],
        "loss": SPEC_LOSS,
        "derived": {
            "gradient": "where(y > exp(f), 2*w*w_under*(exp(f) - y)*exp(f), "
            "2*w*w_over*(exp(f) - y)*exp(f))",
            "hessian": "where(y > exp(f), 2*w*w_under*(2*exp(f) - y)*exp(f), "
            "2*w*w_over*(2*exp(f) - y)*exp(f))",
            "derivation_tool": "sympy",
            "derivation_version": "1.14.0",
            "derived_at": _datetime.datetime(2026, 8, 14, 11, 2, tzinfo=_datetime.UTC),
        },
        "applicability": Applicability(
            responses=frozenset({ResponseKind.BURNING_COST, ResponseKind.CLAIM_SEVERITY}),
            backends=frozenset({ObjectiveBackend.XGBOOST, ObjectiveBackend.LIGHTGBM}),
            offset_required=False,
            y_domain=YDomain(min_inclusive=0),
        ),
    }
    fields.update(overrides)
    return fields


def _expression(**overrides: object) -> CustomObjective:
    return CustomObjective(
        id=new_uuid7(),
        slug="asymmetric-burning-cost",
        version=1,
        **_expression_fields(**overrides),  # type: ignore[arg-type]
    )


@pytest.mark.req("FR-144")
def test_the_spec_example_expression_objective_validates() -> None:
    objective = _expression()
    assert objective.kind is ObjectiveKind.EXPRESSION
    assert objective.template is None
    assert objective.loss == SPEC_LOSS
    assert objective.derived is not None
    assert objective.derived.derivation_version == "1.14.0"
    assert [p.name for p in objective.parameters or ()] == ["w_under", "w_over"]


@pytest.mark.req("FR-144")
def test_an_expression_objective_may_be_a_draft_with_no_derived_block() -> None:
    assert _expression(derived=None).derived is None


@pytest.mark.req("FR-144")
def test_a_template_objective_has_none_of_the_expression_fields() -> None:
    template = _objective()
    assert (template.bound_symbols, template.parameters, template.loss, template.derived) == (
        None,
        None,
        None,
        None,
    )


@pytest.mark.req("FR-144")
def test_a_template_with_an_expression_loss_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="a template objective carries no loss"):
        _objective(loss=SPEC_LOSS)


@pytest.mark.req("FR-144")
def test_an_expression_with_a_template_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="an expression objective names no template"):
        _expression(template=ObjectiveTemplate.TWEEDIE)


@pytest.mark.req("FR-144")
def test_an_expression_with_a_derived_block_and_no_loss_is_refused() -> None:
    with pytest.raises(
        pydantic.ValidationError, match="an expression objective has no loss to derive from"
    ):
        _expression(loss=None)


@pytest.mark.req("FR-145")
def test_an_expression_loss_over_2000_characters_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="at most 2000 characters"):
        _expression(loss="y + " * 500 + "w")


@pytest.mark.req("FR-144")
def test_an_expression_parameter_default_outside_its_range_is_refused() -> None:
    bad = [{"name": "w_under", "type": "float", "default": 20.0, "min": 1.0, "max": 10.0}]
    with pytest.raises(pydantic.ValidationError, match="min <= default <= max"):
        _expression(parameters=bad)


@pytest.mark.req("FR-143")
def test_every_shipped_template_has_a_parameter_row_and_an_applicability_block() -> None:
    """§4.5's table, checked against the enum rather than trusted to match it."""
    assert set(TEMPLATE_PARAMETERS) == set(ObjectiveTemplate)
    assert set(TEMPLATE_APPLICABILITY) == set(ObjectiveTemplate)


@pytest.mark.req("FR-143")
@pytest.mark.parametrize("template", list(ObjectiveTemplate))
def test_every_template_builds_from_its_own_defaults_where_it_has_them(
    template: ObjectiveTemplate,
) -> None:
    params = {
        parameter.name: parameter.default
        for parameter in TEMPLATE_PARAMETERS[template]
        if parameter.default is not None
    }
    required = [p for p in TEMPLATE_PARAMETERS[template] if p.default is None]
    for parameter in required:
        params[parameter.name] = 100_000 if parameter.kind == "money_minor" else 0.5
    objective = _objective(template, params)  # type: ignore[arg-type]
    assert objective.template is template


@pytest.mark.req("FR-143")
def test_a_parameter_the_template_does_not_take_is_refused_by_name() -> None:
    """The message names the template and what it takes, never the caller's key (the 422
    builder adds a well-formed key; `test_validation_error_sinks.py`)."""
    with pytest.raises(pydantic.ValidationError, match="does not take a key in params") as caught:
        _objective(ObjectiveTemplate.ASYMMETRIC_SQUARED, {"w_overs": 2.0})
    assert "w_overs" not in str(caught.value.errors()[0]["ctx"]["error"])
    assert "'w_under, w_over'" in str(caught.value.errors()[0]["ctx"]["error"])


@pytest.mark.req("FR-143")
def test_a_required_parameter_with_no_default_cannot_be_omitted() -> None:
    with pytest.raises(pydantic.ValidationError, match="requires 'delta'"):
        _objective(ObjectiveTemplate.HUBER, {})


@pytest.mark.req("FR-143")
def test_a_parameter_outside_its_declared_range_is_refused() -> None:
    """`tweedie.p ∈ (1, 2)` **exclusive** — §4.5 says so, and `p = 2` is Gamma."""
    with pytest.raises(pydantic.ValidationError, match=r"less than '2\.0'"):
        _objective(ObjectiveTemplate.TWEEDIE, {"p": 2.0})
    with pytest.raises(pydantic.ValidationError, match=r"greater than '1\.0'"):
        _objective(ObjectiveTemplate.TWEEDIE, {"p": 1.0})
    # The value that was sent is not in the message; only the bound is.
    with pytest.raises(pydantic.ValidationError) as caught:
        _objective(ObjectiveTemplate.TWEEDIE, {"p": 2.987654})
    assert "2.987654" not in str(caught.value.errors()[0]["ctx"]["error"])


@pytest.mark.req("FR-143")
def test_a_money_parameter_given_as_a_float_is_refused() -> None:
    """`CLAUDE.md` §7. A cap in pounds beside amounts in pence is wrong by a hundred."""
    with pytest.raises(pydantic.ValidationError, match="integer minor units"):
        _objective(ObjectiveTemplate.CAPPED_GAMMA, {"cap": 25_000.0})
    assert _objective(ObjectiveTemplate.CAPPED_GAMMA, {"cap": 2_500_000}).params["cap"] == 2_500_000


@pytest.mark.req("FR-143")
def test_the_money_refusal_names_the_rule_and_cites_no_section_number() -> None:
    """Runtime text names the rule it enforces. A section number of the contributor file
    moves without any code changing, and a message that names one is then wrong unnoticed."""
    with pytest.raises(pydantic.ValidationError) as caught:
        _objective(ObjectiveTemplate.CAPPED_GAMMA, {"cap": 25_000.0})
    message = str(caught.value.errors()[0]["ctx"]["error"])
    assert "integer minor units, never a float" in message
    assert "§" not in message
    assert "CLAUDE.md" not in message


@pytest.mark.req("FR-153")
def test_an_author_may_narrow_applicability() -> None:
    template = TEMPLATE_APPLICABILITY[ObjectiveTemplate.HUBER]
    narrowed = Applicability(
        responses=frozenset({ResponseKind.BURNING_COST}),
        backends=frozenset({ObjectiveBackend.XGBOOST}),
        y_domain=YDomain(min_inclusive=0.0, max_inclusive=1e7),
    )
    assert narrowed.is_within(template)
    objective = CustomObjective(
        id=new_uuid7(), slug="robust-bc", version=1, template=ObjectiveTemplate.HUBER,
        params={"delta": 500_000}, applicability=narrowed,
    )
    assert objective.applicability.responses == frozenset({ResponseKind.BURNING_COST})


@pytest.mark.req("FR-153")
def test_an_author_may_not_widen_applicability_beyond_the_template() -> None:
    """Gamma's loss is `y/μ + f`. On a count response that is `inf` most rows."""
    wider = Applicability(
        responses=frozenset({ResponseKind.CLAIM_SEVERITY, ResponseKind.CLAIM_COUNT}),
        backends=frozenset({ObjectiveBackend.XGBOOST}),
        y_domain=YDomain(min_exclusive=0.0),
    )
    with pytest.raises(pydantic.ValidationError, match="wider than template"):
        CustomObjective(
            id=new_uuid7(), slug="gamma-everywhere", version=1,
            template=ObjectiveTemplate.GAMMA, applicability=wider,
        )


@pytest.mark.req("FR-153")
def test_relaxing_an_exclusive_bound_to_an_inclusive_one_is_a_widening() -> None:
    """`y ≥ 0` admits the one value `y > 0` excludes, and it is the value Gamma diverges at."""
    assert not YDomain(min_inclusive=0.0).is_within(YDomain(min_exclusive=0.0))
    assert YDomain(min_exclusive=0.0).is_within(YDomain(min_inclusive=0.0))


@pytest.mark.req("FR-153")
def test_an_applicability_naming_nothing_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="names no responses"):
        Applicability(responses=frozenset(), backends=frozenset({ObjectiveBackend.XGBOOST}))
    with pytest.raises(pydantic.ValidationError, match="names no backends"):
        Applicability(responses=frozenset({ResponseKind.CLAIM_COUNT}), backends=frozenset())


@pytest.mark.req("FR-146")
def test_a_status_past_draft_without_a_certificate_is_refused() -> None:
    with pytest.raises(pydantic.ValidationError, match="with no certificate"):
        _objective(status=ObjectiveStatus.CERTIFIED)
    assert _objective(
        status=ObjectiveStatus.CERTIFIED, certificate_id=new_uuid7()
    ).status is ObjectiveStatus.CERTIFIED


@pytest.mark.req("FR-146")
def test_an_objective_deprecated_from_draft_needs_no_certificate() -> None:
    """`draft → deprecated` is an edge: an objective abandoned before certification."""
    assert _objective(status=ObjectiveStatus.DEPRECATED).certificate_id is None


@pytest.mark.req("FR-163")
def test_the_lifecycle_has_no_edge_that_skips_certification_or_review() -> None:
    assert ObjectiveStatus.APPROVED not in VALID_OBJECTIVE_TRANSITIONS[ObjectiveStatus.DRAFT]
    assert ObjectiveStatus.APPROVED not in VALID_OBJECTIVE_TRANSITIONS[ObjectiveStatus.CERTIFIED]
    assert VALID_OBJECTIVE_TRANSITIONS[ObjectiveStatus.DEPRECATED] == frozenset()


@pytest.mark.req("FR-163")
def test_a_review_decision_returns_an_objective_to_certified_not_to_draft() -> None:
    """A review does not withdraw a certificate, so it cannot return one to `draft`.

    The same reasoning `VALID_MODEL_TRANSITIONS` records for `review → fitted`.
    """
    back = VALID_OBJECTIVE_TRANSITIONS[ObjectiveStatus.REVIEW]
    assert ObjectiveStatus.CERTIFIED in back
    assert ObjectiveStatus.DRAFT not in back


@pytest.mark.req("FR-146")
def test_a_certificate_verdict_its_checks_contradict_is_refused() -> None:
    checks = (
        CertificateCheck(name="analytic_vs_numeric_gradient", status=CheckStatus.PASS,
                         detail="max relative error 8.9e-7"),
        CertificateCheck(name="finiteness", status=CheckStatus.FAILED,
                         detail="NaN gradient at y=0"),
    )
    with pytest.raises(pydantic.ValidationError, match="cannot be allowed to say different"):
        CertificateResult(
            checks=checks, sampling=SAMPLING, overall=CertificateOutcome.CERTIFIED
        )
    assert CertificateResult(
        checks=checks, sampling=SAMPLING, overall=CertificateOutcome.FAILED
    ).overall is CertificateOutcome.FAILED


@pytest.mark.req("FR-152")
def test_a_violated_convexity_check_is_a_finding_and_not_a_failure() -> None:
    """FR-152: a non-convex loss is legitimate, flagged, and carried to an approver."""
    checks = (
        CertificateCheck(name="convexity", status=CheckStatus.VIOLATED,
                         detail="hessian < 0 wherever exp(f) < y/2"),
    )
    assert CertificateResult.outcome_of(checks) is CertificateOutcome.CERTIFIED_WITH_FINDINGS


@pytest.mark.req("FR-148")
def test_a_check_must_say_what_it_found() -> None:
    """FR-148 makes a discontinuity a reported finding; an empty detail reports none."""
    with pytest.raises(pydantic.ValidationError):
        CertificateCheck(name="branch_discontinuity", status=CheckStatus.WARN, detail="")


@pytest.mark.req("FR-146")
def test_a_certificate_over_a_coarse_grid_is_refused() -> None:
    """The published contract's floor of 1 000 points, at the type (2026-08-18).

    An empty grid is refused above because every check passes over no points. A grid of
    ten fails the same way more quietly: §4.7's convexity and scale checks report a share
    of sampled points, and a share of ten is a number that looks like evidence.
    """
    with pytest.raises(pydantic.ValidationError, match="greater than or equal to 1000"):
        SamplingSpec(
            n_points=10, seed=1, y_range=(0.0, 1e7), f_range=(-20.0, 20.0),
            w_range=(1e-3, 1e4),
        )


@pytest.mark.req("FR-146")
def test_a_certificate_over_an_empty_grid_is_refused() -> None:
    """Every check passes over no points, and the certificate would say `certified`."""
    with pytest.raises(pydantic.ValidationError, match="samples nothing"):
        SamplingSpec(
            n_points=1000, seed=1, y_range=(0.0, 0.0), f_range=(-20.0, 20.0),
            w_range=(1e-3, 1e4),
        )


@pytest.mark.req("FR-146")
def test_the_persisted_certificate_pins_the_objective_version_it_certified() -> None:
    certificate = _certificate(_battery())
    assert certificate.objective_version == 3
    assert certificate.result.overall is CertificateOutcome.CERTIFIED


@pytest.mark.req("FR-158")
def test_the_full_nine_check_battery_is_accepted() -> None:
    """The positive control for the two refusals below — nine names, each once."""
    certificate = _certificate(_battery())
    assert len(certificate.result.checks) == 9
    assert {check.name for check in certificate.result.checks} == set(
        OBJECTIVE_CERTIFICATE_CHECKS
    )


@pytest.mark.req("FR-158")
def test_an_objective_certificate_short_of_its_battery_is_refused() -> None:
    """FR-158: a short battery is a failure of the run, not a smaller certificate.

    Before 2026-08-24 this passed. `CertificateResult` carried `min_length=1` and nothing
    above it counted, so a certificate of one check was a well-formed artifact an approver
    would read as §4.7's nine.
    """
    with pytest.raises(pydantic.ValidationError, match="missing"):
        _certificate(_battery(("finiteness",)))


@pytest.mark.req("FR-158")
def test_nine_checks_with_one_name_wrong_is_refused() -> None:
    """The count is right and the evidence is not — which is why the *names* are asserted.

    `branch_discontinuity` is dropped and `finiteness` run twice: nine rows, and FR-148's
    discontinuity scan never ran.
    """
    names = tuple(
        "finiteness" if name == "branch_discontinuity" else name
        for name in OBJECTIVE_CERTIFICATE_CHECKS
    )
    assert len(names) == 9
    with pytest.raises(pydantic.ValidationError) as raised:
        _certificate(_battery(names))
    assert "must carry every required check" in str(raised.value)
    assert "branch_discontinuity" not in str(raised.value), "the message names no submitted value"


@pytest.mark.req("FR-158")
def test_a_check_name_outside_the_battery_is_refused() -> None:
    """A misspelling is not a tenth check; nine names is a closed set."""
    names = (*OBJECTIVE_CERTIFICATE_CHECKS[:8], "smoke_fitt")
    with pytest.raises(pydantic.ValidationError, match="carries a check outside its battery"):
        _certificate(_battery(names))


@pytest.mark.req("FR-158")
def test_a_check_run_twice_beside_the_full_battery_is_refused() -> None:
    """Every required check is present and one runs twice: the duplicate alone is the refusal."""
    names = (*OBJECTIVE_CERTIFICATE_CHECKS, "finiteness")
    with pytest.raises(pydantic.ValidationError, match="must carry each required check once"):
        _certificate(_battery(names))


@pytest.mark.req("FR-158")
@pytest.mark.req("FR-151")
def test_battery_accepts_the_symbolic_pair_for_an_expression_certificate() -> None:
    """FR-151: `symbolic_vs_numeric` substitutes for `analytic_vs_numeric`, and every other
    check is shared: the second battery is the first with its first two names swapped."""
    assert OBJECTIVE_CERTIFICATE_CHECKS_SYMBOLIC[:2] == (
        "symbolic_vs_numeric_gradient",
        "symbolic_vs_numeric_hessian",
    )
    assert OBJECTIVE_CERTIFICATE_CHECKS_SYMBOLIC[2:] == OBJECTIVE_CERTIFICATE_CHECKS[2:]
    certificate = _certificate(_battery(OBJECTIVE_CERTIFICATE_CHECKS_SYMBOLIC))
    assert len(certificate.result.checks) == 9


@pytest.mark.req("FR-158")
def test_battery_refuses_a_certificate_that_mixes_the_two_pairs() -> None:
    """One `analytic_*` and one `symbolic_*` name: nine rows, and neither battery."""
    names = (
        "symbolic_vs_numeric_gradient",
        "analytic_vs_numeric_hessian",
        *OBJECTIVE_CERTIFICATE_CHECKS[2:],
    )
    assert len(names) == 9
    with pytest.raises(pydantic.ValidationError) as raised:
        _certificate(_battery(names))
    assert "carries a check outside its battery" in str(raised.value)


@pytest.mark.req("FR-158")
def test_battery_refuses_a_symbolic_certificate_short_of_nine() -> None:
    with pytest.raises(pydantic.ValidationError, match="missing"):
        _certificate(_battery(OBJECTIVE_CERTIFICATE_CHECKS_SYMBOLIC[:8]))


@pytest.mark.req("FR-143")
def test_the_patterns_hold_every_value_the_module_names_in_a_message() -> None:
    """The messages carry a template, a parameter name, a list of names and a bound through
    `identifier`; each is module data, and a value outside its pattern would turn that
    refusal generic. A parameter added later is held here."""
    import re

    from model_schema.objectives import (
        BOUND_PATTERN,
        NAME_LIST_PATTERN,
        PARAMETER_NAME_PATTERN,
        TEMPLATE_NAME_PATTERN,
    )

    for template, parameters in TEMPLATE_PARAMETERS.items():
        assert re.fullmatch(TEMPLATE_NAME_PATTERN, template.value), template
        if parameters:
            assert re.fullmatch(NAME_LIST_PATTERN, ", ".join(p.name for p in parameters))
        for parameter in parameters:
            assert re.fullmatch(PARAMETER_NAME_PATTERN, parameter.name), parameter.name
            for bound in (parameter.minimum, parameter.maximum):
                if bound is not None:
                    assert re.fullmatch(BOUND_PATTERN, repr(float(bound))), bound


@pytest.mark.req("FR-143")
def test_unknown_parameter_names_drops_a_malformed_key_and_keeps_a_well_formed_one() -> None:
    from model_schema.objectives import unknown_parameter_keys, unknown_parameter_names

    params = {"w_under": 1.0, "w_overs": 2.0, "SENTINEL key<>": 3.0}
    template = ObjectiveTemplate.ASYMMETRIC_SQUARED
    assert unknown_parameter_names(template, params) == ["w_overs"]
    # The validators use the full set: a malformed key is unknown too.
    assert unknown_parameter_keys(template, params) == ["SENTINEL key<>", "w_overs"]
