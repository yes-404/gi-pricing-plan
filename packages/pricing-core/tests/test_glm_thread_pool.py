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
from test_glm import _FAMILIES, _NB_THETA_R, _factor, _family_book, _spec
from threadpoolctl import threadpool_info, threadpool_limits

from model_schema import GlmCvSpec, GlmSpec, OffsetSpec, TweediePowerSpec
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


#: (alpha, l1_ratio) settings that steer glum 3.5.0's `solver="auto"` (glum/_glm.py 390-425): no
#: penalty, a ridge penalty, and an elastic-net penalty, plus a zero alpha with an L1 share set.
_PENALTIES: dict[str, tuple[float, float]] = {
    "none": (0.0, 0.0),
    "ridge": (0.01, 0.0),
    "elastic": (0.01, 0.5),
    "l1-share-at-zero-alpha": (0.0, 0.5),
}


def _expected_solver(family: str, link: str, alpha: float, l1_ratio: float) -> str:
    """The path glum 3.5.0's `solver="auto"` takes with no bounds or constraints."""
    if family == "gaussian" and link == "identity" and (l1_ratio == 0 or alpha == 0):
        return "closed-form"
    return "irls-ls" if l1_ratio == 0 or alpha == 0 else "irls-cd"


#: A pair the spec refuses, by its named code. Empty: every family fits on every path.
_REFUSED_BY_THE_SPEC: dict[tuple[str, str], str] = {}


@pytest.mark.req("FR-110")
@pytest.mark.parametrize("penalty", list(_PENALTIES))
@pytest.mark.parametrize(
    ("family", "link", "params"), [f[:3] for f in _FAMILIES], ids=[f[0] for f in _FAMILIES]
)
def test_every_family_fits_on_every_solver_path(
    monkeypatch: pytest.MonkeyPatch,
    family: str,
    link: str,
    params: dict[str, float],
    penalty: str,
) -> None:
    """FR-110's families crossed with the solver paths glum can take (closed form, IRLS by
    least squares, IRLS by coordinate descent; with and without a penalty): each pair fits,
    or is refused for a reason the spec names. A path that reports its convergence in a new
    way is found here, not by a reader."""
    alpha, l1_ratio = _PENALTIES[penalty]
    taken: list[str] = []
    original = GeneralizedLinearRegressor.fit

    def recording(self: GeneralizedLinearRegressor, *args: Any, **kwargs: Any) -> Any:
        fitted = original(self, *args, **kwargs)
        taken.append(str(getattr(self, "_solver", "")))
        return fitted

    monkeypatch.setattr(GeneralizedLinearRegressor, "fit", recording)
    counted = family in {"poisson", "negative_binomial"}
    spec = _spec(
        family=family, link=link, family_params=params, response_column="y",
        alpha=alpha, l1_ratio=l1_ratio,
        offset=(
            OffsetSpec(kind="log_column", column="exposure_years")
            if counted else OffsetSpec(kind="none")
        ),
    )
    refusal = _REFUSED_BY_THE_SPEC.get((family, penalty))
    if refusal is not None:
        with pytest.raises(GlmFitError) as refused:
            fit_glm(_family_book(family), spec, [_factor("area", "area")])
        assert refused.value.code == refusal
    else:
        result = fit_glm(_family_book(family), spec, [_factor("area", "area")]).result
        assert result.converged
    assert taken[-1:] == [_expected_solver(family, link, alpha, l1_ratio)]


def test_the_solver_matrix_reaches_every_path() -> None:
    paths = {
        _expected_solver(family, link, alpha, l1_ratio)
        for family, link, _params, _effect in _FAMILIES
        for alpha, l1_ratio in _PENALTIES.values()
    }
    assert paths == {"closed-form", "irls-ls", "irls-cd"}


def test_a_failed_restore_does_not_hide_the_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fit's own refusal is what the caller sees; the failed restore is noted on it."""
    import threadpoolctl

    real = threadpoolctl.threadpool_limits

    def restore_fails(*args: Any, **kwargs: Any) -> Any:
        limiter = real(*args, **kwargs)
        restore = limiter.restore_original_limits

        def restore_then_raise() -> None:
            restore()
            raise RuntimeError("restore failed")

        limiter.restore_original_limits = restore_then_raise
        return limiter

    monkeypatch.setattr(threadpoolctl, "threadpool_limits", restore_fails)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb(max_iter=1)
    assert refused.value.code == "GLM_DID_NOT_CONVERGE"
    assert any("restore failed" in note for note in getattr(refused.value, "__notes__", []))


