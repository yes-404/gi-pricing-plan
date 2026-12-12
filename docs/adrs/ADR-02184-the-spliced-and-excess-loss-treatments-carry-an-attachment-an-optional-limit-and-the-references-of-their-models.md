---
id: ADR-2184
family: decision
title: The spliced and excess loss treatments carry an attachment, an optional limit and the references of their models
status: active               # draft → active → superseded | retired (§1.2a)
created: 2026-12-04
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: 2f48a62e08d6891cef7c10748d20ba42d792ed07
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-127, FR-128, FR-189, FR-190, FR-206, FR-207]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2184 — The spliced and excess loss treatments carry an attachment, an optional limit and the references of their models

- **Status:** Accepted (front matter `active`).
- **Deciders:** on the maintainer's behalf, by delegation, on 2026-11-22 (issue #1507, comment 7077806390), after the options were set out in #1525 and in the plan on #1507. The three actuarial points inside it (the combined mean of a splice, the population of an `excess` fit, how a structure's base and excess combine) stay open to the maintainer's own reading.
- **Number:** ADR-2184; the decision first named it 02176.
- **Related:** `02` FR-127, FR-128, FR-189, FR-190, FR-206, FR-207, OQ-1911; ADR-2185, which records the answers that complete this decision.
- **Enacted by:** the pull requests of Work #1507: the specification in slice 1, the contract and `spec_hash` in slice 2, the fit path in slices 3 and 4, the structure in slices 5 and 6.

## Context

FR-127 declares four loss treatments, `none`, `capped`, `spliced` and `excess`, applied to the response as the model is fitted. Only `none` and `capped` have parameters and a fit path. The other two are refused by name (`LOSS_TREATMENT_UNIMPLEMENTED`), so nothing is fitted wrongly today. A Peril Structure's `separate_model` large-loss treatment, which needs an excess model, is refused in the same way (FR-189).

OQ-1911, decided here, asked what parameters the two forms carry and how each enters the fit, FR-128's reconciliation and `spec_hash`. Options set out in #1525:

- **Spliced:** (s1) a splice point and a declared large-loss load, one fit, which is `capped` with a restoration loading under another name; (s2) a splice point and a reference to the model of the part above it, the two parts fitted separately and combined by the probability of exceeding the splice point.
- **Excess:** (e1) an attachment only; (e2) an attachment and an optional limit, which covers (e1) when the limit is absent.
- Removing the two forms from the `kind` enum is not an option: narrowing the enum costs a `spec_hash` version to widen again.

## Decision

- **Spliced is (s2).** `spliced` carries `attachment_minor` (the splice point) and the references of its upper model and of the model of the probability of exceeding. The lower part, the upper part and the probability are three fitted models and the combined mean is `(1 - p)·lower + p·(splice + excess)`.
- **Excess is (e2).** `excess` carries `attachment_minor` and an optional `limit_minor`.
- **Both carry `evidence_blob`**, required, as a Peril Structure's large-loss treatment does: an attachment or a splice point is a judgement, and a reviewer reads what it rests on.
- **Each money field is a strict integer in minor units, greater than 0 and at most `2**53 - 1`**, the largest integer a float64 holds exactly, because the fit compares them as floats.
- **`spec_hash` moves from 11 to 12 once**, in the commit that adds every field, and no later slice moves it (FR-206).
- **A Peril Structure's `separate_model` gains the same optional limit**, under the same rules.

The rules that say how each form is fitted, reconciled and scored are in FR-127 and FR-189 as amended on 2026-12-04, and in ADR-2185.

## Consequences

- **Positive:** the two forms get a stated meaning before any code, so a model and a structure that declare one treatment mean one thing; the digest moves once, and a stored digest is found by its `v11` prefix.
- **Negative:** a `spliced` model names three pinned models, which is more to keep consistent than one fit would be; the upper model's restrictions (a severity response, no limit, no model offset) rule out a burning-cost splice for now.
- **Neutral:** `capped` is unchanged. A stored spec of either new kind, which today validates with a `cap_minor` and is refused only at fit, is counted before the contract changes.

---

## Addendum — 2026-12-12: "no model offset" reads "no offset of any kind"

**This addendum does not change the decision** and does not supersede the ADR. The Negative consequence above names the upper model's restrictions as "(a severity response, no limit, no model offset)". By the maintainer's decision of 2026-12-12 (#2098, comment 7643995578), the third restriction reads "no offset of any kind but `none`". ADR-2185's addendum of the same date records the rule and its reason, and `02` FR-127 item 2 carries it. The consequence named above is unchanged: a burning-cost splice is still ruled out for now.
