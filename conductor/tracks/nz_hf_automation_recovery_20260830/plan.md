# Implementation plan

- [x] Establish regression cases for exact failed owners, live/successful owners, stale observations, replacement and range conflicts.
- [x] Implement pure recovery transition and stop monitor redispatch while a lease exists.
- [x] Add serialized prepare/retain/recheck/apply workflow with default diagnosis-only mode and main-branch application guard.
- [x] Reproduce contaminated stdout, stale summary, path collision and cross-instance card failures.
- [x] Implement dedicated atomic summary, stderr diagnostics, strict card inputs and always-retained bounded execution receipt.
- [~] Run complete tests, repository quality and workflow validation; record host-tool limitations separately.
- [ ] Verify exact hosted CI, retained recovery artifact and real controlled lease recovery; observe subsequent progress without skipping work.
- [ ] Verify public manifest/card consistency and close only the completed repair scope.

## Review fixes

- [x] Make recovery receipt and workflow-file encoding explicit for cross-platform CI. Commit `a0a4d45`; preview lint, ty and six recovery integration tests passed.

## Raw-retention incident follow-up

- [x] Inspect the actual bounded hosted artifact and distinguish credited capture from retained original bytes; preserve historical credit evidence.
- [x] Pause NZ automatic dispatch after confirming raw directories were omitted.
- [x] Add failing missing/corrupt/WARC/path/restore tests and require original-byte inventory plus clean artifact restore before queue credit; validate locally.
- [~] Verify hosted raw-retention repair and a bounded retained capture. Automatic dispatch remains disabled.
- [ ] Reconcile historic raw gaps and durable storage before enabling sustained backfill; do not classify temporary artifacts as public HF preservation.

- [~] Follow-up: attachment discovery census, no credit for gaps, and safe CI failure reporting. Local validation passed; hosted checks and merge pending. Receipt: attachment-gap-validation.json.


## Bound queue receiving — 2026-12-04

- [ ] Receive the existing private queue producer (#465) and verify its
  complete source receipt. The offline receiver checks exact package digest,
  manifest revision, source run, member and queue hashes, canonical NZ IDs,
  byte budgets and candidate-only scope before any proposed lease.
- [ ] Establish a fresh digest-bound controller state; do not carry old
  credits into a changed queue based on offsets or counts. The new bound
  state requires matching queue digest at reservation and completion and
  a structurally complete durable-readback receipt before queue credit.
  The legacy state remains readable; this does not authenticate receipts
  or authorize its use for a new production run.
- [ ] Integrate the verified private HF retrieval and independent durable
  raw-package verification into the real capture workflow before activating
  a bound queue. Reuse fyi-cli's source boundary and the existing
  raw-inventory verifier; no public artifacts containing unreviewed content.
  Qualify failed readback, wrong queue, expiry, restart and rollback with
  synthetic evidence and an explicitly authorized hosted canary.
- [ ] Keep live source acquisition preferentially 20:00–05:59 Pacific/Auckland
  under existing source terms, shared pacing and approved budgets. Queue
  construction, restoration, verification, reconciliation and approved
  offline analysis are not subject to that window. No changes to the
  disabled source monitor, live limits, rights or external storage scope.


## Durable private raw handoff — 2026-12-04

- [ ] Receive bound queue verification #469. Add a small stored ZIP handoff
  using the existing original-byte inventory verifier, selected-request ID
  equality and sidecar digests. Require immutable private storage revision,
  readback byte equality and restoration verification before credit. This
  tranche is candidate code and fictional tests only.
- [ ] Qualify explicit NZ source/read and private raw-content destination
  scope before enabling the worker. Do not infer raw-content permission from
  the separate private source-index dataset. Configure a scoped storage
  credential and owner-controlled scope; no new credentials in git or logs.
- [ ] Integrate receiving and retention into the actual worker and keep
  original bytes out of public Actions artifacts. Preserve the legacy monitor
  disabled; retain failed leases for exact recovery rather than recapture.


### Worker integration candidate

The existing manual real-backfill worker is proposed to accept only a fresh
digest-bound controller, verify a sealed private queue and slice the exact
selected records before persisting a lease. The old raw GitHub artifact
handoff and redundant curl source probe are removed from this path.
Activation requires an independently approved NZ source/raw-storage scope,
a configured `nz-live-capture` environment and `AUTONOMOUS_NZ_CAPTURE_ENABLED`.
The owner-controlled environment secret `NZ_CAPTURE_SCOPE_JSON` binds schema
`fyi-archive.nz-bound-capture-scope.v1`, source run, queue storage revision,
queue package and queue digests, manifest revision, separate existing private
raw repository, maximum end offset, expiry and authorization digest.
These fields record an authorization boundary; they do not grant rights.
The current checkpoint/queue dataset is not the raw destination. The source
start is checked again after reservation and the runtime must fit the source
scope expiry; the existing minimum two-second pacing is preserved. The
approved scope secret is not echoed or passed as a public workflow input.
The worker verifies private readback and original inventory before credit,
and leaves failed leases held with sanitized failure markers. No raw objects
are uploaded to public Actions artifacts. Keep monitor disabled until its
dispatch and recovery contract is separately reconciled. Scope remains
unconfigured and no live work is authorized by this candidate.
