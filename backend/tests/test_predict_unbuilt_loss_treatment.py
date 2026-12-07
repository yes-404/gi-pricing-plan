"""`POST /models/{id}/predict` and a model whose loss treatment is not built (`02` FR-127).

A `spliced` model's fit is the lower part alone. Scored as a model it answers the lower part's
mean for every row, the other two models of the splice never entering, which is a wrong number
that looks like a right one. The backtest refuses it by name (FR-127 item 2); the prediction
route is the same scoring and takes the same refusal.

No database: the session is a stand-in that holds one stored model, and the permission check
and the factor and banding loaders, which touch the database, are replaced.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from backend.tests.test_model_specs import _splice_spec, _upper_spec

from app.errors import PlatformError
from app.platform import prediction as service
from model_schema import Coefficient, GlmFitResult, ModelStatus


class _Session:
    def __init__(self, model: SimpleNamespace) -> None:
        self._model = model

    async def get(self, _entity: object, _id: object) -> SimpleNamespace:
        return self._model


async def _predict(monkeypatch: pytest.MonkeyPatch, spec) -> object:
    async def allowed(*_a: object, **_k: object) -> None:
        return None

    async def none(*_a: object, **_k: object) -> list[object]:
        return []

    monkeypatch.setattr(service.rbac, "require_permission", allowed)
    monkeypatch.setattr(service.model_service, "load_factors", none)
    workspace_id = uuid4()
    # An intercept-only fit whose mean is exp(5.2983...) = 200 on every row.
    fit = GlmFitResult(
        converged=True, iterations=3, fit_seconds=0.1, dispersion=1.0,
        coefficients=(
            Coefficient(
                term="intercept", estimate=5.298317366548036, std_error=0.1, z=1.0, p_value=0.5,
                ci_95=(5.0, 5.6), relativity=None,
            ),
        ),
    )
    model = SimpleNamespace(
        id=uuid4(), workspace_id=workspace_id, status=ModelStatus.FITTED.value,
        model_family_slug="spliced-lower", version=1,
        spec=spec.model_dump(mode="json"), fit_result=fit.model_dump(mode="json"),
    )
    return await service.predict_rows(
        _Session(model), workspace_id=workspace_id, actor=SimpleNamespace(), model_id=model.id,
        rows=[{"exposure_years": 1.0}, {"exposure_years": 1.0}], blob_store=None,  # type: ignore[arg-type]
    )


@pytest.mark.req("FR-127")
async def test_a_prediction_of_a_spliced_model_is_refused_by_name_until_it_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lower part's mean is not what the model charges, so no row is scored."""
    with pytest.raises(PlatformError) as refused:
        await _predict(monkeypatch, _splice_spec())
    assert refused.value.code == "LOSS_TREATMENT_UNIMPLEMENTED"
    assert refused.value.status_code == 409
    assert "spliced" in refused.value.detail
    assert "500" not in refused.value.detail


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("kind", ["none", "excess"])
async def test_a_prediction_of_a_model_that_is_not_spliced_is_not_refused_by_that_rule(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    prediction = await _predict(monkeypatch, _upper_spec(kind=kind))
    assert [row.expected for row in prediction.rows] == pytest.approx([200.0, 200.0])  # type: ignore[attr-defined]