def test_a_pool_set_in_part_is_restored(monkeypatch: pytest.MonkeyPatch) -> None:
    """A set that changes the pool and then raises leaves no limiter to restore from; the
    pool read before the set is put back."""
    import threadpoolctl

    real = threadpoolctl.threadpool_limits

    def sets_then_raises(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        raise RuntimeError("set in part")

    with threadpool_limits(limits=3, user_api="openmp"):
        monkeypatch.setattr(threadpoolctl, "threadpool_limits", sets_then_raises)
        with pytest.raises(GlmFitError) as refused:
            _fit_nb()
        monkeypatch.undo()
        assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"
        assert set(_openmp_pools()) == {3}


def test_a_pool_whose_set_always_fails_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """threadpoolctl sets each library in turn with no guard, so a library whose set fails fails
    again when its pool is put back. The refusal is still `GLM_THREAD_POOL_UNSETTABLE`, with the
    failed restore noted on it, never the library's own error in its place."""
    from threadpoolctl import ThreadpoolController

    controllers = ThreadpoolController().select(user_api="openmp").lib_controllers
    assert controllers

    def fails(self: Any, num_threads: int) -> None:
        raise OSError("this runtime refuses every set")

    for kind in {type(c) for c in controllers}:
        monkeypatch.setattr(kind, "set_num_threads", fails)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"
    assert any("also failed" in note for note in getattr(refused.value, "__notes__", []))


def test_a_runtime_that_cannot_be_inspected_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading the pools before the set loads every runtime's controller, as the set itself
    does; a runtime that fails to load there is refused as an unsettable pool."""
    import threadpoolctl

    def cannot_load(*args: Any, **kwargs: Any) -> Any:
        raise OSError("this runtime cannot be loaded")

    monkeypatch.setattr(threadpoolctl, "ThreadpoolController", cannot_load)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"


def test_an_iteration_count_is_the_number_of_solver_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """glum 3.5.0's IRLS records its starting point before the first step (`n_iter` -1 then 0),
    so `n_iter_` counts the steps taken and the diagnostics hold one more row than that. The
    refusal's "after N of at most M iterations" reads `n_iter_`, so it counts steps."""
    fitted: list[GeneralizedLinearRegressor] = []
    original = GeneralizedLinearRegressor.fit

    def keep(self: GeneralizedLinearRegressor, *args: Any, **kwargs: Any) -> Any:
        out = original(self, *args, **kwargs)
        fitted.append(self)
        return out

    monkeypatch.setattr(GeneralizedLinearRegressor, "fit", keep)
    _fit_nb()
    estimator = fitted[-1]
    assert estimator._solver == "irls-ls"
    assert estimator.n_iter_ >= 1
    assert len(estimator.diagnostics_) == estimator.n_iter_ + 1


def test_an_unreadable_thread_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A thread limit that cannot be read is an unknown pool (ADR-2190 item 2)."""
    monkeypatch.setattr(glm_module, "_omp_thread_limit", lambda _path: None)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"
    assert "thread limit" in str(refused.value)
    assert "OMP_THREAD_LIMIT" in str(refused.value)


_CHILD_LIMITED = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, sys.argv[1])
    from test_glm import _factor, _family_book
    from test_glm_thread_pool import _nb_spec
    from pricing_core.modelling import GlmFitError, fit_glm

    try:
        result = fit_glm(
            _family_book("negative_binomial"), _nb_spec(), [_factor("area", "area")]
        ).result
        print(json.dumps({"fitted": True, "openmp_threads": result.openmp_threads}))
    except GlmFitError as refused:
        print(json.dumps({"fitted": False, "code": refused.code, "message": str(refused)}))
    sys.stdout.flush()
    os._exit(0)
    """
)


