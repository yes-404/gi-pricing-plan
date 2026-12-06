---
id: ADR-2178
family: decision
title: A held bundle is identified by its content hash and its payload digest together
status: active                 # draft → active → superseded | retired (§1.2a)
created: 2026-11-22
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: cb18d0c9ea82dfcae290fd65acf8b0c1aa6b4d1e
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-239, FR-240, FR-243, FR-268]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2178 — A held bundle is identified by its content hash and its payload digest together

- **Status:** Accepted (2026-12-04; front matter `active`).
- **Deciders:** the maintainer, 22 Nov 2026, on pull request #1947.

## Context

A Rating Version's row records two values for its compiled bundle. The content hash
(`content_hash`, `sha256:`-prefixed) is reproducible from the graph and the pins (FR-239); the
payload digest (`blob_sha256`, bare hex) is the sha256 of the stored bytes, which include the
carried payloads that the content hash does not cover. Two stored bundles can share a content
hash and differ in their payloads, because `resolved_payloads` is not hashed. A process keeps the
bundles it hydrated in a slot, an in-process cache. The slot, the scoring fetch, the Deployment
switch's PREPARE and the batch scoring scratch key each identified a bundle by the content hash
alone.

## Decision

1. **What a process holds is identified by the pair (content hash, payload digest).** A held
   bundle is served only when both match the Rating Version row the request has just read.
2. **The slot is keyed by the pair.** The ref memo maps a ref to the pair. A refusal of a held
   bundle drops every entry with that content hash. The once-per-process refusal audit is keyed
   by the pair too, and its event's `after` carries `payload_sha256` beside `bundle_hash`.
3. **PREPARE names both.** The switch message carries the Deployment's content hash and the
   Rating Version row's payload digest. A process acknowledges only when the bundle it holds
   matches both; a disagreement is refused with `BUNDLE_HASH_MISMATCH`.
4. **The batch scoring scratch key is identified by the pair:**
   `score-batch/{content_hash}/{payload_sha256}/{dataset_version_id}/{chunk_index}`, written and
   read alike.
5. **The slot's key is not obtained by widening the content hash.** `bundle_hash`, `Bundle.content_hash`, `BundleMetadata`,
   `Deployment.bundle_hash` and `DeploymentRow` keep their shapes: no migration, no contract
   change. The digest comes from the Rating Version row, which the content guard holds once the
   version has left `draft` (ADR-2157). `SwitchMessage` is a backend dataclass and appears in
   no contract.

## Consequences

- A request, a worker Job and a PREPARE read the row's digest and compare it with the digest the
  held bundle was loaded under, in addition to the content hash.
- Two stored bundles with one content hash and different payloads are two held entries and two
  audited refusals. Each answers from its own payload.
- What is held is identified by the stored bytes, so two compiles of identical content are two
  held bundles. At capacity 1, two such versions scored in turn evict each other, and each pays a
  blob read and a hydrate. `test_two_refs_may_memo_the_same_bundle` keeps its meaning for two refs
  to one stored row. NFR-494 is not affected: PREPARE warms the one version a deploy names. The
  figure is in the pull request.
- A Deployment records the content hash only; the digest at PREPARE is read from the version's
  row when the deploy or the rollback is made. Recording the digest on the Deployment as well
  would add a column, a migration and a contract change, and is not taken.
- A rollout that has processes on the earlier code and on this code at once has two PREPARE
  message shapes, which is the restart the upgrade note already asks for (FR-243).
