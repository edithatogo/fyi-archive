"""Contracts for safe publication workflow modes."""

from pathlib import Path


def test_seed_dry_run_skips_live_request_discovery() -> None:
    workflow = Path(".github/workflows/publish_archives.yml").read_text(encoding="utf-8")
    dry_run_guard = 'if [ "$SEED_DRY_RUN" = "true" ]; then'
    assert dry_run_guard in workflow
    guard_start = workflow.index(dry_run_guard)
    discovery_start = workflow.index("uv run fyi discover", guard_start)
    assert workflow.index("else", guard_start) < discovery_start
    assert "Seed dry-run requested; skipping live request discovery" in workflow


def test_publication_dry_run_skips_remote_backfill_verification() -> None:
    workflow = Path(".github/workflows/publish_archives.yml").read_text(encoding="utf-8")
    assert "name: Build deterministic dry-run verification report" in workflow
    assert "if: env.DRY_RUN == 'true'" in workflow
    assert "name: Build backfill verification report" in workflow
    assert "if: env.DRY_RUN != 'true'" in workflow
    assert '"remote_reads": False' in workflow


def test_scheduled_publication_consolidates_instead_of_publishing_a_sample() -> None:
    workflow = Path(".github/workflows/publish_archives.yml").read_text(encoding="utf-8")

    assert "SEED_BEFORE_PUBLISH: ${{ inputs.seed_before_publish || false }}" in workflow
    assert (
        "CONSOLIDATE_BACKFILL_ARTIFACTS: "
        "${{ inputs.consolidate_backfill_artifacts || github.event_name == 'schedule' }}"
        in workflow
    )


def test_huggingface_publish_rejects_unreviewed_record_decrease() -> None:
    workflow = Path(".github/workflows/publish_archives.yml").read_text(encoding="utf-8")

    assert "allow_hf_record_decrease:" in workflow
    assert "local_record_count < remote_record_count" in workflow
    assert "refusing to replace a larger Hugging Face corpus" in workflow


def test_merge_workflow_rejects_empty_process_event_merge() -> None:
    workflow = Path(".github/workflows/merge_backfill_artifacts.yml").read_text(encoding="utf-8")
    assert "refusing to create a verified projection" in workflow
    assert (
        "No process event rows were found; materializing an empty verified projection"
        not in workflow
    )


def test_merge_workflow_carries_attachment_rows_into_projection() -> None:
    workflow = Path(".github/workflows/merge_backfill_artifacts.yml").read_text(encoding="utf-8")
    assert "-name attachments.jsonl" in workflow
    assert "--attachments dist/process-events/attachments.jsonl" in workflow


def test_merge_workflow_requires_explicit_dispatch_and_side_effect_opt_ins() -> None:
    workflow = Path(".github/workflows/merge_backfill_artifacts.yml").read_text(encoding="utf-8")

    assert "workflow_run:" not in workflow
    assert "default: true\n        type: boolean\n      update_controller_state:" in workflow
    assert "PUBLISH_TO_HUGGING_FACE: ${{ inputs.publish_to_hugging_face }}" in workflow
    assert "if: env.PUBLISH_TO_HUGGING_FACE == 'true'" in workflow
    assert "if: env.UPDATE_CONTROLLER_STATE == 'true'" in workflow
    assert "dry_run cannot publish to Hugging Face" in workflow


def test_merge_workflow_accepts_live_nz_artifacts_without_legacy_state_mutation() -> None:
    workflow = Path(".github/workflows/merge_backfill_artifacts.yml").read_text(encoding="utf-8")

    assert 'artifact_label.startswith("historical-backfill-")' in workflow
    assert 'artifact_label.startswith("nz-real-backfill-")' in workflow
    assert "NZ real backfill artifacts cannot update the legacy controller state" in workflow


def test_nz_real_backfill_uses_global_durable_range_lease() -> None:
    workflow = Path(".github/workflows/nz_real_backfill_batch.yml").read_text(encoding="utf-8")

    assert "group: nz-real-backfill-global-range-lease" in workflow
    assert "name: Reserve non-overlapping NZ range" in workflow
    assert "scripts/nz_backfill_controller.py reserve" in workflow
    assert "name: Complete durable NZ range receipt" in workflow
    assert "scripts/nz_backfill_controller.py complete" in workflow
    assert "auto_batches_remaining" in workflow
    assert "max_auto_batches" not in workflow


def test_monthly_publication_preserves_independent_hub_packages() -> None:
    workflow = Path(".github/workflows/publish_archives.yml").read_text(encoding="utf-8")
    start = workflow.index("commit_info = publish_folder_to_hf(")
    end = workflow.index("print(\"hf manifest sha256\"", start)
    assert "clean_stale=False" in workflow[start:end]


def test_expired_backfill_artifacts_remain_a_blocking_failure() -> None:
    workflow = Path(".github/workflows/publish_archives.yml").read_text(encoding="utf-8")
    start = workflow.index('if [ "${#manifests[@]}" -lt 1 ]; then')
    end = workflow.index("\n          fi", start)
    assert "Backfill evidence unavailable" in workflow[start:end]
    assert "exit 1" in workflow[start:end]
