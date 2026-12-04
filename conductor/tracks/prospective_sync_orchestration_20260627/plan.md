# Plan: prospective_sync_orchestration_20260627

## Phase 1: Sync command

- [x] 1.1 `fyi-archive sync --since last` subcommand: restore HF state, invoke
      `fyi-cli` diff + selective capture, assemble manifest + changes
      (GHA run 28378940339 at d575583 proved restore + real `fyi diff` +
      empty-change verification against HF).
- [x] 1.2 `sync_state.json` high-water management; only advance on verified success.
- [x] 1.3 Unit tests: empty-diff idempotency; new-record propagation; rollback on
      verify failure.

## Phase 2: HF publish + verify

- [x] 2.1 `hf_publish.py` adapter using `upload_large_folder` + hf-xet.
- [x] 2.2 Remote manifest re-download + SHA-256 compare; fail job on mismatch.
- [x] 2.3 `latest_changes.json` validation against `schemas/changes.schema.json`.

## Phase 3: Workflow + health

- [x] 3.1 `hf_sync.yml` (daily cron, concurrency group, no cancel).
- [x] 3.2 Step-summary health line (counts, verify result) committed to
      `conductor/archive_health.json`.
- [x] 3.3 `actionlint` + `zizmor` clean.

## Dependencies / blocking

- UNBLOCKED: seeded-corpus empty-diff proof passed on GHA run 28378940339 with
  `added: []`, `updated: []`, `removed: []`, record_count 1, and remote HF
  manifest verification true. A preceding normalization run 28378701221 proved
  non-empty sync changes publish before verification.


## 2026-12-04 operational correction

The earlier empty-diff proof establishes mirror verification, not prospective
source discovery. The pinned legacy fyi-cli `diff` compares local stores;
restoring the same Hub files and constructing their baseline cannot discover
new source requests. The [3 December sync](https://github.com/edithatogo/fyi-archive/actions/runs/47151587940)
reported zero materialized records, with 33,217 manifest entries. Separate
manifest generation, check time, source observation and durable capture.

- [ ] Receive the local-diff scope/cursor/identity-preservation repair and
  verify exact receiving main. A local diff must not advance source watermarks
  or replace a partial Hub manifest.
- [ ] Use fyi-cli's qualified discovery and capture commands under a bounded
  approved source scope; retain source observation, coverage and failure
  receipts separately from mirror verification. Prefer the Rust source boundary
  once its exact command and end-to-end parity are qualified; preserve the
  legacy Python adapter until then.
- [ ] Publish verified, rights-cleared deltas against an immutable existing
  snapshot without dropping old identities; report conflicts and unresolved
  records rather than treating missingness as deletion. Keep takedown policy
  and independently verified removal decisions separate.
- [ ] Report zero progress, closed dispatch window, real active workers,
  exhausted legacy ID range and genuine source completion separately. No
  change to the existing source-read, pacing, storage or rights authorization.

### Scheduling and progress policy

The legacy 20:00–05:59 Pacific/Auckland window is a local courtesy policy for
live source dispatch, not an upstream prohibition established by this review.
Retain it for bulk source acquisition until approved source terms, shared
pacing, and observed server response support any change. Existing daytime
zero dispatch and overnight cap stay unchanged. Use Pacific/Auckland civil
time, not a fixed UTC offset. No artificial window on private/read-only Hub
inventory, restoration, reconciliation, deterministic transformation,
qualified offline analysis, validation or GitHub maintenance; their own
rights, privacy, capacity and concurrency gates still apply. Separate source
work from compute, and report the applicable blocked reason. Never restart
source collection solely because a processing job failed.
