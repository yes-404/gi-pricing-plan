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
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import polars as pl
import pytest
from test_rating_glm_model_call import DATASET, GlmWorld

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
from pricing_core.rating.compile import (
    Bundle,
    ResolvedArtifact,
    bundle_hash,
    compile_bundle,
)
from pricing_core.rating.runtime import MODEL_CALL_ERROR_KEY, load_bundle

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
