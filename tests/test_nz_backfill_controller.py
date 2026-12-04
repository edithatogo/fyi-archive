"""CLI contracts for NZ real-backfill controller state."""

import hashlib
import json
import subprocess
import sys
from zipfile import ZipFile

from fyi_archive.backfill_state_codec import decode_state, state_body_from_state
from fyi_archive.nz_backfill_state import new_state, reserve_range


def test_controller_cli_reserves_completes_and_reports_next(tmp_path) -> None:
    body = tmp_path / "body.json"
    reserved = tmp_path / "reserved.json"
    receipt = tmp_path / "receipt.json"
    completed = tmp_path / "completed.json"
    body.write_text(state_body_from_state(new_state(queue_count=1000)), encoding="utf-8")

    subprocess.run(
        [
            sys.executable,
            "scripts/nz_backfill_controller.py",
            "reserve",
            "--body",
            str(body),
            "--output",
            str(reserved),
            "--start-offset",
            "0",
            "--batch-size",
            "100",
            "--run-id",
            "42",
        ],
        check=True,
    )
    receipt.write_text(json.dumps({"start_offset": 0, "batch_size": 100}), encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            "scripts/nz_backfill_controller.py",
            "complete",
            "--body",
            str(reserved),
            "--output",
            str(completed),
            "--receipt",
            str(receipt),
            "--run-id",
            "42",
        ],
        check=True,
    )
    state = decode_state(completed.read_text(encoding="utf-8"))
    assert state["completed"][0]["end_offset"] == 100

    result = subprocess.run(
        [sys.executable, "scripts/nz_backfill_controller.py", "next", "--body", str(completed)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "100"


def test_controller_next_refuses_to_redispatch_an_active_lease(tmp_path) -> None:
    body = tmp_path / "leased.json"
    state = reserve_range(new_state(queue_count=100), start_offset=0, batch_size=25, run_id=9)
    body.write_text(state_body_from_state(state), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "scripts/nz_backfill_controller.py", "next", "--body", str(body)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert "lease" in result.stderr


def test_bound_controller_cli_requires_actual_verified_queue_package(tmp_path) -> None:
    rows = b'{"request_id":1,"url_title":"example","source_url":"https://fyi.org.nz/request/example"}\n'
    queue_digest = hashlib.sha256(rows).hexdigest()
    package = tmp_path / "queue.zip"
    receipt = {
        "schema": "fyi-archive.nz-backfill-queue-receipt.v1",
        "source_run_id": "123",
        "manifest_revision": "a" * 40,
        "manifest_sha256": "b" * 64,
        "raw_cdx_sha256": "c" * 64,
        "retrieval_evidence_sha256": "d" * 64,
        "source_index_sha256": "e" * 64,
        "queue_sha256": queue_digest,
        "queue_count": 1,
        "manifest_count": 1,
        "manifest_excluded_count": 0,
        "archive_only_slug_count": 0,
        "production_lease_authorized": False,
        "archive_completeness_claimed": False,
    }
    with ZipFile(package, "w") as archive:
        archive.writestr("queue.jsonl", rows)
        archive.writestr("receipt.json", json.dumps(receipt))
    body = tmp_path / "body.json"
    output = tmp_path / "reserved.json"
    body.write_text(
        state_body_from_state(new_state(queue_count=1, queue_sha256=queue_digest)),
        encoding="utf-8",
    )
    command = [
        sys.executable,
        "scripts/nz_backfill_controller.py",
        "reserve",
        "--body",
        str(body),
        "--output",
        str(output),
        "--start-offset",
        "0",
        "--batch-size",
        "1",
        "--run-id",
        "42",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "pinned queue package" in result.stderr
    assert not output.exists()
    selected = tmp_path / "selected.jsonl"
    result = subprocess.run(
        [
            *command,
            "--queue-package",
            str(package),
            "--queue-package-sha256",
            hashlib.sha256(package.read_bytes()).hexdigest(),
            "--manifest-revision",
            "a" * 40,
            "--source-run-id",
            "123",
            "--selected-output",
            str(selected),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert decode_state(output.read_text(encoding="utf-8"))["leases"][0]["run_id"] == 42
    assert json.loads(selected.read_text(encoding="utf-8"))["request_id"] == 1
