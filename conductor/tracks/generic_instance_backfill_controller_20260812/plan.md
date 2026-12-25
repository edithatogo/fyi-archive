# Plan

## Phase 1: Contract and inventory

- [ ] Inventory every live-source, Internet Archive, artifact-download, and
  publication network path; classify each by owning repository.
- [ ] Define the versioned instance-registry and handoff-package schemas.
- [ ] Add contract fixtures shared with `fyi-cli` and `foi-process`.
- [ ] Record the current NZ workflow/run/state baseline without changing it.

## Phase 2: Registry consolidation

- [ ] Move executable instance settings and legal/profile metadata into one
  schema-validated declarative registry.
- [ ] Generate Python runtime objects and workflow matrices from that registry.
- [ ] Add uniqueness, URL, rate-limit namespace, storage-target, and status tests.

## Phase 3: Source adapters

- [ ] Add or extend versioned `fyi-cli` adapters for live discovery/capture and
  Internet Archive CDX/replay discovery.
- [x] Migrate the reusable all-instance CDX inventory workflow to the pinned
  `fyi-cli` CDX adapter while retaining adapter checkpoints and receipts.
- [ ] Replace direct `fyi-archive` source-network calls only after fixture and
  hosted shadow parity is green.
- [ ] Enforce the network ownership boundary in CI.

## Phase 4: Generic controller

- [ ] Generalise lease/checkpoint/requeue state from NZ offsets to instance jobs.
- [ ] Add a reusable `workflow_call` capture workflow and one registry scheduler.
- [ ] Preserve bounded concurrency, health gates, failure artifacts, and
  evidence-backed lease release per instance.

## Phase 5: Durable handoff

- [ ] Assemble immutable packages with manifests, process-event and attachment
  sidecars, checksums, provenance, coverage, and takedown revisions.
- [ ] Publish ordered deltas and periodic compacted snapshots to durable archive
  storage; treat Actions artifacts as receipts, not the sole data plane.
- [ ] Validate the package in `foi-process` before mining or publication.

## Phase 6: NZ shadow and cutover

- [ ] Run the generic controller beside the active NZ controller over the same
  bounded ranges without duplicate source load.
- [ ] Require exact queue/case/event/attachment/revision/checkpoint parity and
  equivalent retry and takedown behavior.
- [ ] Cut over NZ only after hosted evidence is linked to #370 and #196; retain
  a documented rollback window.

