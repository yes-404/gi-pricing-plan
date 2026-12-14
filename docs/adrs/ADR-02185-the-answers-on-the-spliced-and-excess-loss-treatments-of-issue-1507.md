---
id: ADR-2185
family: decision
title: The answers on the spliced and excess loss treatments of Work #1507, 22 and 24 November and 4 December 2026, and 6 and 7 December
status: active               # draft → active → superseded | retired (§1.2a)
created: 2026-12-04
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: 2f48a62e08d6891cef7c10748d20ba42d792ed07
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-110, FR-111, FR-116, FR-127, FR-128, FR-189, FR-190, FR-206, FR-207, ADR-2184]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2185 — The answers on the spliced and excess loss treatments of Work #1507

- **Status:** Accepted (front matter `active`).
- **Deciders:** on the maintainer's behalf, by delegation, on 2026-11-22 and 2026-11-24 (issue #1507, the comments listed below); and the maintainer, on 2026-12-04, for who builds the Work and for the points left open; and on the maintainer's behalf, by delegation, on 2026-12-06 (comment 7459794583) and 2026-12-07 (comments 7479345777, 7479385198 and 7479725932).
- **Number:** ADR-2185; the decision first named it 02177.
- **Related:** ADR-2184, which records the parameters; `02` FR-127 and FR-189 as amended on 2026-12-04, which carry each rule in full.
- **Enacted by:** the pull requests of Work #1507.

## Context

Work #1507 builds the `spliced` and `excess` loss treatments in six slices. The plan raised ten decision points (D1 to D10) and five process points (P1 to P5); the answers of 22 November accepted them, and the answers of 24 November amended three of them after worked examples showed where they fell short. Three of the answers are actuarial and not only contract choices: how a splice combines (D2), what an `excess` fit reads (D3) and how a structure's base and excess combine (D10 (c)). Each of those stays open to the maintainer's own reading.

## Decision

The answers, each with where it is written:

