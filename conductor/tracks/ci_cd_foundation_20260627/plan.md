# Plan: ci_cd_foundation_20260627

## Phase 1: Test + quality gates
- [x] 1.1 `tests.yml` (uv --frozen, matrix 3.12/3.14, ruff, pytest+cov, version-check).
- [x] 1.2 `code_quality.yml` (ruff, ty, typos, taplo, actionlint, zizmor).
- [x] 1.3 `check_version_consistency.py` wired as a required gate in `tests.yml`.

### 26 December 2026 follow-up to [#314](https://github.com/edithatogo/fyi-archive/issues/314)

- [~] Restore the read-only observer with a named completion from
  `Code quality and security tooling`. Check push and completion separately.
- [~] Reconcile the editable lock entry after [the 0.21.2 release](https://github.com/edithatogo/fyi-archive/pull/486).
  The version check failed with 0.21.1 in the lockfile. Keep all dependency
  versions and source revisions. The frozen lock and both version tests pass
  on Python 3.15.2. A local simulation with the pinned action dependencies
  (release-please 17.3.0 and jsonpath-plus 10.3.0) updated only the editable
  version for patch, minor and major releases. A same-name registry copy
  remained unchanged. The TOML updater wraps strings with a `value` field.
  Recheck the selector when upgrading the action.
- [~] Fix the two remaining failures on the [test](https://github.com/edithatogo/fyi-archive/actions/runs/51934270516)
  and [workflow lint](https://github.com/edithatogo/fyi-archive/actions/runs/51934270430)
  runs. Check malformed selection JSON and invalid raw directory names
  separately. The clean source archive passed 1,009 tests with 19 skips
  and 91.95% coverage. The pinned actionlint and Pyflakes step passed locally
  with cache access disabled in the observer. Verify both jobs on GitHub.
- [ ] Verify the received commit and confirm the next ordinary release PR
  updates all four version sources. No release is needed for this check.

### 28 December 2026 follow-up to [#488](https://github.com/edithatogo/fyi-archive/pull/488)

- [~] Keep the named quality check and restore direct conflict detection when
  ordinary PR checks cannot start. Require the repository owner as both author
  and actor, a same-repository head and the existing workflow-specific policy.
  Verify the direct event and named completion separately after integration.

## Phase 2: Security + docs + mirror
- [x] 2.1 `codeql.yml`, `scorecard.yml`.
- [x] 2.2 `docs.yml` (markdownlint + vale).
- [x] 2.3 `mirror_sync.yml` (gated on `GIT_MIRROR_URL`).

## Phase 3: Learning loop + hardening
- [x] 3.1 `ci-learning-candidates.yml` → `improvement-backlog.md`.
- [x] 3.2 Least-privilege `permissions:` audit across all workflows.
- [x] 3.3 actionlint + zizmor clean on the full set.
