---
id: ADR-2190
family: decision
title: A GLM fit runs with a fixed thread pool
status: active                 # draft → active → superseded | retired (§1.2a)
created: 2026-12-06
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: 332bd91a8f83e9307547a25aab18ef6690807ee7
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-11, FR-115, NFR-481, OQ-1229]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2190 — A GLM fit runs with a fixed thread pool

- **Status:** Accepted (2026-12-06, the plan on #2009; confirmed and widened 2026-12-14; front
  matter `active`).
- **Deciders:** the maintainer, on #2009 and on the pull request that carries this record.
- **Related:** `02` FR-115 and NFR-481 as amended 2026-12-14; `00` FR-11; OQ-1229 (decided by
  this change).

## Context

A GLM fit uses the OpenMP thread pool of the `glum` library. Unless `OMP_NUM_THREADS` is set,
the pool is the number of CPUs the process may use. The result of a fit therefore depended on the
host. Measured at the locked versions (glum 3.5.0, numpy 2.5.2, scipy 1.18.1, tabmat 4.3.2) on
2026-12-06 and again on 2026-12-14:

- A negative binomial fit of 8,000 rows is refused at one OpenMP thread. It stops at 200
  iterations with a final gradient of 1.91e-08 against a tolerance of 1e-08. At 2, 4 or 8
  threads it converges in 4 iterations. One visible CPU gives one thread without any variable.
- Between pools of two or more, the coefficients of every GLM family agree to 5.6e-16.
- The OpenBLAS thread count changes nothing. The OpenBLAS Haswell and Sandybridge kernels on one
  CPU model give identical coefficients. A second CPU model was not measured.
- XGBoost, LightGBM and EBM results do not change between 1, 2, 4 and 8 threads.

The code also judged convergence from the text of a warning (`"converge"` in the message). A
line-search warning from the solver contains that word, so a fit could be refused for a warning
that is not a failure to converge. The final gradient was not reported.

*Added 2026-12-14, on an independent read of the change:* The measurements above were taken under that earlier rule. Under the gradient rule as first written, a Gaussian fit on the identity link with no L1 penalty was refused, because glum solves it in closed form and reports no gradient; the rule now counts that solve as converged, and a test crosses every family with every solver path glum takes.

Options considered:

- **(a) A deployment setting.** Set `OMP_NUM_THREADS` in the worker's environment. Rejected: an
  environment variable can be overridden, and it does not cover a caller that is not a worker.
- **(b) A floor below which the gradient test is waived.** Rejected for now: at a fixed pool no
  measured fit stalls, so there is no case for accepting a fit that did not meet its tolerance.
  It is reopened only by a fit shown stalling at the fixed pool.
- **(c) A fixed pool set around the fit in `pricing-core`, recorded on the result.** Chosen.

## Decision

1. **A GLM fit runs at an OpenMP pool of 4.** `pricing-core` sets it around the whole of the fit,
   the cross-validation path and the Tweedie power estimate included, and restores the previous
   pool afterwards, also after a refused fit. `threadpoolctl` sets it and becomes a declared
   dependency of `pricing-core`.
2. **A fit whose pool cannot be set, or is not 4 after setting, is refused** with
   `GLM_THREAD_POOL_UNSETTABLE`. A fit is never made at a pool that is not known.
   *Added 2026-12-14, on an independent read of the change and a measurement:* `OMP_THREAD_LIMIT`
   caps the threads OpenMP runs without changing the pool size the runtime reports, so under a
   limit of 2 a fit read its pool as 4, ran at two threads and recorded 4. The thread limit of
   each OpenMP runtime is therefore read too (`omp_get_thread_limit`), and a fit is refused with
   `GLM_THREAD_POOL_UNSETTABLE` when any limit is below 4 or cannot be read.
   *Added 2026-12-14, on a whole read of the change and a measurement:* `OMP_DYNAMIC` true is the
   same gap: the runtime may run a region on fewer threads than the pool, by load, while the pool
   still reads 4, and under it the negative binomial fit that converges at 4 was refused
   `GLM_DID_NOT_CONVERGE`. Dynamic adjustment is read from each runtime too (`omp_get_dynamic`),
   and a fit is refused with `GLM_THREAD_POOL_UNSETTABLE` when it is on or cannot be read.
3. **The fit result records the pool** in the optional field `openmp_threads`. The field is not
   part of `spec_hash`: it is a fact about the fit, not about the spec.
4. **The field is left out of the serialised result when it is not recorded.** It is declared
   with `exclude_if=lambda value: value is None`, the form `model_schema.rating` already uses for
   `context` (`rating.py`, FR-2082) and `ordered` (`rating.py`, RL-1613). A result stored before
   the field existed is loaded and serialised to the same bytes, so every digest over those bytes
   is unchanged. A Rating Version bundle compiled from such a Model carries the same bytes for it,
   because compile serialises the Model with `model_dump(mode="json")` into the bundle's
   payloads. The bundle's own payload digest is taken at each compile over bytes that also hold
   `compiled_at`, so two compiles never share it; a stored bundle's digest is only compared with
   its stored bytes (`load_stored_bundle`), never recomputed from the Model. `model_schema.transparency` keeps an explicit `null` for the
   `interaction` ratio for another reason: omission there would need `exclude_none` at each call
   site, and a field-level `exclude_if` holds at every site.
5. **Convergence is judged from the solver's final state.** The fit is refused with
   `GLM_DID_NOT_CONVERGE` when the gradient the solver reports for its last iteration is not below
   the spec's `tolerance`. This is the solver's own test. A warning is not by itself a refusal,
   and the refusal states the final gradient and the iteration count.
   *Added 2026-12-14, on an independent read of the change:* a fit `glum` solves in closed form
   (a Gaussian fit on the identity link with no L1 penalty, glum 3.5.0) is one exact solve with
   no iterations to test and reports no gradient; it is converged. Any other solve that reports
   no final gradient is refused.
6. **NFR-481 holds across processes and machines**, at the pinned library versions and the
   recorded pool. No agreement between CPU models is claimed.
7. **GBM and EBM fits are not changed.**

## Consequences

- **Positive:** a GLM's result no longer depends on the host's CPU count or on an operator's
  setting. The pool is on the record. The interim operator note in `deploy/README.md` is
  replaced by a statement that the platform sets the pool.
- **Negative:** a fit on a host with fewer than four CPUs runs four OpenMP threads on fewer cores.
  On one CPU, the measured cost was 7 ms on the Poisson test fit (median of five). A fit cannot use
  more than four threads, even on a larger host. A runtime that cannot set the pool refuses every
  GLM fit.
- **Neutral:** an old Model and a new one differ in the presence of `openmp_threads`, so a reader
  sees which fits ran at the fixed pool. Tests: `packages/pricing-core/tests/test_glm_thread_pool.py`
  and `packages/model-schema/tests/test_glm_fit_result_stored_form.py`. The whole `pricing-core`
  suite also runs at one OpenMP thread.
- This record is accepted with or before the merge of the pull request that carries it.
