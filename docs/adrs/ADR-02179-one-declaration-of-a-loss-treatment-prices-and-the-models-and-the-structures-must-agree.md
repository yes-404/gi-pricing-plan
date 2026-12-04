---
id: ADR-2179
family: decision
title: One declaration of a loss treatment prices, and the model's and the structure's must agree
status: active               # draft → active → superseded | retired (§1.2a)
created: 2026-11-22
owner: decision-maker
tree: ~
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-127, FR-189, FR-240]   # ids only
---

# ADR-2179 — One declaration of a loss treatment prices, and the model's and the structure's must agree

- **Status:** Accepted (front matter `active`).
- **Deciders:** the maintainer, 2026-11-22.
- **Number:** working id until the merge turn.
- **Related:** `02` FR-127, FR-189; `03` FR-240.

## Context

A Model Spec declares a `loss_treatment` (FR-127), and a Peril Structure peril declares a `large_loss` (FR-189). Both are declarations of the same thing. A model is also reachable without a structure: a `model_call` can pin it directly, and a GLM can name it as its offset. Before this decision nothing held the two declarations to each other, and nothing refused the routes that carry no structure.

## Decision

- **One declaration prices.** A Model whose `loss_treatment` is not `none` is scored only through a Peril Structure whose peril `large_loss` states the same kind, the same `cap_minor` and the same `restoration_loading`. A direct pin, or an offset, of such a model is refused.
- **The loadings are compared exactly, as decimals.** The Model's stored float is read through its shortest decimal form, `Decimal(repr(x))`, and compared with the structure's decimal. No tolerance, no rounding, no float comparison. The Model Spec's serialised form, the model-schema package and the spec-hash version are not changed.
- **One guard.** The check is one function in `pricing_core.modelling.loss_treatment`, a `match` on the structure's kind. A later kind adds an arm, never a second function.
- **Two codes.** `LOSS_TREATMENT_DIRECT_PIN` and `LOSS_TREATMENT_MISMATCH`, registered with the modelling codes. A message names the step or peril, the references and the field that differs, and never a value.
- **Where it runs.** Bundle compile, and reconciliation of a Peril Structure (409). `compile_bundle` takes `check_loss_treatment: bool = True`. Only the recompiles for analysis of a version that already has a stored Bundle pass `False`: the two in the dislocation handlers and the attribution subsets. A census test holds that list by name.
- **Stored versions keep their Bundle.** The load path, `check_rateable_intent` and the load guards are not changed. A stored version deploys and prices as it did. `scripts/sweep-stored-bundles.py` lists each stored version the check refuses, by reference, and exits 1 while one exists; each is reissued as a new version.

## Consequences

- **Positive:** the model's and the structure's declarations cannot differ in a version compiled from now on, and a model with a loading below 1 is priced by no route, because a structure refuses a loading below 1.
- **Negative:** a stored version that the check would refuse keeps its Bundle until it is reissued; the sweep is how it is found.
- **Neutral:** the work on `spliced` and `excess` widens this guard with arms and does not add a second one.