- **D1, shape.** One vocabulary with the structure's large-loss treatment; `evidence_blob` required for both new kinds; money fields strict integers (FR-127 item 1).
- **D2, what `spliced` fits.** Lower part on the rows at or below the splice point; the upper model an `excess` model with the same attachment; the probability of exceeding a third fitted model; one level of reference; no declared ratio. **Amended 24 November:** the upper model is the excess conditional on exceeding, a severity response, and an upper model on a burning-cost response, with a limit or with a model offset is refused by name; the event of the probability model is the row's, weighted by claim count (FR-127 item 2). A third reference field, `exceed_model`, names the probability model (4 December).
- **D3, population and family.** Per response kind: on a severity response the rows at or below the attachment are excluded, counted and left out of every diagnostic; on a burning-cost response every row stays, a family that admits zeros is chosen and Gamma is refused; FR-111's refusal of a non-positive known amount comes first (FR-127 item 3).
- **D4, weights, granularity, arms.** **Amended 24 November:** the attachment cuts the row's average claim, the amount divided by the claim count, on every side; a row with no claims adds nothing; a limit stops each average-claim excess and the shortfall against the amount is stated; the count of rows whose claim count exceeds 1 is recorded and shown (FR-127 item 4).
- **D5, scoring.** A structure whose layer differs from its excess model's is refused by name; a direct `model_call` pin of a treated model is refused at compile (FR-127 item 5). The refusals take the codes of the earlier guard for a declared loss treatment; no second name is added.
- **D6, `spec_hash`.** One bump, 11 to 12, with every new field, in slice 2.
- **D7, diagnostics.** They read the response as the fit treated it, naming the treatment and its parameters.
- **D8, reconciliation.** The per-peril breakdown states the base and the excess parts separately with the attachment and the limit beside them; the observed figures below and above the attachment are computed at reconcile time (FR-128, FR-189 item 5).
- **D9, FR-110's `power(k)`.** It stays struck, reinstated only by a decision; there is no slice for it.
- **D10, a structure's base and excess.** The base model is fitted on a response stopped at the attachment, checked at create, reconcile and compile; `separate_model` carries a limit equal to the excess model's own, applied on `Decimal`; the peril's cost is frequency times the base severity plus the excess model's burning cost per unit of exposure; no probability is fitted or declared for a structure (FR-189 items 1 to 4).
- **P1 to P5.** Reconciliation is inside this Work; no builder input is added; no new requirement id (D2 and D5 are dated amendments of FR-127 and FR-189); the two decision records are ADR-2184 and this one (first named 02176 and 02177 in the decision); the extra model per quote is measured with `scripts/bench-rating.py` against the scoring budget.
- **The money bound, zero and the claim-count column (24 November).** One constant, `2**53 - 1`, beside the money types, inclusive, for `attachment_minor` and `limit_minor` on `LossTreatment` and on `separate_model`, and for their sum; both fields greater than 0; `claim_count_column` on `LossTreatment`, required on a burning-cost `excess` and refused elsewhere.
- **Built on a recommendation, for confirmation (24 November).** Where a further point follows from the answers already given and the slice states its recommendation with the reason, the slice is built on it and lists the point under that heading; it is confirmed or changed at the review.
- **Who builds it, and the refusal names (4 December).** The core team completes the Work from the record, under the stricter review tier of the period. The new refusal codes are `LOSS_TREATMENT_RESPONSE_UNSUPPORTED`, `LOSS_TREATMENT_CLAIM_COUNT_MISSING` and `SPLICE_EXCESS_MODEL_INVALID`; `PERIL_STRUCTURE_LAYER_MISMATCH` and `MODEL_CALL_TREATMENT_UNSUPPORTED` are not added. Two pull requests: slices 1 to 4, then slices 5 and 6; neither merges before the guard for a declared loss treatment is on `main`.
- **The follow-up of slice 4, (a) to (d) (decided 4 December, recorded on the issue 6 December).** (a) The amount of a burning-cost `excess` row is an integer: the fit recovers it as `round(response · exposure)` before the layer is cut, and cuts it as `min(max(amount - count · a, 0), count · L)` over `exposure`; `non_integer_amount_rows` counts the rows whose response times exposure is further than 1e-6 from an integer, and the fit is not refused for them. (b) `rows_excluded_above_splice_point` counts the rows of a `spliced` severity fit left out of the lower part because their average claim is above the splice point. (c) Every refusal of `excess_model` or `exceed_model` is `SPLICE_EXCESS_MODEL_INVALID`, the message naming which reference and which cause, never a value. (d) A backtest of a `spliced` model is refused by name with `LOSS_TREATMENT_UNIMPLEMENTED` at the request, until its scoring is built (FR-127).
- **After the two independent audits, (e) to (h) (6 December).** (e) `POST /models/{id}/predict` refuses a `spliced` model by name, with the same rule and code as the backtest in (d); an `excess` model is refused at neither. (f) The exceedance model of a splice is checked where it is resolved: binomial, with the logit link. (g) A null, NaN or negative claim count on a burning-cost `excess` row is a refusal that names the column and counts the rows, never read as "no claims" (a fractional one is refused too, by analogy with `01` VR-ACT-8, FR-127 item 4); its code is `LOSS_TREATMENT_CLAIM_COUNT_INVALID`, a fourth new refusal code. (h) Each refusal of a malformed loss treatment names the field at fault (FR-127).
- **Before the first pull request is pushed (7 December).** Two paths are added, each for one stated change: `backend/src/app/platform/prediction.py`, for the call that refuses a `spliced` model scored on its own, as (e) decided; and `00` §2, for one glossary row, "average claim" as this Work uses it. Two new test files and `CHANGELOG.md` are added; the changelog entry is in that pull request, not left to slice 6, which extends it. Accepted as built: the code name `LOSS_TREATMENT_CLAIM_COUNT_INVALID` for (g); one identifier function and one name pattern for (h); the documentation commit's corrections in `weights.py` and the golden test; the citation forms the documentation audit requires; the glossary entry reworded, not reordered. Carried, not final: nothing checks that the exceedance model of (f) was fitted on the event the splice needs (a claim above the splice point, at that same point); no price is at risk while a `spliced` model is refused when scored, and the check is decided before the composition of a spliced model is built.
- **After the read of the whole change (7 December).** A burning-cost `excess` spec with no declared weight is refused at validation, naming `weight`: the fit read the exposure as 1 and cut the amount per unit of exposure, never the quantity the answers of 24 November cut. No loss-treatment code fits a missing weight, so the refusal is a shape refusal of item 1, `422 VALIDATION_FAILED`, and no code is added; the fit refuses the same shape with `DECLARED_WEIGHT_INVALID`. `capped` and the lower part of a splice read no exposure, so the case cannot arise there. `backend/tests/test_backtests.py` is added for this Work's second test there. Carried to the follow-up issue: a GLM surrogate of a treated GBM carries no treatment, and a row with a positive amount and a claim count of 0 contributes 0 with no count of such rows.

Sources, all on issue #1507: comments 7077806390 (22 November), 7128485224, 7129235348, 7129494630, 7129560030 and 7130157506 (24 November), 7409601050 and 7410198544 (4 December), 7459794583 (6 December), and 7479345777, 7479385198 and 7479725932 (7 December).

## Consequences

- **Positive:** every rule has one written form before it has code, and each slice flips its own part from declared to live (FR-207), so the specification and the code agree at every commit.
- **Negative:** the average-claim cut is an approximation of a layer on a row with more than one claim; it is counted and shown, not removed. A burning-cost splice is not built in this Work.
- **Neutral:** the three actuarial points remain open to the maintainer's reading; a change of mind costs a specification amendment and the slice that built the point.

---

## Addendum — 2026-12-12: the upper model declares no offset of any kind

**This addendum does not change the decision** and does not supersede the ADR. It records that D2's refusal of an upper model "with a model offset" was widened to an offset of any kind but `none`, by the maintainer's decision of 2026-12-12 (#2098, comment 7643995578). D2's text above is left as it was decided.

- **The rule.** The upper (`excess`) severity model of a `spliced` treatment that declares an offset of kind `log_column`, `column` or `model` is refused with `SPLICE_EXCESS_MODEL_INVALID`, naming `offset`. The lower model and the exceedance model are not changed.
- **The reason.** The composition scores the upper model on a quote and has no offset to give it, and the platform cannot tell an exposure column from any other column.
- **Where it is seen.** At validation of the spec and in the fit. Saving a spec does not refuse. A saved upper model with an offset is refused again by the composition, as its own duty.
- **Not decided here.** Whether the lower part of a splice may carry an exposure offset is a separate question.
- **Specified in** `02` FR-127: item 2, item 10 (iii) and the slice-4 follow-up (c), each by a dated line of 2026-12-12.
