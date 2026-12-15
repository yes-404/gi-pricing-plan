# Changelog

All notable changes to this platform that a deployer or a caller of the API needs to know
about. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- **A policy entry can list a checklist, and `POST /api/v1/approval-requests` takes `checklist`, the submission's answers by key; an approval request now records `evidence_ids`.**
  An item is a `key` and a `label`; an entry lists at most 100 and a submission carries at most 100 answers, and a longer list is refused with `422`. A submission that leaves an item missing or unchecked is refused with `422 CHECKLIST_INCOMPLETE`, and one that answers a key twice with `422 VALIDATION_FAILED`, each naming the keys, never the labels; `checked` must be the JSON boolean, and a key, in an item or an answer, is lower-case letters, digits and hyphens, at most 64 characters; an answer for a key the entry does not list is accepted and recorded as sent. A version that does not exist or is not in review is refused for that before its checklist is read. No entry of the default policy lists an item. The module submit routes carry no checklist yet, so until they do, an artifact type whose entry lists items cannot be submitted: its own route refuses it, and `POST /api/v1/approval-requests` takes only a version already in review. A Dataset Version, which has no route of its own, is the exception: the general route submits it with its answers. `evidence_ids` holds the `{kind}:{id}` ids the submitting path resolved and is `[]` for a request made before this change; the submission's audit event records the same list, with the checklist answers as sent (`checklist_answers`) and the entry's item keys at submission (`checklist_item_keys`). A validation rule in review keeps the dry-run report its request pins: a new dry run is refused with `409 RULE_VERSION_IMMUTABLE` at the route, before a job is queued, and a job queued before the submission fails with that code. The migration adds the column with a default of `[]`.

### Changed