def test_a_thread_limit_below_the_pool_is_refused() -> None:
    """`OMP_THREAD_LIMIT` caps the threads OpenMP runs without changing the pool size it reports,
    so a fit under a limit of 2 ran at two threads and recorded 4. It is refused instead."""
    env = {k: v for k, v in os.environ.items() if k != "OMP_NUM_THREADS"}
    env["OMP_THREAD_LIMIT"] = "2"
    done = subprocess.run(
        [sys.executable, "-c", _CHILD_LIMITED, str(_TESTS)],
        env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    outcome = json.loads(done.stdout.strip().splitlines()[-1])
    assert outcome["fitted"] is False, outcome
    assert outcome["code"] == "GLM_THREAD_POOL_UNSETTABLE"
    assert "thread limit" in outcome["message"]
    assert "OMP_THREAD_LIMIT" in outcome["message"]


def test_dynamic_thread_adjustment_is_refused() -> None:
    """`OMP_DYNAMIC` true lets the runtime run a region on fewer threads than the pool, by load,
    while the pool still reads 4, so the fit would record a pool it did not run at. It is
    refused instead (ADR-2190 item 2)."""
    env = {k: v for k, v in os.environ.items() if k not in {"OMP_NUM_THREADS", "OMP_THREAD_LIMIT"}}
    env["OMP_DYNAMIC"] = "true"
    done = subprocess.run(
        [sys.executable, "-c", _CHILD_LIMITED, str(_TESTS)],
        env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    outcome = json.loads(done.stdout.strip().splitlines()[-1])
    assert outcome["fitted"] is False, outcome
    assert outcome["code"] == "GLM_THREAD_POOL_UNSETTABLE"
    assert "OMP_DYNAMIC" in outcome["message"]


def test_an_unreadable_dynamic_setting_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dynamic-adjustment setting that cannot be read is an unknown pool (ADR-2190 item 2)."""
    monkeypatch.setattr(glm_module, "_omp_dynamic", lambda _path: None)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb()
    assert refused.value.code == "GLM_THREAD_POOL_UNSETTABLE"
    assert "OMP_DYNAMIC" in str(refused.value)


def _first_fit_stops_after_one_step(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Make glum's first fit of the call stop after one step (`max_iter` 1), and every later fit
    run as the spec says. The final fit is the last one, so it alone would converge."""
    calls: list[float] = []
    original = GeneralizedLinearRegressor.fit

    def first_stops(self: GeneralizedLinearRegressor, *args: Any, **kwargs: Any) -> Any:
        if not calls:
            self.max_iter = 1
        calls.append(float(self.alpha or 0.0))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(GeneralizedLinearRegressor, "fit", first_stops)
    return calls


def test_a_cross_validation_fold_fit_that_did_not_converge_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-115 as amended 2026-12-14 judges every fit of the whole fit from the solver's final
    state: a fold fit that stopped short would score the alpha from wherever it stopped, and the
    alpha it picks is the final fit's penalty."""
    calls = _first_fit_stops_after_one_step(monkeypatch)
    with pytest.raises(GlmFitError) as refused:
        _fit_nb(
            select_by="cv",
            cv=GlmCvSpec(method="random", folds=4, alphas=(0.0, 0.1)),
        )
    assert refused.value.code == "GLM_DID_NOT_CONVERGE"
    assert "cross-validation fit of fold 0 at alpha=0" in str(refused.value)
    assert "after 1 of at most 1 iterations" in str(refused.value)
    # The factors are named as the final fit's refusal names them (FR-115).
    assert refused.value.terms
    assert all(term.startswith("area") for term in refused.value.terms), refused.value.terms
    assert len(calls) == 1


@pytest.mark.xfail(
    strict=True,
    # Only the missing refusal is expected (`pytest.raises`' "DID NOT RAISE"); any other failure,
    # such as the profile's own grid-edge refusal or an import error, fails the test.
    raises=pytest.fail.Exception,
    reason=(
        "decision issue #2123: FR-114 does not say whether a profile refit that did not converge "
        "refuses the fit. Measured 2026-12-14: on two pence-scale burning-cost books the refit "
        "at Tweedie power 1.1 stops after 200 of at most 200 iterations at a final gradient of "
        "3.67e-08 against a tolerance of 1e-08, while the final fit converges; refusing it "
        "would refuse both fits."
    ),
)
def test_a_tweedie_profile_refit_that_did_not_converge_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The profile-likelihood refits of FR-114 are part of the whole fit too: a refit that
    stopped short would put a point on the profile that is not the fit at that power."""
    calls = _first_fit_stops_after_one_step(monkeypatch)
    spec = _spec(
        family="tweedie", link="log", response_column="y", offset=OffsetSpec(kind="none"),
        tweedie=TweediePowerSpec(p_grid=(1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9)),
    )
    with pytest.raises(GlmFitError) as refused:
        fit_glm(_family_book("tweedie"), spec, [_factor("area", "area")])
    assert refused.value.code == "GLM_DID_NOT_CONVERGE"
    assert "refit at Tweedie power 1.1" in str(refused.value)
    assert "after 1 of at most 1 iterations" in str(refused.value)
    assert len(calls) == 1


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
