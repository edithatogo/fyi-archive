# Maximal quality profile

The archive uses Python 3.15.2 from `.python-version` and the committed
dependency lock. The coverage-guided fuzz gate checks its pinned Atheris
candidate's instrumentation before exercising all three archive parsers.

Stable Ruff lint and formatting, ty, tests, coverage, schema/provenance/digest
checks, workflow syntax, SBOM generation, dependency hygiene, and security
checks are release gates. Ruff preview is a separate advisory lane. Strict
basedpyright runs over source, tests, and scripts as a baseline; its current
baseline is 974 findings on 2026-07-14 and must trend to zero before it becomes
blocking.

Pydantic v2 and JSON Schema remain the payload boundaries. PydanticAI, DSPy,
and other LLM orchestration packages are not runtime dependencies and may only
appear in explicitly isolated adapters or experiments.

Freshness reports inspect the committed lockfile and may open upgrade issues;
they never rewrite production dependencies without review.

## Offline security

The offline security workflow starts on same-repository pull requests into
`main`, pushes to `main`, and manual dispatches. Run the pinned scanner in Apple
Container against the exact source and base with networking disabled and with
read-only source and policy mounts. The GitHub job uses a single-use runner
labelled for its run and attempt to verify the scan receipt. The verification
job queues until its runner is available.