- **Every `POST`, `PUT` and `PATCH` now refuses a request body over 1 MiB with `413 PAYLOAD_TOO_LARGE`; only the two upload routes were limited before.**
  The limit is the setting `GIP_MAX_REQUEST_BODY_MIB` (default 1, at most 64). The two upload routes keep `GIP_MAX_UPLOAD_BODY_MIB`, and so does the reference-table version load, `POST /api/v1/reference-tables/{slug}/versions`, until a row maximum and an upload path for a larger table are stated (#2118). This changes an answer: a body over 1 MiB on a write route, such as a manual rate-table edit or a regression suite over 1 MiB, was accepted before and is now refused with `413`; lower the body or raise the setting. Every such operation now declares `413` in the contract.
- **An offset column or a weight column whose type is Boolean is now refused at a fit, at a prediction, on the rating routes, at a backtest, at a fit's diagnostics and at a model comparison; it was accepted before.**
  A Boolean weight column is refused with `DECLARED_WEIGHT_INVALID` on the GLM, GBM and EBM fits, at a backtest, at each arm's diagnostics (train and holdout rows) and at a model comparison. A Boolean offset column is refused at a GLM fit with `OFFSET_REQUIRED_FOR_FREQUENCY` for a `log_column` offset and `MODEL_OFFSET_MISSING` for a `column` offset, and at a GBM fit with `OFFSET_REQUIRED_FOR_FREQUENCY` for `log_column` and `OFFSET_NOT_RECONSTRUCTABLE` for `column`. On `POST /api/v1/models/{id}/predict` the offset values are read row by row, a model offset's source column included, and a Boolean value is refused with `MODEL_OFFSET_MISSING` on a GLM and with the same per-kind codes on a GBM, naming the column and the row. On a quote the same codes are carried by `MODEL_CALL_FAILED`. `POST /api/v1/model-specs/validate` reports a Boolean offset column with the problem kind `offset_missing`. No message carries a value (FR-111, FR-116, FR-121). This changes an answer: a fit, a prediction, a quote, a backtest, a diagnostics run or a comparison that reads a Boolean offset or weight column, and was answered before, is now refused; declare the column as a number.
- **A GLM fit now runs at a fixed OpenMP pool of 4 threads and is judged converged from the solver's final gradient, not from a warning's text; the fit result records the pool in `openmp_threads`.** An iterative fit is refused with `GLM_DID_NOT_CONVERGE` when the gradient reported for its last iteration is not below the spec's `tolerance`, or when it reports none; a closed-form Gaussian fit on the identity link with no L1 penalty is converged, and each cross-validation fold fit is judged by the same rule. A fit whose pool cannot be set to 4, or that runs under `OMP_THREAD_LIMIT` below 4 or `OMP_DYNAMIC` true, is refused with `GLM_THREAD_POOL_UNSETTABLE`. A type-III refit that did not converge gives its factor no test and is recorded as the omission `reduced_fit_did_not_converge`; a refit refused for its thread pool refuses the diagnostics. A GBM transparency job whose GLM approximation is refused stores the refusal's own code rather than `JOB_HANDLER_FAILED`. **This changes an answer:** a fit can now be refused where it was accepted, or accepted where it was refused, because convergence no longer depends on a warning; a fit's coefficients no longer depend on the host's CPU count; and a worker whose environment sets `OMP_THREAD_LIMIT` below 4 or `OMP_DYNAMIC` true now fails every job that makes a GLM fit (ADR-2190; `02` FR-115, FR-172 and NFR-481 as amended 2026-12-14).
- **A rating bundle can now price a Peril Structure with a `separate_model` large-loss treatment; compile refused it with `422 LOSS_TREATMENT_UNIMPLEMENTED` before.** The peril's cost is the frequency times the severity capped at the attachment, with no restoration loading, plus the excess model's prediction times the quote's exposure, on exact decimals. The exposure is read from the quote field that the frequency model's `log_column` offset names. A quote whose exposure is absent or null is refused with `MODEL_OFFSET_MISSING`, and one that is not finite, not above 0 or a boolean with the frequency model's own offset code (`MODEL_OFFSET_MISSING` for a GLM, `OFFSET_REQUIRED_FOR_FREQUENCY` for a GBM), each naming the peril and the column. **This changes an answer:** a structure whose frequency model has no `log_column` offset, or whose excess model is weighted by another column than that offset's, reconciled before. It is now refused with `LOSS_TREATMENT_MISMATCH`, naming `offset` or `weight`, at reconciliation and at compile (`02` FR-189, `03` FR-240). A `spliced` model is still not priced on the rating path.
- **Every Redis client the platform builds now states its socket timeout, connect timeout, retry count and health-check interval; on redis 6.4.0 no value changes.**
  The rate limiter's client, which the scoring and management-API limits use and the readiness probe shares, has 50 ms timeouts and no retry; the deployment-switch subscriber's has no read timeout, a 5 s connect timeout, no retry and a 30 s health check; the tenancy check's and the diff cache's have no timeouts and no retry. In redis-py 6.4.0, a retry repeats the command, and a reconnect with its handshake inside a retried command is repeated with it; the socket connect itself and a command's first connection are not retried.
- **A spliced model whose upper model (`excess_model`) declares an offset of any kind is now refused** with `SPLICE_EXCESS_MODEL_INVALID`, naming `offset`; before, only a `model` offset was refused. The refusal is seen when the spec is validated and when it is fitted; saving a spec does not refuse it. The reason, decided by the maintainer on 2026-12-12: the composition scores the upper model on a quote and has no offset to give it, and the platform cannot tell an exposure column from any other column (FR-127 item 2).
- **The `api` service in `deploy/docker-compose.yml` now restarts after an abnormal end and after a Docker daemon restart or host reboot (`restart: unless-stopped`), and runs under a memory limit, `GIP_API_MEM_LIMIT` (default `3g`, 3 GiB); it had neither before.** A replica stopped on purpose, by `docker compose stop` or by `deploy/roll-api.sh`, is not restarted. The 3 GiB default is an unmeasured starting value: the 2 GiB expansion bound of a compressed upload plus 1 GiB of headroom. Set `GIP_API_MEM_LIMIT` to override it.
- **A stored payload of a pinned artifact that no longer validates is now refused with `409 STORED_ARTIFACT_PAYLOAD_INVALID`, at compile and at load; the compile answered `422 BUNDLE_COMPILE_FAILED` for it before (a stored sub-graph that mounts another answered `422 VALIDATION_FAILED`), and a stored bundle that could not be built after its hash check answered `500 INTERNAL_ERROR` with no event.** The code names the artifact whose payload it is (the rate table for an unreadable factor key reference, the Factor for a Factor payload) and the fields at fault, never a stored value. At load it is a load-guard refusal: one `rating_version.load_refused` event is written. A stored bundle blob that passes its digest and is not a Bundle answers it too. A stored row that no longer validates answers it too, on every route that reads it: a Peril Structure, Factor, Banding, Grouping, model spec or fit result, Rate Table definition, Sub-graph, Custom Objective or saved Rating Algorithm. The Peril Structure `GET` and list routes answer `409` for a corrupt row (one corrupt row makes a list answer 409 where it answered 500 before), and a compile Job over a corrupt row fails with the new code in place of `BUNDLE_COMPILE_FAILED`. A sub-graph submitted with a nested mount is still refused `VALIDATION_FAILED` (422); a stored row that holds one is a corrupt row and answers the new code. A stored bundle blob that passes its digest and does not parse as a Bundle answers the same `409` with `STORED_ARTIFACT_PAYLOAD_INVALID` and its load-refused event, where it answered `409 BUNDLE_COMPILE_FAILED` (the status is unchanged). A client that treats the compile route's `422` or `BUNDLE_COMPILE_FAILED` as the answer to this case must also accept the `409` code, and a client that treats `VALIDATION_FAILED` as the answer for a stored nested sub-graph must too (`03` FR-217, FR-240, FR-267). A model Job (a fit, a prediction, a backtest, or the read of a counterpart or an approval's model) over a corrupt stored model row now fails with `STORED_ARTIFACT_PAYLOAD_INVALID` in place of `JOB_HANDLER_FAILED`. A carried model whose fit result is not an object, is null or names an unknown model type is refused at load under the same code, with its event and no stored value, and the read-only stored-bundle sweep lists it as an offender. Creating a Rating Version over a saved Rating Algorithm that no longer validates answers `409 STORED_ARTIFACT_PAYLOAD_INVALID`, where it answered `422 MODEL_REFERENCE_MODE_INCONSISTENT`; that code stays for an algorithm that validates and whose reference mode is inconsistent.
- **A Peril Structure with a `separate_model` large-loss treatment can now be reconciled; the request answered `409 LOSS_TREATMENT_UNIMPLEMENTED` before.** The excess model joins the models the structure resolves, and it is held to the same holdout check and approval check as the other component models. The request is refused with `409 LOSS_TREATMENT_MISMATCH`, naming the peril and the field, when the excess model is not an `excess` model, when its attachment or limit differs from the structure's, when the base model is not capped at the attachment, or when the peril uses the `burning_cost` method (field `method`). A reconciled `separate_model` peril reports its base part, its excess part, the attachment and the limit. It also reports the observed burning cost below and above the attachment when the observed column belongs to that peril alone. Other kinds report none of these fields. The excess model predicts a cost per unit of exposure, so each holdout row's prediction is multiplied by that row's exposure before the rows are summed. Creating a structure whose excess model does not resolve, or is not fitted, is now refused with `404 NOT_FOUND` or `409 MODEL_NOT_FITTED`, as for any other component model; it was accepted before. A reconciliation request is also refused with `409 LOSS_TREATMENT_MISMATCH` when the stopped model is in the frequency role (field `kind`), when the excess model's declared response is not `burning_cost` (field `response`), when the excess model's declared weight is not the request's `exposure_column` (field `weight`), or when the excess model declares an offset (field `offset`), which would count the exposure twice. When the observed split is absent, the reconciliation view says why: the structure has more than one peril, or the holdout gives no claim count. The observed split reads the claim count as the burning-cost `excess` fit does: a row with no claim is in neither part, and a null, non-finite, negative or fractional count fails the reconcile Job with `LOSS_TREATMENT_CLAIM_COUNT_INVALID`, naming the column. Every holdout row is read, a row with exposure 0 included. A bundle compile still refuses a `separate_model` peril.
- **A Model Spec now accepts the `excess` and `spliced` loss treatments, and the model spec's hash is version 12, so a new spec's digest differs from the digest version 11 gave it.**
  An `excess` treatment carries an attachment and an optional limit in integer minor units, and on a burning-cost response its `claim_count_column`, and is fitted on the GLM, GBM and EBM arms. A burning-cost `excess` spec must declare its weight, the exposure column: one that does not is refused with `422 VALIDATION_FAILED` naming `weight`, because the attachment cuts the row's average claim and the exposure is never taken as 1. A `spliced` treatment carries a splice point and the references of its `excess_model` and `exceed_model`; its fit is the lower part, and the exceed model must be a binomial GLM with a logit link. A malformed treatment is refused with `422 VALIDATION_FAILED`, naming the field at fault. New refusal codes: `LOSS_TREATMENT_RESPONSE_UNSUPPORTED` (the treatment does not apply to the response), `LOSS_TREATMENT_CLAIM_COUNT_MISSING` (a burning-cost `excess` without its claim-count column) and `SPLICE_EXCESS_MODEL_INVALID` (an unusable reference of a splice, the message naming which and why), each named in a spec's validation before a Job exists and as the code of a failed fit Job, and `LOSS_TREATMENT_CLAIM_COUNT_MISSING` also as the code of a failed backtest Job whose frame lacks the column; and `LOSS_TREATMENT_CLAIM_COUNT_INVALID` (a null, non-finite, negative or fractional claim count), raised where the column's values are read, as the code of a failed fit or backtest Job. `POST /api/v1/models/{id}/predict` and a backtest request refuse a `spliced` model with `409 LOSS_TREATMENT_UNIMPLEMENTED` until its composition is built; an `excess` model is scored like any other model. A digest stored under version 11 is kept and no longer matches, so the same spec submitted again fits a new model instead of reusing the stored one (FR-127, FR-206).
