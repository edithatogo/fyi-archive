"""Check direct owner events and named CI against the source-only observer contract."""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
REVISION = "f94e23c96bc1a5804a15a0c13d718cc304c72c40"


def test_merge_conflict_observer() -> None:
    observer = yaml.safe_load(
        (WORKFLOWS / "merge-conflict-reconcile.yml").read_text(encoding="utf-8")
    )
    quality = yaml.safe_load((WORKFLOWS / "code_quality.yml").read_text(encoding="utf-8"))
    # PyYAML parses the unquoted event key as True under YAML 1.1.
    for workflow in (observer, quality):
        if True in workflow:
            assert "on" not in workflow
            workflow["on"] = workflow.pop(True)
    assert quality["name"] == "Code quality and security tooling"
    assert "pull_request" in quality["on"]
    assert set(observer) == {"name", "on", "permissions", "jobs", "concurrency"}
    assert observer["name"] == "Merge conflict reconciliation"
    assert observer["on"] == {
        "pull_request_target": {"types": ["opened", "reopened", "synchronize"]},
        "push": {"branches": ["main"]},
        "workflow_run": {"workflows": [quality["name"]], "types": ["completed"]},
        "workflow_dispatch": None,
        "schedule": [{"cron": "23 3 * * *"}],
    }
    assert observer["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert observer["concurrency"] == {
        "group": "merge-conflict-reconciliation",
        "cancel-in-progress": False,
    }
    assert set(observer["jobs"]) == {"reconcile"}
    job = observer["jobs"]["reconcile"]
    assert set(job) == {"if", "cache-mode", "uses", "with"}
    assert job["cache-mode"] == "none"
    assert job["uses"] == (
        "edithatogo/repository-standards/.github/workflows/"
        "reusable-merge-conflict-reconcile.yml@" + REVISION
    )
    assert job["with"] == {"standards_revision": REVISION}
    assert " ".join(job["if"].split()) == (
        "(github.event_name != 'pull_request_target' || "
        "(github.actor == github.repository_owner && "
        "github.triggering_actor == github.repository_owner && "
        "github.event.pull_request.user.login == github.repository_owner && "
        "github.event.pull_request.head.repo.id == github.event.repository.id)) && "
        "(github.event_name != 'workflow_run' || "
        "(github.event.workflow_run.name != 'Merge conflict reconciliation' && "
        "github.event.workflow_run.name != 'Estate merge conflict reconciliation' && "
        "github.event.workflow_run.name != 'Reusable merge conflict reconciliation'))"
    )