The [source-switch rehearsal](../../../docs/offline-seed-handoff.md#nz-source-switch-rehearsal)
verified raw capture parity and rollback on a fictional case with an attachment
and on a retained NZ case with no attachments. A second fictional case showed
that identical attachment rows can conceal missing legacy payload bytes. The
parity gate rejected the batch.

[NZ source-index run 46330097076](https://github.com/edithatogo/fyi-archive/actions/runs/46330097076)
retained a resumable checkpoint. All 89 saved pages and 89,000 observations
verified locally. Pagination remains incomplete, so the checkpoint cannot
qualify a production queue.

### Finish the NZ source index

1. Confirm the saved checkpoint is still available and no NZ source-index run
   is active. The workflow is manually disabled; enable it only after a new
   source-read allowance is authorized. Resume it using the authorized total
   page cap. Keep the page size at 1,000.

   ```sh
   max_pages="${NZ_AUTHORIZED_PAGE_CAP:?Set the authorized total page cap}"
   gh workflow run nz_historical_source_indexes.yml --repo edithatogo/fyi-archive --ref main \
     -f resume_run_id=46399431577 -f page_size=1000 -f max_pages="$max_pages" -f max_runtime_seconds=600
   ```

2. Accept the resulting artifact only if the run succeeds, `retrieval_status`
   is `complete`, `pagination_complete` is true, and the raw CDX export
   matches its recorded SHA-256. First implement and verify a hosted handoff
   that runs `scripts/build_reconciled_backfill_queue.py` using that index,
   retrieval evidence and the accompanying `latest_manifest.json`, then
   retains the queue and digest in private Hugging Face storage. Do not
   download the index or source files to an operator's computer. Match the
   queue count to the manifest's non-dry-run entries and retain the queue
   digest and source run ID before acquiring any production lease.
3. If pagination is incomplete, retain the new checkpoint and report the
   last verified page. A continuation that makes no progress calls for
   diagnosing the recorded failure before trying again.

[The authorized continuation](https://github.com/edithatogo/fyi-archive/actions/runs/46390762210)
timed out on each of its three export attempts. The retained artifact
`15364217295` verified at 109 pages and 109,000 observations. Its original
89 pages match the previous artifact byte for byte. The new checkpoint has
a resume key, and the queue builder rejected the incomplete snapshot.

A second authorized continuation,
[run 46396933136](https://github.com/edithatogo/fyi-archive/actions/runs/46396933136),
retained 145 verified pages and 145,000 observations. All 109 earlier pages
matched the preceding artifact. Its three exporter attempts timed out.
[Run 46399431577](https://github.com/edithatogo/fyi-archive/actions/runs/46399431577)
then reached the authorized ceiling of 150 pages and 150,000 observations.
Its retained checkpoint matches the earlier 145 pages and has a resume key.
The snapshot remains incomplete, and a higher page cap is needed to continue.

The 89-, 109-, 145- and 150-page artifacts are preserved in the
[private NZ evidence dataset](https://huggingface.co/datasets/edithatogo/fyi-archive-nz-private-evidence).
The hosted transfer verified their sizes and SHA-256 digests against GitHub
and checked the uploaded bytes again. The 150-page artifact's SHA-256 is
`f68cce624e0f56f14cb6d15ce3f9018d737cca9821dbdd8156e9d4c4ff5cc13e`.
See [transfer run 46414654669](https://github.com/edithatogo/fyi-archive/actions/runs/46414654669)
and [earlier-checkpoint transfer run 46416644256](https://github.com/edithatogo/fyi-archive/actions/runs/46416644256).
A hosted queue handoff implementation is proposed: use the existing queue builder
and private mirror, pin the public manifest commit and SHA-256, verify completed
CDX bytes, and preserve the queue and receipt privately. Acceptance still requires
hosted verification with a completed, authorized source inventory. No production
lease or cutover follows from a candidate queue. The original
61-page continuation allowance is exhausted; no further source reads are
authorized by these preservation runs.

### Verify one hosted shadow case and one Wayback replay

1. Choose one small public NZ request from the verified queue with a single
   direct same-origin attachment. Confirm its numeric ID and canonical slug.
   Approve the exact public paths and bounds for the authority feed, request
   JSON, HTML page and attachment. Apply the existing robots and pacing rules.
   Use the attested Rust CLI 0.1.2 `fetch-source-resource` command once per
   approved resource. Verify a public request URL in the authority feed.
   Confirm the attachment inventory before fetching its body.
2. Verify the saved result, raw bytes, receipt and WACZ linkage for each
   resource. Feed the same frozen case to the legacy adapter through its mock
   transport and to the Rust archive importer. Use the
   [existing source-switch rehearsal](../../../docs/offline-seed-handoff.md#nz-source-switch-rehearsal)
   to compare the queue identity, original response and attachment bytes,
   event and attachment IDs, and revisions. Restore the legacy checkpoint
   in the shadow directory. Require the same completed IDs and zero new
   events on resume.
3. Choose one HTTPS CDX row with independently verified replay response size,
   status and SHA-256. Reuse a retained reference for the exact URL and
   timestamp when available. If one is unavailable, authorize one bounded
   baseline Wayback read before approving the Rust replay. Take the expected
   payload fields from this reference and preserve the CDX fields as source
   metadata. Use `fyi_system.internet_archive_replay.seal_selection` from the
   pinned CLI release source at `c9b0446`. Run the
   [Rust replay](https://github.com/edithatogo/fyi-cli/blob/c9b0446b5a12d02340c483d230e3d772f082fd2b/docs/rust-wayback-replay.md)
   with `--max-rows 1`, the exact target host and approved byte, time and
   redirect limits. Verify the response files, result, receipt and WACZ
   offline. The [July pilot](https://github.com/edithatogo/fyi-archive/actions/runs/30249689603)
   and [July batch](https://github.com/edithatogo/fyi-archive/actions/runs/30250787474)
   have no retained GitHub artifacts.
4. Record the two outcomes and their private evidence digests here. If parity
   fails, use the frozen evidence to isolate and fix the gap before any
   further hosted reads. The existing cutover decision requires both
   accepted outcomes and evidence linked to #370 and #196.

The retained NZ catalog and CDX checkpoint identified one public
attachment-bearing case and one Wayback row for the same request. Numeric
attachment URLs are accepted when they agree with the verified request ID
and canonical page. The offline comparison checked three fictional source
responses, one attachment, and zero new events on rollback. Exact hosted
authorization and evidence for the real case remain open.

## Phase 7: Next instance

- [ ] Select the next archive instance from evidence-backed readiness, not a
  country loop.
- [ ] Require source rights, retention, removal, threat-model, and publication
  decisions for that instance before promotion.
- [ ] Keep capture approval separate from public archive and process publication.


## NZ publication recovery — 2026-12-04

The scheduled [HF sync](https://github.com/edithatogo/fyi-archive/actions/runs/47151587940)
verified 33,217 indexed records with zero materialised records and no added,
updated or removed rows. The [historical controller](https://github.com/edithatogo/fyi-archive/actions/runs/47285064146)
reports 33,244 captured records, zero pending batches and active workers, so
it dispatched no new work. These populations are not yet reconciled.
The [monthly publication run](https://github.com/edithatogo/fyi-archive/actions/runs/46750506324)
failed before any publication because no merged backfill manifests remained
downloadable. Successful workflow metadata is not a durable input receipt.

- [ ] Receive the non-destructive publication repair; monthly publication
  must never delete independent raw package/evidence roots. Missing artifacts
  remain a blocking failure, not an empty-success publication.
- [ ] Reconcile 33,244 controller-reported records with the 33,217 public
  manifest IDs; verify worker age/status and lease evidence, not a count-only
  comparison; do not force-release active leases.
- [ ] Recover any remaining verified merge manifests by immutable receipt.
  If unavailable, identify exact affected ranges and prepare bounded,
  rights-approved recovery without assuming the source can be reread.
- [ ] Seal future merge deltas and raw package inventories into approved
  durable storage with readback receipt before marking a batch complete.
  Use the existing capture/package and HF mirror path; Actions artifacts
  are temporary execution evidence. Distinguish private retention from
  permission to publish. Never derive archive completeness from record counts.
- [ ] Consolidate independently verified, eligible manifests against the
  pinned public baseline, preserve identities/takedowns and refuse regressions.
  Require count and hash reconciliation, then dry-run and explicitly qualified
  publication. No public write or source read authorized by this entry.


### Additive consolidation candidate

The [October publication](https://github.com/edithatogo/fyi-archive/actions/runs/36848188458)
proposed 205 records against 33,217 remote; [November](https://github.com/edithatogo/fyi-archive/actions/runs/41298371645)
proposed 200. The count-regression guards correctly refused both.
Use the existing manifest CLI's additive candidate mode, with the exact
verified baseline as the first input and individually verified delta manifests
after it. It rejects cross-source, cross-jurisdiction, duplicate, synthetic
and conflicting records, rather than silently overwriting metadata or
reconstructing absent bytes. Historical versions remain immutable. A
conflicting overlap requires a provenance-reviewed update or takedown decision,
not an override of the safety check. This is offline candidate construction;
the source/rights and destination gates, exact Hub parent revision,
independent union/readback receipt and receiving verification remain necessary
before any automatic publication. The scheduled workflow still refuses
unavailable evidence.