- **A Model whose Dataset Version was validated by a run of a Rule Set version with an unapproved or missing member is now refused final approval with `409 RULE_NOT_APPROVED`; it was approved before.**
  The check reads the report the Dataset Version stores as its `validation_report_id`, the Rule Set version that report names, and each enabled member of it: a member whose rule is missing from the workspace, or whose rule is not `approved` today, refuses. The refusal names each offending rule. It runs inside the approval decision, in its transaction, at final approval only; the Model and its approval request stay in `review`, and no stored Dataset Version or report is rewritten. A Model already approved is not changed. A rule approved after the run is not examined by this check (FR-50).
- **The checkpoint of a batch scoring run gained parts in its key, and earlier checkpoints are not read.** A chunk is now stored under the bundle, the Rating Version reference, the scored table, the chunk size, the Dataset Version, the chunk index and the worker's version and build. A run that was cancelled before the upgrade is scored again in full, and a run resumed after a deploy scores again the chunks an earlier build wrote. No sweeper exists: chunks stored under the earlier format, and the chunks of a cancelled run left under a build that is no longer deployed, stay in the scratch store and are not read.
- **The generated cases of a regression run now draw a `string` input that declares a `domain` from that domain, as they do for an `enum`, keeping the values its `pattern` accepts; they drew arbitrary text before. The generator version a run records is now `<hypothesis version>+gen2` (it was the bare `hypothesis` version), so a run recorded earlier no longer matches the installed generator and its cases are not regenerated from its seed.** A recorded run keeps the cases it stored and still replays. A domain none of whose values matches its pattern refuses the generation, naming the input. (#1715)
- **`POST /api/v1/custom-objectives` and `POST /api/v1/custom-metrics` now refuse a JSON boolean or a numeric string as a template parameter in `params` with `422`; they coerced `true` to `1` and `"5"` to `5` before.** Send a JSON number: an integer for a money-kind parameter (integer minor units, so `{"cap": 1000}` stays an integer), a number for any other (#1904).
- **`POST /api/v1/models`, `POST /api/v1/model-specs/validate` and `POST /api/v1/peril-structures` now refuse an `evidence_blob` that is absent or that the workspace cannot read, with `422 EVIDENCE_BLOB_UNREADABLE`;** they accepted any digest before. Upload the evidence first. Stored models and structures are not re-checked (FR-127, FR-189).
- **A Grouping with a parent now refuses a value that is a source level of one of its
  ancestors (`GROUPING_VALUE_AT_ANCESTOR_LEVEL`).** A fit refuses a grouping Factor that maps none of its column's values
  (`GROUPING_MAPS_NO_VALUE`) and reports the rows and exposure it does not map
  (`grouping_unmapped` on the fit result). Creating a Grouping with a parent requires the
  parent to exist and the levels to chain (`GROUPING_PARENT_NOT_FOUND`,
  `GROUPING_CHAIN_LEVELS_MISMATCH`, 422). The `error` message counts
  the levels it did not map and no longer lists them. A Rating Version compiled after this
  release records its Groupings' chain; a draft with a chained Grouping gets a new hash at
  its next compile (FR-239, ADR-2161). A Bundle stored before it keeps pricing as it
  did until its version is reissued. A way to list those that do not follows in a later change. A process holds a hydrated
  bundle under its content hash together with the payload digest its Rating Version records, and a
  Deployment's PREPARE compares both (FR-243, ADR-2178).
- **A GLM now refuses a level of a categorical Factor that its fit never saw, unless the Factor
  declares `map_to_base`; it scored such a level as the base level before.** A Factor gains `unseen_level_behaviour` (`error` or `map_to_base`;
  unset refuses), on `POST /api/v1/factors` and in the factor form. The refusal is
  `UNSEEN_LEVEL_BEHAVIOUR_REQUIRED`: `409` on the prediction route, `MODEL_CALL_FAILED` carrying
  that code on a quote. The same Rating Version can therefore refuse a quote it used to price
  (FR-239). To keep the earlier result, post the Factor again with `map_to_base`, refit, and
  issue a new Rating Version (FR-2143). A Factor's declaration changes only by a new Factor version, which a
  refit pins in a new model and a new Rating Version pins in a new bundle hash (FR-239,
  FR-2143). Run `scripts/sweep-unseen-levels.py` before upgrading: a version it lists will
  refuse the quotes it names until a new model is approved, and a batch carrying many such rows
  can abort above `rating.batch_abort_failure_rate`. A version whose GLM has an indicator term for
  a level its numeric input can never produce refuses every quote on that path, not only the
  affected values; the sweep lists such versions as `NOTEXAMINED-NUMERIC-TERMS` until their models
  are refitted. The sweep examines each GLM in a bundle and counts a model of another family (a
  GBM or an EBM, which keeps the FR-131 refusal) on `not-examined-other-family`; a model with no
  fit result, no model type or an unknown one makes its version unreadable, and each unreadable
  line names the version and one word only: a reason word, the refusal's registered code, or the
  exception's type when the refusal carries no registered code. The GLMs of every version are examined, whatever else the version pins: a reachable class in a GLM is listed and counts in the exit code even when the version also pins a model of another family. A version with no reachable class and a model of another family is listed as `not-examined-other-family`, never as `NOTREACHABLE`, and its line says that its GLMs were examined and its other models were not. A version whose every
  undeclared identity Factor cannot be reached by a quote, and that carries no other class and no line the sweep did not examine, is
  listed as `NOTREACHABLE`, with the reason word `closed-input` or `not-scored`, and `PLAIN` is
  what the sweep cannot classify. A Factor a GLM takes only as an operand of a cross is judged
  on the levels the cross's cells show for it: a cross that lacks a level the input admits leaves
  the version `PLAIN` (exit 1), as the scorer refuses that level; an operand the sweep cannot
  examine (an `expression` with no Banding, a spline, a polynomial or an offset) also leaves it
  `PLAIN`, and every `NOTREACHABLE` line says that an offset chain of three models is not checked
  (#1943, to be fixed by #1949). The sweep also adds a
  `glm models examined: N` line and one `not-examined-other-family <version>` line per version
  pinning another family. The sweep also changes what it prints for a version with an
  `expression` Factor that has no Banding and has relativities: it now lists it `PLAIN` (exit 1),
  where it listed no class. A version the runtime cannot load (a GLM whose Factor the bundle does
  not carry, or whose fit names a level its Factor cannot produce) now reads `UNREADABLE`, with the
  refusal's registered code, or the exception's type when the refusal carries no registered code (exit 2), where
  it was classified: the sweep takes what is scored from the
  runtime's own loader. The
  backtest and model comparison views show the count of rows left out on an unseen level with its
  exposure, as the diagnostics view does. Diagnostics, comparisons
  and backtests leave
  rows on such a level out of their figures and report the count and exposure; the model detail
  view lists each banded null level, Grouping target and interaction cell the fit has no
  relativity for.
- **Scoring now refuses a numeric input the engine cannot hold exactly; it priced silently, or
  failed with a 500, before.** `POST /api/v1/score` and `POST /api/v1/score/compare` refuse a
  Rating Input, or any key in a quote's inputs written as a number with a fraction or an
  exponent, or as `NaN`, `Infinity` or `-Infinity` (by key path, nested keys included), whose
  value does not round-trip through a float, or whose float the engine's decimal cannot hold.
  Integers are not checked. On the batch path only a `Decimal`-typed dataset column is checked;
  a float column is unchanged (FD 2123). The refusal is `422` `INPUT_CONTRACT_VIOLATION` (an RFC 9457 problem)
  naming the key path; the value is never echoed. Three kinds of value are refused:
  - **More than 15 significant digits.** `0.82469000000000000002` was rounded by the JSON parse
    and priced as the rounded value; it is refused now.
  - **A value that underflows to zero**, such as `1e-400`. It priced as `0.0`; it is refused now.
  - **A value outside the engine's decimal**, which fails in the engine as measured: a scale
    above 28 digits after the point (every non-zero value below about `1e-28` in magnitude,
    such as `1.5e-28`, a subnormal such as `5e-324`, and the smallest normal double
    `2.2250738585072014e-308`) or a magnitude of 2^96 (about `7.9e28`) or more. These were a
    `500` `INTERNAL_ERROR` (`RATING_EVALUATION_FAILED` in `pricing-core`) before; the code
    is now `INPUT_CONTRACT_VIOLATION`, `422`.

  **What a caller must do:** send at most 15 significant digits and at most 28 digits after the
  point, with a magnitude below 2^96 (`7.9e28` is accepted), or zero.
  A value that meets this prices as before; `0` and `-0` are accepted and equal.

- **The contract drift guard now fails on a property below the top level (reached through `properties`, `items`, unions and `allOf`; map values under `additionalProperties`/`patternProperties` are not walked yet, a later slice of #1918) that exists in the generated
  schema or the published contract only, unless it is declared with a reason** (Part of #1918; no
  contract file changes). It lists the 85 such paths that exist today, each with the side it is on, which a test recomputes. A change that adds a nested
  property to one side only now fails the guard.

- **The expanded size and the entry count of an uploaded workbook (`.xlsx`) are now bounded before a reader opens it** (Closes #2035; FR-2188, NFR-2189).
  The source preview, the ingestion job and the rate-table import refuse with `422` an archive the
  standard library cannot read to its end (more than 2,000 entries, duplicate or overlapping
  entries, an encrypted entry, a compression method other than stored or deflate, a size the data
  does not match) and with `413 REJECT_RATE_EXCEEDED` one that expands past the limit: the new
  setting `GIP_UPLOAD_XLSX_MAX_EXPANDED_MIB` (default 128 MiB), or 32 MiB for a rate-table import.
  A `.xlsx.gz` or `.xlsx.zst` is held to the same limit. A workbook is read off the request loop on
  a bounded pool; when it is full the answer is the new `503 UPLOAD_READ_BUSY` with `Retry-After`.
  The re-written copy is a temporary file in the default temporary directory (deflated, removed when
  the read ends); on a host whose temporary directory is memory-backed it costs memory up to the limit.

### Fixed

- **A Dataset Version's history now holds its ingestion and schema-correction events.** The two events were recorded under a reference the history does not match (the Dataset's uuid in place of its slug, or the version's uuid with no version number). Events stored before this release keep their old reference and are not in the history. (#2093, FR-369, FR-383)
- **Six more events are now recorded under their subject's own reference, so an artifact's history holds them.** A Dataset's dictionary and owner changes (before, `dataset:<slug>` with no version) and its subject purges (before, the Dataset's uuid) are in the Dataset's history, `dataset:<slug>@1`. A recorded split (before, the Dataset's uuid) is in its parent version's history. A Model's transparency event (before, the Model's uuid with no version) is in the history of `model:<family slug>@<version>`. A Reference Table's creation (before, no version) is recorded under `reference_table:<slug>@1`, the reference of its first version, so that version's history begins with the creation. Events stored before this release keep their old reference and are not in those histories. (FR-369, FR-383)
- **A subject purge of an unknown Dataset, or of one in another workspace, is now `404 NOT_FOUND`, and nothing is recorded.** Before, the purge was recorded in the caller's workspace under the Dataset id that was sent. **A transparency artifact for an unknown Model, or for one in another workspace, is likewise `404 NOT_FOUND`**, and no row or event is written; before, both were written in the caller's workspace. (FR-81, FR-369)

### Security

- Two advisories are published for the GLM change above (#1882), both fixed on `main` at
  `91ff121d`: [GHSA-7cv4-xv7v-54hx](https://github.com/yes-404/gi-pricing-plan/security/advisories/GHSA-7cv4-xv7v-54hx)
  (a GLM priced a categorical level its fit never saw as the base level, with no error) and
  [GHSA-43fr-2vhc-hf2p](https://github.com/yes-404/gi-pricing-plan/security/advisories/GHSA-43fr-2vhc-hf2p)
  (a GLM term on an identity Factor was scored at 0, so the quote was priced at the base level,
  when the term was not the first of its column and the scoring column was numeric).

### Upgrade notes

- **Do not enable blob garbage collection before backfilling bundle-blob references.** A Rating
  Version compiled before this release stores its compiled bundle blob with `ref_count` 0, so
  enabling garbage collection first can delete a live bundle; backfill the references first
  (FD-2135, OQ-1943).
