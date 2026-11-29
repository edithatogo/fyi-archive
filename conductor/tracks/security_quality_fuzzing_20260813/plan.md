# Plan: security_quality_fuzzing_20260813

## Implementation

- [x] 1. Harden bounded catalog ZIP ingestion and historical artifact path containment.
- [x] 2. Strengthen Hypothesis property coverage in pull-request CI.
- [x] 3. Add bounded Atheris harnesses and deterministic synthetic seeds.
- [x] 4. Add least-privilege pull-request and scheduled/manual workflows.
- [x] 5. Add dependency audit and workflow/harness contract tests.
- [ ] 6. Record hosted pull-request and scheduled campaign evidence before archiving.
- [x] Run the locked archive suite and all three bounded fuzz targets locally
  on Python 3.15.2. The suite passed 959 tests at 93.49% coverage. The pinned
  Atheris candidate passed its opcode, instrumentation and crash-discovery
  checks through the same installed test entrypoints used by FYI CLI.
  [FYI CLI Linux qualification](https://github.com/edithatogo/fyi-cli/actions/runs/45307156577)
