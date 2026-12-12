---
id: ADR-2186
family: decision
title: A held bundle is found by workspace, reference and payload pair
status: active                 # draft → active → superseded | retired (§1.2a)
created: 2026-12-06
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: ccae4fc60520ed78da3deaedde8e135accbc5f4c
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-243, NFR-497, NFR-498, ADR-2178, ADR-2183]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2186 — A held bundle is found by workspace, reference and payload pair

- **Status:** Accepted (2026-12-06; front matter `active`). It extends the key ADR-2178 decided;
  ADR-2178 is not edited and is not superseded.
- **Deciders:** the maintainer, on the pull request that carries this record.
- **Related:** `03` FR-243, NFR-497, NFR-498; ADR-2178; ADR-2183.

## Context

ADR-2178 identifies a held bundle by its content hash and its payload digest together. The slot
also keeps a memo from a Rating Version reference to that pair, so that a request whose row read
fails can be answered by the bundle the process holds (NFR-497, ADR-2183 decision 1).

A reference (`rating_version:<slug>@<version>`) names a Rating Version within one workspace: the
uniqueness of slug and version is per workspace (`uq_rating_versions_slug_version`). The slot's
keys therefore carry the workspace.

Options considered:

- **(a) The workspace in the reference memo only.** The held entries stay keyed by the pair.
  Rejected: the held entries and the refusal record would have a different key from the memo.
- **(b) The workspace in every map the slot keeps.** Chosen.

## Decision

1. **The reference memo is keyed by (workspace, reference).**
2. **A held entry is keyed by (workspace, content hash, payload digest).** Two workspaces whose
   rows record the same pair hold two entries.
3. **A refusal evicts the entries of the workspace it was made in**, every payload held under
   the refused content hash.
4. **The refusal record is keyed by (workspace, content hash, payload digest).** A refusal is
   audited once per process for each key.
5. **The slot builds the keys itself.** Its methods take the workspace; a caller passes the
   workspace it read the row for and never assembles a key.

## Consequences

- **Positive:** every caller of the slot passes the workspace; a type checker refuses a call that
  omits it.
- **Negative:** capacity is per process and shared by all keys, so a load can evict an entry
  that is held. That affects only whether the degraded read is available. Two workspaces that
  hold the same pair hold it twice.
- **Neutral:** the refusal record (`first_refusal`) is keyed as decision 4 states. Tests:
  `backend/tests/test_held_bundle_is_found_by_workspace_and_reference.py` and its PostgreSQL
  companion `..._db.py`.
- This record is accepted with or before the merge of the pull request that carries it.
