"""FR-127, FR-189, FR-240: a model's loss treatment is priced through one declaration.

The book is synthetic: 48 rows, 3 age bands of 16, each band 14 attritional claims plus 2
claims of 13784. The cap is 10000, and the book's uncapped / capped total is 174064 / 151360
= 1.15 exactly. The band sums and means are the only given figures; how the attritional
claims split inside a band (band 1 is `[1450] * 13 + [1460]`, bands 2 and 3 are
`[2537] * 13 + [2544]`) is this fixture's own choice.

The three fitted models are frozen in `fixtures/loss_route/models.json`, so the
coefficients are byte-identical on every run and a price is deterministic arithmetic on
them. The four Bundles beside it were compiled before any guard existed. A separate test
(`test_the_fit_*`) fits the book and is the one exposed to the solver.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from uuid import uuid4

import polars as pl
import pytest
from test_rating_glm_model_call import DATASET, GlmWorld
from test_rating_purpose_mount_model_call_checks import _Mounting, _pinned, _split

from model_schema import (
    Banding,
    BandingMethod,
    Factor,
    FactorType,
    GlmSpec,
    OffsetSpec,
    PerilStructure,
)
from model_schema.modelling import LossTreatment
from model_schema.perils import LargeLossTreatment, PerilComponent, PerilMethod
from model_schema.rating import RatingVersion
from model_schema.refs import ArtifactRef, BlobRef
from pricing_core.modelling import fit_glm
from pricing_core.modelling.loss_treatment import check_loss_treatment_route
from pricing_core.rating.compile import (
    Bundle,
    ResolvedArtifact,
    bundle_hash,
    check_bundle_loss_treatments,
    compile_bundle,
)
from pricing_core.rating.runtime import MODEL_CALL_ERROR_KEY, load_bundle
from pricing_core.safe_error import CodedError

FIXTURES = Path(__file__).parent / "fixtures" / "loss_route"
EVID = {"sha256": "b" * 64, "bytes": 10, "media_type": "application/json"}
STRUCTURE_REF = "peril_structure:probe-perils@1"
ROW = {"driver_age": 25, "exposure_years": 1.0}

# The two prices the structure route and the uncapped direct pin give, as the engine's exact
# channel prints them (`__exact__<name>`), asserted string to string.
PRICE_STRUCTURE_AGREEING = "1267.560546874996"
PRICE_UNCAPPED_DIRECT = "2992.374999999996"
PRICE_CAPPED_DIRECT = "2519.374999999991"

HASH_CAPPED_DIRECT = "sha256:60a451613a567d248b076ae5f671847ca34111be46ea26eeae2f6594d0deb1a2"
HASH_CAPPED_STRUCTURE = "sha256:fcf53adab344dca221458f365b87098cf16e2450de756db942b8901a2bfe745c"


def _models() -> dict[str, dict[str, Any]]:
    models: dict[str, dict[str, Any]] = json.loads((FIXTURES / "models.json").read_text())
    return models


class Resolver:
    """Resolves the algorithm, one structure and the three frozen models."""

    def __init__(self, algorithm: dict[str, Any], structure: dict[str, Any] | None = None) -> None:
        self.algorithm, self.structure, self.models = algorithm, structure, _models()

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        if ref.type == "rating_algorithm":
            return ResolvedArtifact(status="no_maturity_concept", payload=self.algorithm)
        if ref.type == "peril_structure":
            assert self.structure is not None
            return ResolvedArtifact(status="approved", payload=self.structure)
        m = self.models[str(ref)]
        return ResolvedArtifact(
            status="approved",
            payload=m["payload"],
            factors=tuple(Factor.model_validate(f) for f in m["factors"]),
            bandings=tuple(Banding.model_validate(b) for b in m["bandings"]),
        )


def algorithm(*, exposure: bool = False, **step: Any) -> dict[str, Any]:
    call: dict[str, Any] = {
        "step_id": "s_rp",
        "type": "model_call",
        "label": "Risk",
        "mode": "exact",
        "feature_map": {"driver_age": "age_years"},
        "consumes": ["driver_age"],
        "produces": ["risk"],
        "result_type": "decimal",
        **step,
    }
    inputs = [{"name": "driver_age", "type": "int", "nullable": False, "min": 17, "max": 99}]
    steps: list[dict[str, Any]] = [
        {
            "step_id": "s_age",
            "type": "input",
            "label": "Age",
            "input_name": "driver_age",
            "on_missing": "error",
            "produces": "driver_age",
        }
    ]
    if exposure:
        inputs.append({"name": "exposure_years", "type": "decimal", "nullable": False})
        steps.append(
            {
                "step_id": "s_exp",
                "type": "input",
                "label": "Exp",
                "input_name": "exposure_years",
                "on_missing": "error",
                "produces": "exposure_years",
            }
        )
        call["feature_map"] = {"driver_age": "age_years", "exposure_years": "exposure_years"}
        call["consumes"] = ["driver_age", "exposure_years"]
    steps += [
        call,
        {
            "step_id": "s_out",
            "type": "output",
            "label": "Risk",
            "output_name": "risk_out",
            "rounding": {"mode": "half_even", "dp": 6},
            "consumes": ["risk"],
        },
    ]
    return {
        "slug": "probe",
        "version": 1,
        "input_contract": inputs,
        "outputs": [{"name": "risk_out", "type": "decimal", "required": True}],
        "steps": steps,
        "sub_graphs": [],
    }


def version(models: list[str]) -> RatingVersion:
    return RatingVersion.model_validate(
        {
            "id": str(uuid4()),
            "workspace_id": str(uuid4()),
            "slug": "probe",
            "version": 1,
            "status": "draft",
            "dataset_version_id": str(uuid4()),
            "model_ref": models[0],
            "created_at": "2026-11-22T12:00:00Z",
            "created_by": str(uuid4()),
            "updated_at": "2026-11-22T12:00:00Z",
            "algorithm_ref": "rating_algorithm:probe@1",
            "pins": {
                "rate_tables": [],
                "models": models,
                "reference_tables": [],
                "custom_objectives": [],
            },
            "model_reference_mode": "exact",
        }
    )


def large_loss(kind: str, cap: int | None = None, loading: str | None = None) -> LargeLossTreatment:
    if kind == "none":
        return LargeLossTreatment.model_validate({"kind": "none"})
    return LargeLossTreatment.model_validate(
        {"kind": kind, "cap_minor": cap, "restoration_loading": loading, "evidence_blob": EVID}
    )


def structure(severity: str, ll: LargeLossTreatment) -> dict[str, Any]:
    return PerilStructure(
        id=uuid4(),
        slug="probe-perils",
        version=1,
        perils=(
            PerilComponent(
                peril="AD",
                method=PerilMethod.FREQUENCY_SEVERITY,
                frequency_model=ArtifactRef.model_validate("model:freq@1"),
                severity_model=ArtifactRef.model_validate(severity),
                large_loss=ll,
            ),
        ),
        created_at=datetime(2026, 11, 22, tzinfo=UTC),
    ).model_dump(mode="json")


async def price(algo: dict[str, Any], pins: list[str], st: dict[str, Any] | None = None) -> str:
    bundle = await compile_bundle(version(pins), Resolver(algo, st))
    return await _score(bundle)


async def _score(bundle: Bundle) -> str:
    out = await load_bundle(bundle).decision.async_evaluate(ROW)
    result = out["result"]
    assert MODEL_CALL_ERROR_KEY not in result, result
    return str(result["__exact__risk"])


def structure_algorithm() -> dict[str, Any]:
    return algorithm(exposure=True, peril_structure_ref=STRUCTURE_REF)


# --- the exact prices (these hold before and after the guard) -------------------------------


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-127")
async def test_a_structure_that_states_the_models_treatment_prices_to_the_digit() -> None:
    st = structure("model:sev-capped@1", large_loss("capped", 10000, "1.15"))
    assert await price(structure_algorithm(), [STRUCTURE_REF], st) == PRICE_STRUCTURE_AGREEING


@pytest.mark.req("FR-240")
async def test_a_direct_pin_of_an_untreated_model_prices_to_the_digit() -> None:
    got = await price(algorithm(model_ref="model:sev-uncapped@1"), ["model:sev-uncapped@1"])
    assert got == PRICE_UNCAPPED_DIRECT


# --- a stored Bundle prices as before ------------------------------------------------------


@pytest.mark.req("FR-239")
@pytest.mark.parametrize(
    ("name", "expected", "content_hash"),
    [
        ("a_direct_capped", PRICE_CAPPED_DIRECT, HASH_CAPPED_DIRECT),
        ("iii_capped_structure", PRICE_STRUCTURE_AGREEING, HASH_CAPPED_STRUCTURE),
    ],
)
async def test_a_stored_bundle_prices_and_hashes_as_it_did(
    name: str, expected: str, content_hash: str
) -> None:
    bundle = Bundle.model_validate(json.loads((FIXTURES / f"{name}.bundle.json").read_text()))
    assert bundle.content_hash == content_hash
    assert bundle_hash(bundle.graph, bundle.pins, bundle.purpose_graphs) == content_hash
    assert await _score(bundle) == expected


# --- the fit ---------------------------------------------------------------------------------


def _book() -> pl.DataFrame:
    attritional = {0: [1450] * 13 + [1460], 1: [2537] * 13 + [2544], 2: [2537] * 13 + [2544]}
    rows = []
    for band in range(3):
        for i in range(16):
            sev = attritional[band][i] if i < 14 else 13784
            rows.append(
                {
                    "driver_age": float(20 + 20 * band + i),
                    "exposure_years": 1.0,
                    "claim_count": 1.0 if i < 7 else 0.0,
                    "severity_minor": float(sev),
                }
            )
    return pl.DataFrame(rows)


def _fit(
    slug: str,
    response: str,
    family: Literal["poisson", "gamma"],
    offset: OffsetSpec,
    lt: LossTreatment | None,
) -> float:
    banding = Banding(
        id=uuid4(),
        slug="age-steps",
        dataset_id=DATASET,
        version=1,
        column="driver_age",
        method=BandingMethod.MANUAL,
        boundaries=(17.0, 38.0, 58.0, 100.0),
        labels=("17-37", "38-57", "58+"),
    )
    age = Factor(
        id=uuid4(),
        slug="age_years",
        dataset_id=DATASET,
        version=1,
        type=FactorType.BANDING,
        source_columns=("driver_age",),
        banding_id=banding.id,
    )
    kw: dict[str, Any] = {"loss_treatment": lt} if lt else {}
    spec = GlmSpec(
        model_family_slug=slug,
        dataset_version_id=DATASET,
        response_column=response,
        offset=offset,
        factors=(age.id,),
        family=family,
        link="log",
        **kw,
    )
    fit = fit_glm(_book(), spec, [age], bandings={banding.id: banding})
    world = GlmWorld(spec, fit.result, (age,), (banding,), ())
    return float(predict_glm_row(world))


def predict_glm_row(world: GlmWorld) -> float:
    return float(world.predict(driver_age=25.0, exposure_years=1.0))


@pytest.mark.req("FR-127")
def test_the_fit_gives_the_three_age_25_predictions() -> None:
    capped = LossTreatment(
        kind="capped",
        cap_minor=10000,
        restoration_loading=1.15,
        evidence_blob=BlobRef.model_validate(EVID),
    )
    assert _fit("sev-capped", "severity_minor", "gamma", OffsetSpec(), capped) == pytest.approx(
        2519.375, abs=1e-9
    )
    assert _fit("sev-uncapped", "severity_minor", "gamma", OffsetSpec(), None) == pytest.approx(
        2992.375, abs=1e-9
    )
    freq = _fit(
        "freq",
        "claim_count",
        "poisson",
        OffsetSpec(kind="log_column", column="exposure_years"),
        None,
    )
    assert freq == pytest.approx(0.4375, abs=1e-9)


# --- compile refuses a treated model unless a structure states the same treatment -------------


async def refused(algo: dict[str, Any], pins: list[str], st: dict[str, Any] | None = None) -> str:
    with pytest.raises(CodedError) as caught:
        await compile_bundle(version(pins), Resolver(algo, st))
    return str(caught.value)


@pytest.mark.req("FR-127")
@pytest.mark.req("FR-240")
async def test_a_direct_pin_of_a_treated_model_is_refused_by_name() -> None:
    text = await refused(algorithm(model_ref="model:sev-capped@1"), ["model:sev-capped@1"])
    assert text.startswith("LOSS_TREATMENT_DIRECT_PIN: ")
    assert "model:sev-capped@1" in text
    assert "'s_rp'" in text


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
async def test_a_structure_of_kind_none_over_a_treated_model_is_refused() -> None:
    st = structure("model:sev-capped@1", large_loss("none"))
    text = await refused(structure_algorithm(), [STRUCTURE_REF], st)
    assert text.startswith("LOSS_TREATMENT_MISMATCH: ")
    assert "'AD'" in text
    assert STRUCTURE_REF in text
    assert "model:sev-capped@1" in text
    assert "(kind differs)" in text


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
async def test_a_structure_with_another_cap_is_refused() -> None:
    st = structure("model:sev-capped@1", large_loss("capped", 20000, "1.40"))
    text = await refused(structure_algorithm(), [STRUCTURE_REF], st)
    assert text.startswith("LOSS_TREATMENT_MISMATCH: ")
    assert "model:sev-capped@1" in text
    assert "(cap_minor differs)" in text


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
async def test_a_structure_with_another_loading_is_refused() -> None:
    st = structure("model:sev-capped@1", large_loss("capped", 10000, "1.40"))
    text = await refused(structure_algorithm(), [STRUCTURE_REF], st)
    assert text.startswith("LOSS_TREATMENT_MISMATCH: ")
    assert "model:sev-capped@1" in text
    assert "(restoration_loading differs)" in text


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
async def test_a_capped_structure_over_models_that_declare_no_treatment_is_refused() -> None:
    st = structure("model:sev-uncapped@1", large_loss("capped", 10000, "1.15"))
    text = await refused(structure_algorithm(), [STRUCTURE_REF], st)
    assert text.startswith("LOSS_TREATMENT_MISMATCH: ")
    assert "model:sev-uncapped@1" in text
    assert "(kind differs)" in text


@pytest.mark.req("FR-240")
@pytest.mark.req("FR-218")
async def test_a_direct_pin_in_a_purpose_graph_only_is_refused() -> None:
    base, fragment = _split(algorithm(model_ref="model:sev-capped@1"))
    resolver = _Mounting(Resolver(base), base, fragment)
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_DIRECT_PIN: ") as caught:
        await compile_bundle(_pinned(version(["model:sev-capped@1"])), resolver)
    assert "model:sev-capped@1" in str(caught.value)


class OffsetResolver(Resolver):
    """`model:freq@1` takes `source` as its offset model."""

    def __init__(self, algo: dict[str, Any], source: str) -> None:
        super().__init__(algo)
        self.source = source

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        resolved = await super().resolve(ref)
        if str(ref) != "model:freq@1":
            return resolved
        payload = json.loads(json.dumps(resolved.payload))
        payload["spec"]["offset"] = {"kind": "model", "offset_model_ref": self.source}
        return resolved.model_copy(
            update={
                "payload": payload,
                "offset_source": await super().resolve(ArtifactRef.model_validate(self.source)),
            }
        )


@pytest.mark.req("FR-127")
@pytest.mark.req("FR-240")
async def test_a_treated_model_named_as_an_offset_is_refused() -> None:
    algo = algorithm(exposure=True, model_ref="model:freq@1")
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_DIRECT_PIN: ") as caught:
        await compile_bundle(version(["model:freq@1"]), OffsetResolver(algo, "model:sev-capped@1"))
    assert "model:freq@1" in str(caught.value)
    assert "model:sev-capped@1" in str(caught.value)


@pytest.mark.req("FR-240")
async def test_an_untreated_model_named_as_an_offset_compiles() -> None:
    algo = algorithm(exposure=True, model_ref="model:freq@1")
    await compile_bundle(version(["model:freq@1"]), OffsetResolver(algo, "model:sev-uncapped@1"))


# --- the guard's comparison, on its own ------------------------------------------------------


def _treatment(loading: float | None, cap: int = 10000) -> LossTreatment:
    return LossTreatment(
        kind="capped",
        cap_minor=cap,
        restoration_loading=loading,
        evidence_blob=BlobRef.model_validate(EVID),
    )


def _check(model_loading: float, structure_loading: str, cap: int = 10000) -> None:
    check_loss_treatment_route(
        "peril 'AD' of peril_structure:p@1",
        large_loss("capped", cap, structure_loading),
        [("model:m@1", _treatment(model_loading))],
        exposure_column=None,
    )


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    ("model_loading", "structure_loading"),
    [(1.15, "1.15"), (1.15, "1.150"), (1.0, "1"), (1.0, "1.00"), (1.043, "1.043")],
)
def test_loadings_that_are_equal_as_decimals_agree(
    model_loading: float, structure_loading: str
) -> None:
    _check(model_loading, structure_loading)


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    ("model_loading", "structure_loading"),
    [
        (1.1500000000000001, "1.15"),
        (1.15, "1.15000000000000000001"),
        (1.1 + 0.05, "1.15"),
        (float("inf"), "1.15"),
        (0.9, "1"),
        (1.15, "1.40"),
    ],
)
def test_loadings_that_differ_as_decimals_are_a_mismatch(
    model_loading: float, structure_loading: str
) -> None:
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        _check(model_loading, structure_loading)
    assert "(restoration_loading differs)" in str(caught.value)
    for shown in ("1.15", "1.40", "1.1500000000000001", "0.9", "inf"):
        assert shown not in str(caught.value)


@pytest.mark.req("FR-127")
def test_a_model_loading_below_one_is_priced_by_no_route() -> None:
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_DIRECT_PIN: "):
        check_loss_treatment_route(
            "step 's'", None, [("model:m@1", _treatment(0.9))],
            exposure_column=None,
        )


# --- the arms of the guard, one test per arm (each fails under the arm's own mutation) --------


def _flat_loading() -> LargeLossTreatment:
    return LargeLossTreatment.model_validate(
        {"kind": "flat_loading", "loading_factor": "1.10", "evidence_blob": EVID}
    )


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_flat_loading_structure_over_untreated_models_is_accepted() -> None:
    refusal: str | None = None
    try:
        check_loss_treatment_route(
            "peril 'AD' of peril_structure:p@1",
            _flat_loading(),
            [("model:a@1", LossTreatment()), ("model:b@1", LossTreatment())],
            exposure_column=None,
        )
    except CodedError as exc:
        refusal = str(exc)
    assert refusal is None


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_flat_loading_structure_over_a_treated_model_is_a_mismatch() -> None:
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        check_loss_treatment_route(
            "peril 'AD' of peril_structure:p@1",
            _flat_loading(),
            [("model:a@1", _treatment(1.15)), ("model:b@1", LossTreatment())],
            exposure_column=None,
        )
    assert "(kind differs)" in str(caught.value)
    assert "model:a@1" in str(caught.value)


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_capped_structure_over_two_treated_models_is_a_mismatch() -> None:
    """Two components carrying the same treatment still do not state one declaration."""
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        check_loss_treatment_route(
            "peril 'AD' of peril_structure:p@1",
            large_loss("capped", 10000, "1.15"),
            [("model:a@1", _treatment(1.15)), ("model:b@1", _treatment(1.15))],
            exposure_column=None,
        )
    assert "model:a@1" in str(caught.value)
    assert "model:b@1" in str(caught.value)


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_large_loss_kind_the_guard_does_not_know_is_refused_not_priced() -> None:
    """A kind added to the enum and not to the `match` must be refused, never fall through."""

    class _Future(StrEnum):
        NEXT = "next_kind"

    unknown = SimpleNamespace(kind=_Future.NEXT)
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        check_loss_treatment_route(
            "peril 'AD' of peril_structure:p@1",
            unknown,  # type: ignore[arg-type]
            [("model:a@1", LossTreatment())],
            exposure_column=None,
        )
    assert "(kind differs)" in str(caught.value)


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
async def test_a_second_peril_that_does_not_state_its_models_treatment_is_refused() -> None:
    first = structure("model:sev-capped@1", large_loss("capped", 10000, "1.15"))
    second = PerilComponent(
        peril="TP",
        method=PerilMethod.FREQUENCY_SEVERITY,
        frequency_model=ArtifactRef.model_validate("model:freq@1"),
        severity_model=ArtifactRef.model_validate("model:sev-capped@1"),
        large_loss=large_loss("none"),
    ).model_dump(mode="json")
    first["perils"] = [*first["perils"], second]
    text = await refused(structure_algorithm(), [STRUCTURE_REF], first)
    assert text.startswith("LOSS_TREATMENT_MISMATCH: ")
    assert "'TP'" in text
    assert "'AD'" not in text


# --- the check on a stored Bundle reaches the purpose graphs and the offsets ------------------


@pytest.mark.req("FR-240")
async def test_a_stored_bundle_with_a_direct_pin_in_a_purpose_graph_only_is_refused() -> None:
    base, fragment = _split(algorithm(model_ref="model:sev-capped@1"))
    resolver = _Mounting(Resolver(base), base, fragment)
    bundle = await compile_bundle(
        _pinned(version(["model:sev-capped@1"])), resolver, check_loss_treatment=False
    )
    assert bundle.purpose_graphs, "the fixture must carry a purpose graph"
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_DIRECT_PIN: ") as caught:
        check_bundle_loss_treatments(bundle)
    assert "model:sev-capped@1" in str(caught.value)


@pytest.mark.req("FR-240")
async def test_a_stored_bundle_whose_model_names_a_treated_offset_is_refused() -> None:
    algo = algorithm(exposure=True, model_ref="model:freq@1")
    bundle = await compile_bundle(
        version(["model:freq@1"]),
        OffsetResolver(algo, "model:sev-capped@1"),
        check_loss_treatment=False,
    )
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_DIRECT_PIN: ") as caught:
        check_bundle_loss_treatments(bundle)
    assert "model:freq@1 (offset)" in str(caught.value)


# -- `separate_model` (FR-189 as amended for Work #1507, slice 5) ------------------------------
#
# The base model is stopped at the attachment (a `capped` treatment whose cap is the attachment)
# and the excess model is an `excess` model with the same attachment and the same limit. Each
# cause is `LOSS_TREATMENT_MISMATCH` naming the field, never a value (NFR-499).

_ATTACH = 50000
_EXCESS_REF = "model:excess@1"


def _separate(limit: int | None = None, excess_ref: str = _EXCESS_REF) -> LargeLossTreatment:
    body: dict[str, Any] = {
        "kind": "separate_model",
        "excess_model": excess_ref,
        "attachment_minor": _ATTACH,
        "evidence_blob": EVID,
    }
    if limit is not None:
        body["limit_minor"] = limit
    return LargeLossTreatment.model_validate(body)


def _excess(attachment: int = _ATTACH, limit: int | None = None) -> LossTreatment:
    return LossTreatment(
        kind="excess",
        attachment_minor=attachment,
        limit_minor=limit,
        evidence_blob=BlobRef.model_validate(EVID),
    )


def _separate_check(
    models: list[tuple[str, LossTreatment]], limit: int | None = None
) -> None:
    check_loss_treatment_route(
        "peril 'AD' of peril_structure:p@1", _separate(limit), models,
        exposure_column=None,
    )


def _agreeing(
    *, limit: int | None = None, excess: LossTreatment | None = None,
    severity: LossTreatment | None = None, frequency: LossTreatment | None = None,
) -> list[tuple[str, LossTreatment]]:
    return [
        ("model:freq@1", frequency or LossTreatment()),
        ("model:sev@1", severity or _treatment(1.0, cap=_ATTACH)),
        (_EXCESS_REF, excess or _excess(limit=limit)),
    ]


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
@pytest.mark.parametrize("limit", [None, 20000])
def test_a_separate_model_structure_that_states_its_models_is_accepted(limit: int | None) -> None:
    refusal: str | None = None
    try:
        _separate_check(_agreeing(limit=limit), limit)
    except CodedError as exc:
        refusal = str(exc)
    assert refusal is None


def _mismatch_of(models: list[tuple[str, LossTreatment]], limit: int | None = None) -> str:
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        _separate_check(models, limit)
    message = str(caught.value)
    assert str(_ATTACH) not in message  # never a value (NFR-499)
    return message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_separate_model_base_that_is_not_stopped_is_a_mismatch() -> None:
    message = _mismatch_of(_agreeing(severity=LossTreatment()))
    assert "(kind differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_separate_model_base_stopped_at_another_point_is_a_mismatch() -> None:
    message = _mismatch_of(_agreeing(severity=_treatment(1.0, cap=_ATTACH + 1)))
    assert "model:sev@1" in message
    assert "(cap_minor differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_separate_model_with_two_stopped_base_models_is_a_mismatch() -> None:
    message = _mismatch_of(_agreeing(frequency=_treatment(1.0, cap=_ATTACH)))
    assert "(kind differs)" in message
    assert "model:freq@1" in message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_separate_model_excess_model_of_another_kind_is_a_mismatch() -> None:
    message = _mismatch_of(_agreeing(excess=_treatment(1.0, cap=_ATTACH)))
    assert _EXCESS_REF in message
    assert "(kind differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_separate_model_excess_model_at_another_attachment_is_a_mismatch() -> None:
    message = _mismatch_of(_agreeing(excess=_excess(attachment=_ATTACH + 1)))
    assert _EXCESS_REF in message
    assert "(attachment_minor differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
@pytest.mark.parametrize(
    ("structure_limit", "model_limit"), [(20000, None), (None, 20000), (20000, 20001)]
)
def test_a_separate_model_excess_model_with_another_limit_is_a_mismatch(
    structure_limit: int | None, model_limit: int | None
) -> None:
    message = _mismatch_of(
        _agreeing(excess=_excess(limit=model_limit)), structure_limit
    )
    assert _EXCESS_REF in message
    assert "(limit_minor differs)" in message
    assert "20000" not in message
    assert "20001" not in message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_separate_model_route_that_does_not_reach_its_excess_model_is_a_mismatch() -> None:
    """A route whose model list lacks the excess model cannot have checked it."""
    message = _mismatch_of(_agreeing()[:2])
    assert _EXCESS_REF in message
    assert "(excess_model differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.req("FR-240")
def test_a_separate_model_peril_on_the_burning_cost_method_is_a_mismatch() -> None:
    """Decided 2026-12-11 (#1507): a burning-cost base `capped` at the attachment caps the ROW's
    cost, not each claim, so it does not pair with an excess layer cut per claim. One row of two
    claims averaging 100 000, attachment 60 000: base 60 000 plus excess 80 000 is 140 000, the
    loss 200 000. Refused naming `method`, before anything else is compared."""
    from model_schema import PerilMethod

    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        check_loss_treatment_route(
            "peril 'AD' of peril_structure:p@1", _separate(),
            [("model:bc@1", _treatment(1.0, cap=_ATTACH)), (_EXCESS_REF, _excess())],
            method=PerilMethod.BURNING_COST,
            exposure_column=None,
        )
    message = str(caught.value)
    assert "(method differs)" in message
    assert str(_ATTACH) not in message


@pytest.mark.req("FR-189")
def test_the_method_is_compared_before_any_other_field() -> None:
    """FR-189 as amended 2026-12-11: `method` first. The excess model here also states another
    attachment, so a guard that compared the layer first would name `attachment_minor`."""
    from model_schema import PerilMethod

    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        check_loss_treatment_route(
            "peril 'AD' of peril_structure:p@1", _separate(),
            [
                ("model:bc@1", _treatment(1.0, cap=_ATTACH)),
                (_EXCESS_REF, _excess(attachment=_ATTACH + 1)),
            ],
            method=PerilMethod.BURNING_COST,
            exposure_column=None,
        )
    message = str(caught.value)
    assert "(method differs)" in message
    assert "attachment_minor" not in message


@pytest.mark.req("FR-189")
def test_a_separate_model_peril_on_the_frequency_severity_method_is_not_refused_for_it() -> None:
    from model_schema import PerilMethod

    check_loss_treatment_route(
        "peril 'AD' of peril_structure:p@1", _separate(), _agreeing(),
        method=PerilMethod.FREQUENCY_SEVERITY,
        exposure_column=None,
    )
