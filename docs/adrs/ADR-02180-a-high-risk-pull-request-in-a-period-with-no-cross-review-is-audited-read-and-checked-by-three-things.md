---
id: ADR-2180
family: decision
title: A high-risk pull request, in a period with no cross-review, is merged on an independent audit, the maintainer's read and the workflows green on its landing tree
status: active               # draft → active → superseded | retired (§1.2a)
created: 2026-11-24
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: 3a02515f6f64807a9728e078ce33373738f8651f
supersedes: []
superseded_by: ~
corrected_by: []
relates: [ADR-2136, ADR-2154]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2180 — A high-risk pull request, in a period with no cross-review, is merged on an independent audit, the maintainer's read and the workflows green on its landing tree

- **Status:** Accepted (front matter `active`).
- **Date:** 2026-11-24
- **Deciders:** the maintainer, on 2026-11-24 and 2026-12-04.
- **Related:** ADR-2136 (the project frame and `CONTRIBUTING.md`); ADR-2154 (the audit trail is the seventh high-risk area); `CONTRIBUTING.md` "Review", which carries a dated amendment that points here.
- **Enacted by:** the pull request that adds this record and that amendment.

## Context

`CONTRIBUTING.md` "Review" says a pull request in a high-risk area, one that `.github/CODEOWNERS` requests a reviewer for, is cross-reviewed by the other person, and that the maintainer may proceed if that does not happen within three working days.

From 1 December 2026, no cross-review is available in this period. The period ends when the maintainer ends it with a dated line in the same place.

The present rule has no answer for a period of that length. The three-working-day fallback lets the maintainer proceed, but it names nothing that stands in the place of the second reader.

Options considered:

- **Three checks in place of the cross-review, accepted.** The work continues, and each high-risk pull request still gets a reader who is not its author, the maintainer's read, and a run of its workflows on the tree it lands as.
- **Pause the merge of high-risk pull requests for the period.** Not taken: the high-risk areas hold the rating path, money, the contracts, authentication, the audit trail, migrations and the project's own rules, so a pause of several weeks would stop most of the product's work.
- **Merge on the maintainer's read alone.** Not taken: it removes the independent reader, and the independent audit is the check that starts from the range and the specification and not from the author's conclusions.

## Decision

- **Period.** From 1 December 2026 until the maintainer ends it with a dated line in `CONTRIBUTING.md` "Review". No cross-review is available in this period.
- **What replaces the cross-review.** A high-risk pull request (one `.github/CODEOWNERS` requests a reviewer for, or one labelled high-risk by hand) merges in the period only when **all three** hold, each stated in the pull request's description:
  1. **An independent audit** by a reader who did not write the change and who starts from the range (`origin/main...branch`) and the specification, never from the author's conclusions or the description. The description names the reader and the range and lists the findings and what was decided about each.
  2. **The maintainer's read of the diff** and check of the evidence, before the push and again at the merge request.
  3. **The workflows its paths fire are green on the exact tree it lands as:** the checkout line is read from a finished run's own log, the squash tree equals that merge's tree, and one merge is in flight at a time. The description names the landing tree and the run that checked it out.
- **How it reads against the rest of `CONTRIBUTING.md`.** In the period, the cross-review is replaced by the maintainer's read and the green workflows on the landing tree, together with the independent audit `CONTRIBUTING.md` "Review" already requires of every pull request; `CONTRIBUTING.md` "Review"'s sentence that the audit and the cross-review are different checks and neither replaces the other is not changed: the audit is not reduced, and nothing claims it is a cross-review. In the period, "cross-review" in rule 4 of the AI-use section of `CONTRIBUTING.md` is read as this rule.
- **The stricter tier.** A pull request that can move a price or open access takes a stricter tier: the rating path and compile, money, loss treatments and anything that changes a fitted or scored number; authentication, permissions and tenancy; a migration, or the immutability and content guards; the audit trail; and every fix for a private report. In addition to the three checks above, it has a second independent audit by a separately briefed reader, given only the range and the specification, the two auditors not seeing each other's findings before both are in; and a reproduction by run: the defect or the behaviour shown on the unfixed tree and gone on the fixed one, with the figures, and for a pricing change the prices before and after to the digit on fixtures frozen before the change. A disagreement between the two audits is decided by the maintainer and stated in the description.
- **The collaborator's standing changes-requested reviews.** The maintainer may dismiss one of the collaborator's standing changes-requested reviews when all four hold: every point of the review is answered by a commit or by a stated decision; the answer is pushed; the audits of the tier have read the answer against the review's own text; and the description lists the review's points one by one with what was done. The dismissal carries one sentence of reason: "answered point by point in the description; no cross-review is available in this period; listed for a later read". The review's threads are then resolved. The core lead never dismisses a review: it asks the maintainer.
- **What does not change.** Nobody merges their own pull request: the core lead merges, one at a time, on the maintainer's MERGE-ACK naming the head, and nobody merges their own work in any other way. Every other rule of "Review" stands.
- **Other pull requests in the period.** In the period no cross-review is requested or re-requested, and the three-working-day fallback of tier 3 does not apply; the automatic review request that `.github/CODEOWNERS` makes is not waited for (nobody makes a request, and GitHub's automatic one is left as it is). The stricter tier governs whatever the path and whoever the author. A dependency-bot update that can move a price or open access (for example a package on the fit, score, rating or numeric path) takes the stricter tier's checks in full (both independent audits and the reproduction, as well as the three checks) or is held; every other dependency-bot update keeps its own rule (no independent audit) and merges in the period on the maintainer's read and its workflows green on the exact landing tree (checks 2 and 3), on the maintainer's MERGE-ACK naming its head.
- **The record.** A pull request merged under this rule says so in one line of its description that names the tier (standard or stricter), and carries the label `no-cross-review`. A dependency update merged under this rule carries the label and one line naming its tier ("Tier: dependency update" or "Tier: stricter"). One running issue, "Pull requests merged in the period with no cross-review", lists them in merge order: number, merge sha, tier, the audits' findings and decisions, and any dismissed review. When the period ends, the collaborator is asked to read those pull requests. That read is a request and gates nothing already merged. A finding from it is a finding like any other.
- **The collaborator's Works.** In the period, a Work of the collaborator may be completed by the core team on the maintainer's word, each one named; #1507 and #1496 are named.
- **In force.** In force from the maintainer's decision of 4 December 2026; this pull request (#2000) was merged on that decision without a cross-review, none being available.

## Consequences

- **Positive:** high-risk work continues in the period, with a reader who is not the author, a second read by the maintainer, and evidence from the landing tree. A pull request merged this way is labelled and listed in its own description, so the later read has a closed set to start from.
- **Negative:** the three checks are not a second domain reader. The independent audit and the maintainer's read are by readers the team already has, and a defect that both miss is found later than a cross-review would have found it. Every high-risk pull request in the period also waits on the maintainer's read, which is a single point of delay.
- **Neutral:** the read when the period ends gates nothing already merged. Its findings are handled as any finding is. The tiers other than the high-risk tier are not changed, except that the stricter tier applies by what a change does, whatever its path: a pull request that can move a price or open access takes it even when no code owner is requested.
