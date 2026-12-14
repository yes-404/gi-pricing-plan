"""A GLM fit runs at a fixed OpenMP pool and judges convergence from the solver (ADR-2190).

FR-115 as amended 2026-12-14 and NFR-481 as amended the same day. The negative binomial book
is `test_glm`'s own, the case that was refused at one OpenMP thread (200 iterations, a final
gradient of 1.91e-08 against a tolerance of 1e-08) and converged in 4 at two or more.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import warnings
from pathlib import Path
from typing import Any

import pytest
from glum import GeneralizedLinearRegressor
from sklearn.exceptions import ConvergenceWarning
from test_glm import _NB_THETA_R, _factor, _family_book, _spec
from threadpoolctl import threadpool_info, threadpool_limits

from model_schema import GlmSpec, OffsetSpec
from pricing_core.modelling import GlmFitError, fit_glm
from pricing_core.modelling import glm as glm_module

pytestmark = pytest.mark.req("FR-115")

_TESTS = Path(__file__).resolve().parent


def _nb_spec(**over: object) -> GlmSpec:
    fields: dict[str, object] = {
        "family": "negative_binomial", "link": "log",
        "family_params": {"theta": _NB_THETA_R}, "response_column": "y",
        "offset": OffsetSpec(kind="log_column", column="exposure_years"),
        **over,
    }
    return _spec(**fields)


def _fit_nb(**over: object) -> Any:
    return fit_glm(_family_book("negative_binomial"), _nb_spec(**over), [_factor("area", "area")])


def _openmp_pools() -> list[int]:
    return [int(p["num_threads"]) for p in threadpool_info() if p["user_api"] == "openmp"]


def test_a_negative_binomial_fit_converges_under_an_outer_limit_of_one_thread() -> None:
    with threadpool_limits(limits=1, user_api="openmp"):
        result = _fit_nb().result
        assert _openmp_pools()
        assert set(_openmp_pools()) == {1}
    assert result.converged
    assert result.iterations < 200


def test_the_fit_records_its_pool() -> None:
    assert _fit_nb().result.openmp_threads == glm_module.GLM_OPENMP_THREADS == 4


def test_the_outer_pool_is_restored_after_a_fit() -> None:
    with threadpool_limits(limits=2, user_api="openmp"):
        _fit_nb()
        assert set(_openmp_pools()) == {2}


def test_the_outer_pool_is_restored_after_a_refused_fit() -> None:
    with threadpool_limits(limits=3, user_api="openmp"):
        with pytest.raises(GlmFitError) as refused:
            _fit_nb(max_iter=1)
        assert refused.value.code == "GLM_DID_NOT_CONVERGE"
        assert set(_openmp_pools()) == {3}


def test_a_pool_that_reads_back_wrong_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import threadpoolctl

    def one_thread() -> list[dict[str, Any]]:
        return [{"user_api": "openmp", "num_threads": 1}]

    monkeypatch.setattr(threadpoolctl, "threadpool_info", one_thread)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"
    assert "[1]" in str(refused.value)


def test_a_missing_openmp_pool_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import threadpoolctl

    monkeypatch.setattr(threadpoolctl, "threadpool_info", lambda: [])
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"


def test_a_pool_that_cannot_be_set_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import threadpoolctl

    def cannot(*_args: object, **_kwargs: object) -> None:
        raise OSError("no OpenMP runtime")

    monkeypatch.setattr(threadpoolctl, "threadpool_limits", cannot)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"
    assert "no OpenMP runtime" in str(refused.value)


def test_a_refusal_states_the_final_gradient_and_the_iterations() -> None:
    with pytest.raises(GlmFitError) as refused:
        _fit_nb(max_iter=1)
    message = str(refused.value)
    assert refused.value.code == "GLM_DID_NOT_CONVERGE"
    assert "after 1 of at most 1 iterations" in message
    assert "final gradient of" in message
    assert "tolerance of 1e-08" in message


def test_a_solver_warning_alone_does_not_refuse_a_converged_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A line-search warning says "convergence" without the fit failing to converge."""
    original = GeneralizedLinearRegressor.fit

    def warns(self: GeneralizedLinearRegressor, *args: Any, **kwargs: Any) -> Any:
        fitted = original(self, *args, **kwargs)
        warnings.warn(
            "Line search failed. Next iteration will be very close to current iteration. "
            "Might result in more convergence issues.",
            ConvergenceWarning,
            stacklevel=2,
        )
        return fitted

    monkeypatch.setattr(GeneralizedLinearRegressor, "fit", warns)
    assert _fit_nb().result.converged


def test_a_closed_form_gaussian_fit_is_converged() -> None:
    """A Gaussian fit on the identity link with no L1 penalty is solved by glum in closed form
    (glum 3.5.0 `_tikhonov_solver`): one step, and no per-iteration gradient to report."""
    spec = _spec(
        family="gaussian", link="identity", response_column="y",
        offset=OffsetSpec(kind="none"),
    )
    result = fit_glm(_family_book("gaussian"), spec, [_factor("area", "area")]).result
    assert result.converged
    assert result.iterations == 1


def test_an_iterative_solve_with_no_final_gradient_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the closed-form solve may report no gradient: an iterative solve that reports
    none has not shown it converged."""
    original = GeneralizedLinearRegressor.fit

    def no_diagnostics(self: GeneralizedLinearRegressor, *args: Any, **kwargs: Any) -> Any:
        fitted = original(self, *args, **kwargs)
        self.diagnostics_ = None
        return fitted

    monkeypatch.setattr(GeneralizedLinearRegressor, "fit", no_diagnostics)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_DID_NOT_CONVERGE"
    assert "reported no final gradient" in str(refused.value)


_CHILD = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, sys.argv[1])
    from test_glm import _factor, _family_book
    from test_glm_thread_pool import _nb_spec
    from pricing_core.modelling import fit_glm

    result = fit_glm(
        _family_book("negative_binomial"), _nb_spec(), [_factor("area", "area")]
    ).result
    print(json.dumps({
        "coefficients": {c.term: c.estimate for c in result.coefficients},
        "openmp_threads": result.openmp_threads,
    }))
    sys.stdout.flush()
    os._exit(0)
    """
)


def _fit_in_a_fresh_interpreter(omp_threads: str) -> dict[str, Any]:
    env = {**os.environ, "OMP_NUM_THREADS": omp_threads, "PYTHONHASHSEED": omp_threads}
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, str(_TESTS)],
        env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


@pytest.mark.req("NFR-481")
def test_fits_in_fresh_interpreters_at_one_and_four_threads_agree_to_1e_10() -> None:
    """NFR-481 as amended 2026-12-14: across processes, at the recorded pool."""
    one = _fit_in_a_fresh_interpreter("1")
    four = _fit_in_a_fresh_interpreter("4")
    assert one["openmp_threads"] == four["openmp_threads"] == 4
    assert one["coefficients"].keys() == four["coefficients"].keys()
    for term, estimate in one["coefficients"].items():
        assert estimate == pytest.approx(four["coefficients"][term], abs=1e-10), term
    here = {c.term: c.estimate for c in _fit_nb().result.coefficients}
    for term, estimate in here.items():
        assert estimate == pytest.approx(four["coefficients"][term], abs=1e-10), term
