# Source-only merge-conflict observer proposal

## Scope and task state

- [~] CI-MC01: prepare the additive read-only caller and local evidence.
- [ ] Complete final native checks, existing integration coordination and receiving-run verification before task or phase closure.

This proposal uses source `0e656465c39cc8d48accbb4746ec298d7329ad46`, tree
`9a742804f93be442a75391614c72fff8f151fc6e`, on `main`. It adds only
`.github/workflows/merge-conflict-reconcile.yml` and this record.
The other-open-PR cohort is the retained census classification, not a fresh
claim that every pull request is conflict-free.

This maintenance proposal belongs to the existing CI/CD foundation scope (R-15/R-18) and relates to quality-frontier issue #314 without closing it or reopening completed foundation phases. PR #459 owns its existing dependency/seed-handoff edits; draft PR #460 owns its Qodana workflow and security-track plan. Those source paths, the shared track index, archive controllers and release/version ownership remain unchanged.

## Fixed execution boundary

Both the reusable workflow reference and `standards_revision` input select
`edithatogo/repository-standards@815472862ddc38564816363f1d7d98a9a83306dd`. The exact reusable workflow is
`.github/workflows/reusable-merge-conflict-reconcile.yml`, Git blob
`8f05c4e0f48445c1c45da0027a9f3541a2dd49f2`, SHA-256
`6d88a693cd681cbe03b426679deb68c1b780948c87e8467931eca636a46c90a4`.

The caller grants `contents: read` and `pull-requests: read`, has no local steps
or checkout, and inherits no secrets. The shared job checks out only the pinned
central source without persisted credentials. It can acquire bounded public
Git objects and construct up to two isolated proposals per invocation; it has
an actual 12-minute timeout. It does not execute this repository's application
or scientific/runtime code. Remote branch/PR writes, merges, model execution,
automatic acceptance and computer-wide installation are not authorized.

PR events, default-branch pushes, eligible workflow events, a daily check and
manual invocation wake reconciliation. The self-loop guard excludes the three
central reconciliation names; serial GitHub concurrency may coalesce pending
events. No per-event delivery guarantee is inferred.

## Local qualification and ownership

Complete current file lists were checked for #459 (`002a0be5e736`), #460 (`0a00541765f4`).
None contains either proposed path. The explicit broader owner described above
still controls integration; this file does not claim that role or change it.

The caller passes actionlint 1.7.12 and Zizmor 1.31.1 in offline pedantic mode,
exact canonical source/boundary comparison, and whitespace validation. The same
phase2 source qualification retained 16 negative controls covering mutable or
unknown pins, mismatched source input, write permissions, inherited secrets,
local execution, timeout, concurrency, self-loop/branch guards, duplicate YAML
keys and the shared checkout. The source's 12-minute bound was verified directly.

The existing workflow supply-chain suite passed two cases both before and after the addition, with the same single focused-environment warning. The exact canonical boundary check separately covers this reusable job reference and its selected shared implementation.

Focused tests used CPython 3.15.2 and pytest 9.1.1/PyYAML 6.0.3 tooling.
This is scoped workflow qualification, not a full installed application or
cross-platform acceptance result. Existing test code and thresholds are unchanged.

## Remaining acceptance and rollback

Final proposed-head protected checks, the existing frozen development environment, complete test/coverage and make quality gates remain required. Only the two existing workflow supply-chain tests were executed locally. They pass with one PytestConfigWarning for the repository asyncio_mode setting because this focused tool environment does not install pytest-asyncio; this is not a complete locked environment or application-suite result. The 90% branch-aware coverage threshold and all existing scans remain unchanged. No capture, archive publication, mirror, external registry or live FOI operation was run.

- [ ] Recheck the final published head, current base and exact path ownership.
- [ ] Complete the applicable native and protected checks through normal PR integration.
- [ ] Observe the receiving-default-branch workflow before declaring deployment complete.

Rollback removes only the new caller. No application data, source-adapter
cutover, native filesystem profile, archive state or external service setting
is changed by this proposal.

## Applicable context

- [README.md](https://github.com/edithatogo/fyi-archive/blob/0e656465c39cc8d48accbb4746ec298d7329ad46/README.md)
- [CONTRIBUTING.md](https://github.com/edithatogo/fyi-archive/blob/0e656465c39cc8d48accbb4746ec298d7329ad46/CONTRIBUTING.md)
- [.github/CODEOWNERS](https://github.com/edithatogo/fyi-archive/blob/0e656465c39cc8d48accbb4746ec298d7329ad46/.github/CODEOWNERS)
- [conductor/index.md](https://github.com/edithatogo/fyi-archive/blob/0e656465c39cc8d48accbb4746ec298d7329ad46/conductor/index.md)
- [conductor/workflow.md](https://github.com/edithatogo/fyi-archive/blob/0e656465c39cc8d48accbb4746ec298d7329ad46/conductor/workflow.md)
- [conductor/tracks/ci_cd_foundation_20260627/spec.md](https://github.com/edithatogo/fyi-archive/blob/0e656465c39cc8d48accbb4746ec298d7329ad46/conductor/tracks/ci_cd_foundation_20260627/spec.md)
- [conductor/tracks/ci_cd_foundation_20260627/plan.md](https://github.com/edithatogo/fyi-archive/blob/0e656465c39cc8d48accbb4746ec298d7329ad46/conductor/tracks/ci_cd_foundation_20260627/plan.md)
