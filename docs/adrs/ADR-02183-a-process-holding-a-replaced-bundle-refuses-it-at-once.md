---
id: ADR-2183
family: decision
title: A process holding a replaced bundle refuses it at once
status: active                 # draft → active → superseded | retired (§1.2a)
created: 2026-12-04
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: d7318907a202c74ee908be7c06e7d97820608309
supersedes: [ADR-2157]         # in part: decision 6 only, see the status line
superseded_by: ~
corrected_by: []
relates: [FR-239, FR-240, FR-243, ADR-2157, ADR-2178]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2183 — A process holding a replaced bundle refuses it at once

**This record supersedes decision 6 of ADR-2157 only.** Every other decision of ADR-2157 stands.

- **Status:** Accepted (2026-12-04; front matter `active`).
  - It supersedes ADR-2157 for decision 6 only. Every other decision of ADR-2157 stands.
  - ADR-2157's text is not edited; its status line and index row say it is superseded in part.
- **Deciders:** the maintainer, on pull request #1947.

## Context

Decision 6 of ADR-2157 says: "The hold is made at load. A process that already holds a bundle
keeps it until it loads again." ADR-2178 keys the slot by the pair of the content hash and the
payload digest. A process that holds a bundle under one pair does not hit when the Rating Version
row now records another pair, so decision 6 no longer describes what a holder does.

## Decision

1. **A held bundle answers only when the Rating Version's row could not be read.** A failure of
   that read, whatever it is, serves the bundle the process holds for the ref (NFR-497).
2. **Once the row is read, a held bundle serves only when its pair of content hash and payload
   digest is the row's.** Otherwise the stored bytes are read and loaded, or the request is
   refused: a held bundle of another pair never answers. A failure to read the bytes, a payload
   digest that disagrees, a record that does not validate and a load guard each refuse; any
   other error after the row is read is raised as an error.
3. **A decided refusal stays a refusal whatever its Audit Event write does.** A failed write is
   logged and raised as its own error; it is never answered by a held bundle.
4. **The hold is still made at load.** The check against the row's recorded hash runs when a
   bundle is loaded, as decision 6 of ADR-2157 says; what changes is that a replaced row forces a
   load.

## Consequences

- `FR-240` carries a dated amendment that says this, and `03` section 4.12 says it of the event.
- A test holds a bundle, replaces the row's recorded digest, and asserts the refusal at the next
  request (`test_a_replaced_bundle_is_held_by_the_database_and_refused_by_the_loader`).
- ADR-2157's text is not edited; its status line and index row record the partial supersession.
- This record and ADR-2178 are accepted with or before the merge of the pull request that
  carries them.
