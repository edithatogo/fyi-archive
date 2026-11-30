"""Exercise the archive handoff with the actual Rust verifier and event exporter."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import zipfile
from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import polars as pl
import pytest
from fyi_system.archive_capture import capture_request
from fyi_system.process_events import export_process_events
from typer.testing import CliRunner
from warcio.archiveiterator import ArchiveIterator

from fyi_archive import offline_seed
from fyi_archive.archive_package import (
    EvidenceFile,
    PackageInputs,
    build_archive_package,
    verify_package_store,
)
from fyi_archive.cli import app
from fyi_archive.manifest import load_request_directory_record
from fyi_archive.offline_seed import SourceEvidence, capture_offline_evidence, request_attachments
from fyi_archive.process_projection import build_process_projection, verify_process_projection
from fyi_archive.raw_batch_retention import (
    build_raw_inventory,
    verify_raw_inventory,
    verify_raw_source_parity,
)
from fyi_archive.rust_seed import capture_rust_request
from fyi_archive.seed import CaptureError, SeedCaps, SeedRequest, load_ledger, run_seed

FIXTURE = Path(__file__).parent / "fixtures" / "offline-seed-v1"
REQUEST = SeedRequest(701, "fictional_seed_case", "Fictional records request", "fictional-office")
CAPTURED_AT = "2026-01-04T00:00:00Z"
MEDIA_TYPES = {
    ".raw": "application/octet-stream",
    ".json": "application/json",
    ".wacz": "application/wacz",
}


@pytest.fixture
def rust_cli() -> Path:
    path = os.environ.get("FYI_OFFLINE_SEED_CLI")
    if not path:
        pytest.skip("requires the Rust fyi-cli built by the dedicated offline seed workflow")
    binary = Path(path)
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        pytest.fail("FYI_OFFLINE_SEED_CLI must name an absolute path to an executable")
    return binary


@pytest.fixture
def source_evidence() -> tuple[SourceEvidence, ...]:
    return tuple(
        SourceEvidence(
            kind,
            FIXTURE / directory / "raw",
            FIXTURE / directory / "result.json",
            FIXTURE / directory / "receipt.json",
            FIXTURE / directory / "capture.wacz",
            FIXTURE / directory / "link.json",
        )
        for directory, kind in (
            ("json", "request-json"),
            ("page", "request-page"),
            ("attachment", "attachment"),
        )
    )


def _read_rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def _write_rows(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


@pytest.mark.parametrize("budget", ["response", "artifacts", "next_resource", "whole_case"])
def test_seed_cli_passes_remaining_bounds_to_rust(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_evidence: tuple[SourceEvidence, ...],
    budget: str,
) -> None:
    first = source_evidence[0]
    first_bytes = sum(
        path.stat().st_size
        for path in (first.raw, first.result, first.receipt, first.wacz, first.link)
    )
    max_bytes = {
        "response": 4,
        "artifacts": first_bytes - 1,
        "next_resource": first_bytes,
        "whole_case": 100_000,
    }[budget]
    executable = tmp_path / "selected-cli"
    executable.touch(mode=0o700)
    recorded: list[tuple[str, int, str]] = []
    verification_count = 0

    def run_source_cli(
        argv: list[str], *, timeout: float, **_options: object
    ) -> subprocess.CompletedProcess[bytes]:
        nonlocal verification_count
        assert argv[0] == str(executable)
        assert 0 < timeout < 30
        if argv[1] == "verify-acquisition-receipt":
            verification_count += 1
            return subprocess.CompletedProcess(argv, 0)

        assert argv[1] == "fetch-source-resource"
        item = source_evidence[len(recorded)]
        limit = int(argv[argv.index("--max-response-bytes") + 1])
        database = argv[argv.index("--shared-rate-limit-db") + 1]
        assert argv[argv.index("--kind") + 1] == item.kind
        recorded.append((item.kind, limit, database))
        if item.raw.stat().st_size > limit:
            raise subprocess.CalledProcessError(1, argv)
        for option, file in (
            ("--raw-file", item.raw),
            ("--result-file", item.result),
            ("--receipt", item.receipt),
            ("--wacz", item.wacz),
            ("--archive-link", item.link),
        ):
            shutil.copyfile(file, argv[argv.index(option) + 1])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run_source_cli)
    queue = _write_rows(
        tmp_path / "queue.jsonl",
        [{"request_id": REQUEST.request_id, "url_title": REQUEST.url_title}],
    )
    ledger = tmp_path / "ledger.jsonl"
    derived = tmp_path / "derived"
    result = CliRunner().invoke(
        app,
        [
            "seed",
            "run",
            "--requests-file",
            str(queue),
            "--ledger-path",
            str(ledger),
            "--data-dir",
            str(tmp_path / "data"),
            "--derived-dir",
            str(derived),
            "--rust-cli",
            str(executable),
            "--base-url",
            "https://source.invalid",
            "--max-bytes",
            str(max_bytes),
            "--max-runtime-minutes",
            "0.5",
            "--continue-on-error",
        ],
    )
    assert result.exit_code == 0, result.output
    limits = [limit for _, limit, _ in recorded]
    assert limits[0] == max_bytes
    if budget != "whole_case":
        assert limits == [max_bytes]
        assert verification_count == 0
        assert not derived.exists()
        assert _read_rows(ledger)[0]["status"] == "failed"
    else:
        assert verification_count == 3
        assert max_bytes > limits[1] > limits[2] > 0
        assert {db for _, _, db in recorded} == {str(tmp_path / "data/_state/fyi-cli.db")}
        assert load_ledger(ledger) == {REQUEST.request_id}


@pytest.mark.parametrize(
    ("payload", "page"),
    [
        ({"attachments": {}}, b""),
        ({"documents": [{}]}, b""),
        ({"attachments": [{}]}, b""),
        ({"attachments": ["/attachments/document.txt"]}, b""),
        ({"attachments": [{"url": "/attachments/document.txt", "content_type": 1}]}, b""),
        ({"attachments": [{"url": "https://other.invalid/attachments/document.txt"}]}, b""),
        ({"incoming_messages": [{"attachments": [{"url": "/attachments/document.txt"}]}]}, b""),
        ({}, b'<a href="/request/different/response/1/attach/1/document.txt">File</a>'),
    ],
)
def test_rust_seed_rejects_unaccounted_attachment_inventory(
    payload: dict[str, Any], page: bytes
) -> None:
    with pytest.raises(ValueError, match="attachment"):
        request_attachments(payload, page, "https://source.invalid/request/fictional_seed_case")


@pytest.mark.parametrize("has_declared_attachment", [False, True])
def test_rust_seed_rejects_too_many_combined_attachments(
    monkeypatch: pytest.MonkeyPatch, has_declared_attachment: bool
) -> None:
    monkeypatch.setattr(offline_seed, "MAX_ATTACHMENT_COUNT", 1)
    page_url = "https://source.invalid/request/fictional_seed_case"
    path = "/request/fictional_seed_case/response/1/attach/"
    first = f"{path}1/first.txt"
    second = f'<a href="{path}2/second.txt">Second attachment</a>'
    payload = {"attachments": [{"url": first}]} if has_declared_attachment else {}
    page = second if has_declared_attachment else f'<a href="{first}">First attachment</a>{second}'
    with pytest.raises(ValueError, match="attachment inventory exceeds its limit"):
        request_attachments(payload, page.encode(), page_url)


@pytest.mark.parametrize("condition", ["invalid_id", "symlink", "existing_capture"])
def test_rust_seed_checks_destination_before_acquisition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    data = tmp_path / "data"
    derived = tmp_path / "derived"
    existing = derived / str(REQUEST.request_id) / "request.json"
    request = REQUEST
    if condition == "invalid_id":
        request = replace(REQUEST, request_id="non-numeric")
    elif condition == "symlink":
        data.symlink_to(tmp_path)
    else:
        existing.parent.mkdir(parents=True)
        existing.write_text("original evidence", encoding="utf-8")

    def reject_source(*_args: object, **_kwargs: object) -> None:
        pytest.fail("invalid seed destination reached the Rust subprocess")

    monkeypatch.setattr(subprocess, "run", reject_source)
    with pytest.raises(CaptureError):
        capture_rust_request(
            request,
            data,
            tmp_path / "dist",
            SeedCaps(),
            (),
            cli=tmp_path / "selected-cli",
            base_url="https://source.invalid",
            derived_root=derived,
            rate_limit_name="fictional",
            minimum_interval=0,
        )
    assert not (data / "_state").exists()
    if condition == "existing_capture":
        assert existing.read_text(encoding="utf-8") == "original evidence"


def test_seed_refuses_subprocess_after_deadline() -> None:
    with pytest.raises(ValueError, match="seed runtime exhausted"):
        offline_seed.remaining_timeout(deadline=0.0, limit=30)


def test_rust_seed_deduplicates_direct_links_and_ignores_html_conversions() -> None:
    page_url = "https://source.invalid/request/fictional_seed_case"
    file_path = "/request/fictional_seed_case/response/1/attach/1/document.txt"
    page = (
        f'<a href="{file_path}">File</a><a href="{file_path}">Duplicate</a>'
        '<a href="/request/fictional_seed_case/response/1/attach/html/1/document.txt">HTML</a>'
    ).encode()
    payload = {"attachments": [{"url": file_path, "content_type": "text/plain"}]}
    assert request_attachments(payload, page, page_url) == {
        f"https://source.invalid{file_path}": "text/plain"
    }


def test_rust_seed_accepts_numeric_attachment_url_for_the_same_request() -> None:
    origin = "https://source.invalid"
    page_url = f"{origin}/request/123-example-request"
    file_path = "/request/123/response/1/attach/1/document.txt"
    page = f'<a href="{file_path}">File</a>'.encode()
    payload = {"id": 123}

    assert request_attachments(payload, page, page_url) == {f"{origin}{file_path}": None}
    with pytest.raises(ValueError, match="does not belong to the selected source request"):
        request_attachments(payload, page.replace(b"/123/", b"/124/"), page_url)
    with pytest.raises(ValueError, match="does not belong to the selected source request"):
        request_attachments(payload, page, f"{origin}/request/124-another-request")


def test_seed_cli_captures_with_rust_and_resumes_without_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rust_cli: Path
) -> None:
    source = os.environ.get("FYI_OFFLINE_SEED_SOURCE_CLI")
    if not source:
        pytest.skip("requires the Rust source fixture binary from the offline handoff workflow")
    assert Path(source).is_absolute()
    assert os.access(source, os.X_OK)

    def reject_legacy_capture(*_args: object) -> None:
        pytest.fail("Rust seed reached the legacy capture")

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", reject_legacy_capture)
    queue = _write_rows(
        tmp_path / "queue.jsonl", [{"request_id": 123, "url_title": "example_request"}]
    )
    ledger = tmp_path / "ledger.jsonl"
    derived = tmp_path / "data/raw/requests/nz-fyi"
    args = [
        "seed",
        "run",
        "--requests-file",
        str(queue),
        "--ledger-path",
        str(ledger),
        "--data-dir",
        str(tmp_path / "data"),
        "--derived-dir",
        str(derived),
        "--rust-cli",
        source,
        "--base-url",
        "https://source.invalid",
        "--min-interval",
        "0",
    ]
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output

    case = derived / "123"
    manifest_record = load_request_directory_record(case / "request.json")
    assert manifest_record["request_id"] == 123
    assert manifest_record["html_captured"] is True
    assert len(manifest_record["attachments"]) == 1
    assert "source_url" not in manifest_record["attachments"][0]
    assert len(manifest_record["warc_record_ids"]) == 3
    assert (case / "page.html").read_bytes() == (case / "evidence/1-raw.raw").read_bytes()
    assert len(list((case / "evidence").iterdir())) == 15
    for index in range(3):
        evidence = case / "evidence"
        link = json.loads((evidence / f"{index}-link.json").read_bytes())
        receipt = json.loads((evidence / f"{index}-receipt.json").read_bytes())
        with zipfile.ZipFile(evidence / f"{index}-wacz.wacz") as wacz:
            records = ArchiveIterator(io.BytesIO(wacz.read("archive/data.warc.gz")))
            record = next(records)
            assert record.rec_headers.get_header("WARC-Record-ID") == link["record_id"]
            assert (
                record.rec_headers.get_header("WARC-Target-URI") == receipt["responses"][0]["url"]
            )
            assert record.content_stream().read() == (evidence / f"{index}-raw.raw").read_bytes()
            assert next(records, None) is None
    (row,) = _read_rows(ledger)
    assert row["status"] == "completed"
    assert row["source_response_bytes"] == sum(
        path.stat().st_size for path in (case / "evidence").glob("*-raw.raw")
    )
    assert row["bytes_written"] == sum(
        path.stat().st_size for path in case.rglob("*") if path.is_file()
    )
    with pytest.raises(ValueError, match="requires an absolute Rust verifier"):
        build_raw_inventory(tmp_path, expected_requests=1)
    inventory = build_raw_inventory(tmp_path, expected_requests=1, rust_cli=rust_cli)
    assert inventory["warc_resource_count"] == 3
    assert inventory["attachment_census"][0]["missing_count"] == 0
    assert inventory["attachment_census"][0]["retained_count"] == 1
    restored = tmp_path / "restored"
    shutil.copytree(tmp_path / "data", restored / "data")
    verify_raw_inventory(restored, inventory, rust_cli=rust_cli)
    restored_case = restored / case.relative_to(tmp_path)
    unexpected = restored_case / "evidence/unclaimed.json"
    unexpected.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected object in linked source evidence"):
        verify_raw_inventory(restored, inventory, rust_cli=rust_cli)
    unexpected.unlink()
    snapshot = restored_case / "snapshot_meta.json"
    snapshot_bytes = snapshot.read_bytes()
    metadata = json.loads(snapshot_bytes)
    metadata["resources"] = metadata["resources"][:1]
    snapshot.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid linked source resource count"):
        verify_raw_inventory(restored, inventory, rust_cli=rust_cli)
    snapshot.write_bytes(snapshot_bytes)
    with monkeypatch.context() as limited:
        limited.setattr("fyi_archive.raw_batch_retention.MAX_EVIDENCE_FILE_BYTES", 1)
        with pytest.raises(ValueError, match="linked page receipt exceeds its verification budget"):
            verify_raw_inventory(restored, inventory, rust_cli=rust_cli)
    (restored_case / "page.html").write_bytes(b"invalid projection")
    with pytest.raises(ValueError, match="differs from verified source evidence"):
        verify_raw_inventory(restored, inventory, rust_cli=rust_cli)
    shutil.copyfile(case / "page.html", restored_case / "page.html")
    (restored_case / "evidence/2-wacz.wacz").write_bytes(b"invalid WACZ")
    with pytest.raises(ValueError, match="retained linked source verification failed"):
        verify_raw_inventory(restored, inventory, rust_cli=rust_cli)
    before = ledger.read_bytes()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["skipped"] == 1
    assert ledger.read_bytes() == before

    _write_rows(queue, [{"request_id": 124, "url_title": "unknown_fictional_request"}])
    result = runner.invoke(app, [*args, "--continue-on-error"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["failed"] == 1
    assert load_ledger(ledger) == {123}
    assert not (derived / "124").exists()


def _export(
    cli: Path, derived: Path, output: Path, attachments: Path, checkpoint: Path, *options: str
) -> None:
    subprocess.run(  # noqa: S603 - explicitly selected Rust CLI and fixed offline arguments
        [
            str(cli),
            "export-process-events",
            "--derived-dir",
            str(derived),
            "--output",
            str(output),
            "--attachments-output",
            str(attachments),
            "--checkpoint",
            str(checkpoint),
            "--captured-at",
            CAPTURED_AT,
            *options,
        ],
        check=True,
        timeout=30,
    )


def _assert_packaged_evidence(package: Path, captures: tuple[SourceEvidence, ...]) -> None:
    evidence = package / "evidence"
    assert len(list(evidence.iterdir())) == 15
    for index, capture in enumerate(captures):
        for label, path, extension in (
            ("raw", capture.raw, "raw"),
            ("result", capture.result, "json"),
            ("receipt", capture.receipt, "json"),
            ("wacz", capture.wacz, "wacz"),
            ("link", capture.link, "json"),
        ):
            assert (evidence / f"{index}-{label}.{extension}").read_bytes() == path.read_bytes()
        receipt = json.loads(capture.receipt.read_bytes())
        link = json.loads(capture.link.read_bytes())
        with zipfile.ZipFile(evidence / f"{index}-wacz.wacz") as wacz:
            records = ArchiveIterator(io.BytesIO(wacz.read("archive/data.warc.gz")))
            record = next(records)
            assert record.rec_type == "response"
            assert record.rec_headers.get_header("WARC-Record-ID") == link["record_id"]
            assert (
                record.rec_headers.get_header("WARC-Target-URI") == receipt["responses"][0]["url"]
            )
            assert record.http_headers.get_statuscode() == "200"
            assert record.content_stream().read() == capture.raw.read_bytes()
            assert next(records, None) is None


def test_seed_package_and_checkpoint_rollback(
    tmp_path: Path, rust_cli: Path, source_evidence: tuple[SourceEvidence, ...]
) -> None:
    data = tmp_path / "data"
    ledger = data / "ledger.jsonl"
    offline = data / "offline-seed"
    capture = partial(capture_offline_evidence, evidence=source_evidence, verifier=rust_cli)
    seed = partial(
        run_seed,
        requests=[REQUEST],
        ledger_path=ledger,
        data_dir=data,
        derived_dir=data / "derived",
        caps=SeedCaps(max_bytes=100_000),
        dry_run=False,
        capture=capture,
    )
    summary = seed()
    assert (summary["processed"], summary["failed"]) == (1, 0)
    assert load_ledger(ledger) == {701}
    ledger_before = ledger.read_bytes()

    case = offline / "701" / "request.json"
    assert summary["bytes_written"] == sum(
        path.stat().st_size for path in case.parent.rglob("*") if path.is_file()
    )
    assert summary["source_response_bytes"] == sum(
        item.raw.stat().st_size for item in source_evidence
    )
    original_case = case.read_bytes()
    with pytest.raises(FileExistsError):
        capture(REQUEST, data, tmp_path / "dist", SeedCaps(), ())

    events = tmp_path / "events.jsonl"
    attachments = tmp_path / "attachments.jsonl"
    checkpoint = tmp_path / "checkpoint.json"
    _export(rust_cli, offline, events, attachments, checkpoint)
    checkpoint_before = checkpoint.read_bytes()
    event_rows = _read_rows(events)
    attachment_rows = _read_rows(attachments)
    assert [row["activity"] for row in event_rows] == ["sent", "response", "follow_up"]
    assert len(attachment_rows) == 1
    case_id = event_rows[0]["logical_request_id"]
    assert all(row["logical_request_id"] == case_id for row in event_rows + attachment_rows)
    link = json.loads(source_evidence[2].link.read_bytes())
    attachment = attachment_rows[0]
    assert attachment["warc_record_id"] == link["record_id"]
    assert attachment["locator"] is None
    assert attachment["byte_size"] == source_evidence[2].raw.stat().st_size

    projection = tmp_path / "projection"
    coverage = build_process_projection(
        events_path=events,
        attachments_path=attachments,
        output_dir=projection,
    )
    verify_process_projection(projection)
    assert (coverage["case_count"], coverage["event_count"], coverage["attachment_count"]) == (
        1,
        3,
        1,
    )
    assert pl.read_parquet(projection / "attachments.parquet")["warc_record_id"].to_list() == [
        link["record_id"]
    ]

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    provenance = inputs / "provenance.json"
    provenance.write_text('{"source":"fictional-offline-seed"}\n', encoding="utf-8")
    retention = inputs / "retention.json"
    retention.write_text('{"status":"fictional-fixture"}\n', encoding="utf-8")
    package_inputs = PackageInputs(
        instance_id="se-handlingar",
        archive_revision=1,
        repository="https://huggingface.co/datasets/example/fictional",
        repository_revision="0123456789abcdef0123456789abcdef01234567",
        cases_path=_write_rows(
            inputs / "cases.ndjson",
            pl.read_parquet(projection / "cases.parquet").to_dicts(),
        ),
        events_path=_write_rows(
            inputs / "events.ndjson",
            [
                {
                    **row,
                    "source_sequence": row["source_order"]["event_sequence"],
                    "case_id": case_id,
                }
                for row in event_rows
            ],
        ),
        attachments_path=_write_rows(
            inputs / "attachments.ndjson",
            [{**attachment, "case_id": case_id}],
        ),
        takedown_inventory_path=_write_rows(inputs / "takedown.ndjson", []),
        provenance_path=provenance,
        retention_path=retention,
        evidence_files=tuple(
            EvidenceFile(path.name, path, MEDIA_TYPES[path.suffix])
            for path in sorted((case.parent / "evidence").iterdir())
        ),
    )
    store = tmp_path / "store"
    package = store / build_archive_package(package_inputs, store)["package_path"]
    assert verify_package_store(store)["verified"]
    assert _read_rows(package / "events.ndjson") == _read_rows(package_inputs.events_path)
    assert _read_rows(package / "attachments.ndjson")[0]["warc_record_id"] == link["record_id"]
    _assert_packaged_evidence(package, source_evidence)
    manifest_before = (package / "archive-package.json").read_bytes()

    corrupt_store = tmp_path / "corrupt-store"
    shutil.copytree(store, corrupt_store)
    corrupt = corrupt_store / package.relative_to(store) / "evidence" / "2-wacz.wacz"
    _corrupt(corrupt)
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_package_store(corrupt_store)

    # Advance the exporter checkpoint by removing a follow-up in the derived work copy.
    changed = json.loads(original_case)
    changed["info_request_events"].pop()
    case.write_text(json.dumps(changed), encoding="utf-8")
    ledger.unlink()
    deletion = tmp_path / "deletion.jsonl"
    _export(rust_cli, offline, deletion, attachments, checkpoint)
    deleted = _read_rows(deletion)
    assert [(row["event_id"], row["operation"], row["revision"]) for row in deleted] == [
        (event_rows[-1]["event_id"], "delete", 2),
    ]
    assert checkpoint.read_bytes() != checkpoint_before
    combined = _write_rows(tmp_path / "combined.jsonl", event_rows + deleted)
    changed_coverage = build_process_projection(
        events_path=combined,
        attachments_path=attachments,
        output_dir=tmp_path / "changed",
    )
    assert (changed_coverage["event_count"], changed_coverage["retracted_event_count"]) == (2, 1)

    case.write_bytes(original_case)
    checkpoint.write_bytes(checkpoint_before)
    ledger.write_bytes(ledger_before)
    resumed = seed()
    assert (resumed["processed"], resumed["skipped"]) == (0, 1)
    replay = tmp_path / "replay.jsonl"
    _export(rust_cli, offline, replay, attachments, checkpoint)
    assert _read_rows(replay) == []
    assert _read_rows(attachments) == attachment_rows
    assert ledger.read_bytes() == ledger_before
    assert checkpoint.read_bytes() == checkpoint_before
    assert (package / "archive-package.json").read_bytes() == manifest_before
    assert verify_package_store(store)["verified"]


def test_seed_migrates_case_701_without_editing_verified_sidecar(
    tmp_path: Path, rust_cli: Path, source_evidence: tuple[SourceEvidence, ...]
) -> None:
    fixture_path = os.environ.get("FYI_OFFLINE_SEED_LEGACY_FIXTURE")
    if fixture_path is None:
        pytest.skip("requires the case 701 legacy fixture from the pinned Rust source")
    fixture = json.loads(Path(fixture_path).read_bytes())
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(fixture["checkpoint"]), encoding="utf-8")
    history = _write_rows(tmp_path / "legacy.ndjson", fixture["events"])
    originals = legacy.read_bytes(), history.read_bytes()

    data = tmp_path / "data"
    capture_offline_evidence(
        REQUEST,
        data,
        tmp_path / "dist",
        SeedCaps(),
        (),
        evidence=source_evidence,
        verifier=rust_cli,
    )
    derived = data / "offline-seed"
    events = tmp_path / "migration.ndjson"
    attachments = tmp_path / "attachments.ndjson"
    checkpoint = tmp_path / "rust.json"
    _export(
        rust_cli,
        derived,
        events,
        attachments,
        checkpoint,
        "--legacy-checkpoint",
        str(legacy),
        "--legacy-events",
        str(history),
    )
    assert events.read_bytes() == b""
    assert (legacy.read_bytes(), history.read_bytes()) == originals
    (attachment,) = _read_rows(attachments)
    assert attachment["attachment_id"] == fixture["attachment"]["attachment_id"]
    assert attachment["locator"] is None
    assert (
        attachment["warc_record_id"]
        == json.loads(source_evidence[2].link.read_bytes())["record_id"]
    )
    rows = json.loads(checkpoint.read_bytes())["event_digests"]
    assert {event_id: row["revision"] for event_id, row in rows.items()} == {
        event["event_id"]: event["revision"] for event in fixture["events"]
    }
    _export(rust_cli, derived, events, attachments, checkpoint)
    assert events.read_bytes() == b""
    assert _read_rows(attachments) == [attachment]


@pytest.mark.parametrize("legacy_gap", [False, True], ids=["equal-capture", "attachment-gap"])
def test_nz_shadow_checks_source_parity_and_restores_the_legacy_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rust_cli: Path,
    source_evidence: tuple[SourceEvidence, ...],
    legacy_gap: bool,
) -> None:
    source = os.environ.get("FYI_OFFLINE_SEED_SOURCE_CLI")
    if not source:
        pytest.skip("requires the pinned Rust source fixture")
    origin = "https://source.invalid"
    queue = (SeedRequest(123, "example_request"),)
    if legacy_gap:
        queue += (REQUEST,)
    case_count = len(queue)
    new_root = tmp_path / "rust"
    new_data = new_root / "data"
    new_derived = new_data / "raw/requests/nz-fyi"
    new_ledger = new_data / "_state/ledger.jsonl"

    def rust_capture(
        request: SeedRequest, data: Path, dist: Path, caps: SeedCaps, args: Sequence[str]
    ) -> dict[str, Any]:
        if request == REQUEST:
            return capture_offline_evidence(
                request,
                data,
                dist,
                caps,
                args,
                evidence=source_evidence,
                verifier=rust_cli,
                derived_root=new_derived,
            )
        return capture_rust_request(
            request,
            data,
            dist,
            caps,
            args,
            cli=Path(source),
            base_url=origin,
            derived_root=new_derived,
            rate_limit_name="nz-fyi",
            minimum_interval=0,
        )

    newer = run_seed(
        requests=queue,
        ledger_path=new_ledger,
        data_dir=new_data,
        derived_dir=new_derived,
        dist_dir=new_root / "dist",
        caps=SeedCaps(),
        dry_run=False,
        capture=rust_capture,
    )
    new_inventory = build_raw_inventory(new_root, expected_requests=case_count, rust_cli=rust_cli)
    verify_raw_inventory(new_root, new_inventory, rust_cli=rust_cli)

    frozen: dict[str, tuple[str, bytes]] = {}
    for request in queue:
        case = new_derived / str(request.request_id)
        evidence = case / "evidence"
        resources = json.loads((case / "snapshot_meta.json").read_bytes())["resources"]
        for index, resource in enumerate(resources):
            receipt = json.loads((evidence / f"{index}-receipt.json").read_bytes())
            url = receipt["responses"][0]["url"]
            body = (evidence / f"{index}-raw.raw").read_bytes()
            with zipfile.ZipFile(evidence / f"{index}-wacz.wacz") as wacz:
                records = ArchiveIterator(io.BytesIO(wacz.read("archive/data.warc.gz")))
                content_type = next(records).http_headers.get_header("Content-Type")
            frozen[url] = (content_type, body)
            if resource["kind"] == "request-json":
                frozen[f"{origin}/request/{request.request_id}.json"] = frozen[url]

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        content_type, body = frozen[str(request.url)]
        return httpx.Response(200, headers={"Content-Type": content_type}, content=body)

    def legacy_capture(
        request: SeedRequest, data: Path, dist: Path, _caps: SeedCaps, _args: Sequence[str]
    ) -> dict[str, Any]:
        return capture_request(
            request_ref=str(request.request_id),
            base_url=origin,
            data_dir=data,
            dist_dir=dist,
            transport=httpx.MockTransport(respond),
        )

    old_root = tmp_path / "legacy"
    old_root.mkdir()
    old_ledger = old_root / "data/_state/ledger.jsonl"
    old_derived = old_root / "data/raw/requests"

    def run_legacy() -> dict[str, int | str | None]:
        with monkeypatch.context() as current:
            current.chdir(old_root)
            return run_seed(
                requests=queue,
                ledger_path=old_ledger,
                data_dir=Path("data"),
                derived_dir=old_derived,
                dist_dir=Path("dist"),
                caps=SeedCaps(),
                dry_run=False,
            )

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", legacy_capture)
    legacy = run_legacy()
    old_inventory = build_raw_inventory(old_root, expected_requests=case_count)
    verify_raw_inventory(old_root, old_inventory)
    assert legacy["processed"] == newer["processed"] == case_count
    assert (
        load_ledger(old_ledger)
        == load_ledger(new_ledger)
        == {request.request_id for request in queue}
    )
    if legacy_gap:
        assert (old_inventory["warc_resource_count"], new_inventory["warc_resource_count"]) == (
            5,
            6,
        )
        assert newer["source_response_bytes"] == 928
        assert legacy["source_response_bytes"] == 896
        with pytest.raises(ValueError, match=r"raw source parity differs for 1 request"):
            verify_raw_source_parity(
                old_root, new_root, expected_requests=case_count, rust_cli=rust_cli
            )
    else:
        assert old_inventory["warc_resource_count"] == new_inventory["warc_resource_count"] == 3
        assert legacy["source_response_bytes"] == newer["source_response_bytes"]
        verify_raw_source_parity(
            old_root, new_root, expected_requests=case_count, rust_cli=rust_cli
        )
        with pytest.raises(ValueError, match="separate legacy and Rust batch roots"):
            verify_raw_source_parity(
                old_root, old_root, expected_requests=case_count, rust_cli=rust_cli
            )

    legacy_checkpoint = tmp_path / "legacy.json"
    legacy_events = tmp_path / "legacy-events.jsonl"
    legacy_attachments = tmp_path / "legacy-attachments.jsonl"
    export_process_events(
        derived_dir=old_derived,
        output=legacy_events,
        captured_at=CAPTURED_AT,
        checkpoint=legacy_checkpoint,
        base_url=origin,
        attachments_output=legacy_attachments,
    )
    legacy_bytes = legacy_checkpoint.read_bytes(), old_ledger.read_bytes()
    migrated = tmp_path / "migrated.json"
    events = tmp_path / "rust-events.jsonl"
    attachments = tmp_path / "rust-attachments.jsonl"
    _export(
        rust_cli,
        new_derived,
        events,
        attachments,
        migrated,
        "--legacy-checkpoint",
        str(legacy_checkpoint),
        "--legacy-events",
        str(legacy_events),
    )
    assert events.read_bytes() == b""
    old_attachments = {row["attachment_id"]: row for row in _read_rows(legacy_attachments)}
    new_attachments = {row["attachment_id"]: row for row in _read_rows(attachments)}
    assert old_attachments.keys() == new_attachments.keys()
    assert all(row["locator"] is None for row in new_attachments.values())
    if legacy_gap:
        (gap,) = (
            identity
            for identity, row in old_attachments.items()
            if row["logical_request_id"] == "urn:fyi:nz-fyi:request:701"
        )
        assert old_attachments[gap]["warc_record_id"] is None
        assert new_attachments[gap]["warc_record_id"]
    checkpoint_rows = json.loads(migrated.read_bytes())["event_digests"]
    assert {key: row["revision"] for key, row in checkpoint_rows.items()} == {
        row["event_id"]: row["revision"] for row in _read_rows(legacy_events)
    }

    def unexpected_capture(*_args: object) -> None:
        pytest.fail("rollback attempted to recapture a completed case")

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", unexpected_capture)
    rollback = tmp_path / "rollback.json"
    rollback.write_bytes(legacy_bytes[0])
    resumed_events = tmp_path / "rollback-events.jsonl"
    assert run_legacy()["skipped"] == case_count
    export_process_events(
        derived_dir=old_derived,
        output=resumed_events,
        captured_at=CAPTURED_AT,
        checkpoint=rollback,
        base_url=origin,
    )
    assert resumed_events.read_bytes() == b""
    assert (legacy_checkpoint.read_bytes(), old_ledger.read_bytes()) == legacy_bytes
    verify_raw_inventory(old_root, old_inventory)


def _corrupt(path: Path) -> None:
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))


@pytest.mark.parametrize(
    "failure",
    [
        "tampered-wacz",
        "missing-response",
        "wrong-resource",
        "wrong-case",
        "missing-attachment",
        "transfer-byte-cap",
        "derived-byte-cap",
    ],
)
def test_seed_rejects_incomplete_evidence(
    tmp_path: Path, rust_cli: Path, source_evidence: tuple[SourceEvidence, ...], failure: str
) -> None:
    request = REQUEST
    caps = SeedCaps()
    if failure == "tampered-wacz":
        damaged = tmp_path / "damaged.wacz"
        shutil.copyfile(source_evidence[2].wacz, damaged)
        _corrupt(damaged)
        source_evidence = (*source_evidence[:2], replace(source_evidence[2], wacz=damaged))
    elif failure == "missing-response":
        source_evidence = (
            replace(source_evidence[0], raw=tmp_path / "missing.raw"),
            *source_evidence[1:],
        )
    elif failure == "wrong-resource":
        source_evidence = (replace(source_evidence[1], kind="request-json"), *source_evidence[1:])
    elif failure == "wrong-case":
        request = replace(REQUEST, request_id=702)
    elif failure == "missing-attachment":
        source_evidence = source_evidence[:2]
    elif failure == "transfer-byte-cap":
        caps = SeedCaps(max_bytes=100)
    elif failure == "derived-byte-cap":
        # The transferred files fit, but the derived request and attachment sidecar do not.
        caps = SeedCaps(
            max_bytes=sum(
                path.stat().st_size
                for entry in source_evidence
                for path in (entry.raw, entry.result, entry.receipt, entry.wacz, entry.link)
            ),
        )
    data = tmp_path / "data"
    ledger = data / "ledger.jsonl"
    with pytest.raises(CaptureError):
        run_seed(
            requests=[request],
            ledger_path=ledger,
            data_dir=data,
            derived_dir=data / "derived",
            caps=caps,
            dry_run=False,
            capture=partial(capture_offline_evidence, evidence=source_evidence, verifier=rust_cli),
        )
    assert load_ledger(ledger) == set()
    assert _read_rows(ledger)[0]["status"] == "failed"
    assert not (data / "offline-seed" / str(request.request_id)).exists()


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("request-id", "filename-safe"),
        ("source-arguments", "does not accept source CLI arguments"),
        ("no-page", "requires request JSON and page evidence"),
        ("unexpected-kind", "unexpected source kind"),
        ("aliased-output", "must not contain symlinks"),
    ],
)
def test_offline_capture_rejects_invalid_setup(
    tmp_path: Path,
    rust_cli: Path,
    source_evidence: tuple[SourceEvidence, ...],
    failure: str,
    message: str,
) -> None:
    request = REQUEST
    extra_args = ()
    data = tmp_path / "data"
    if failure == "request-id":
        request = replace(REQUEST, request_id="../outside")
    elif failure == "source-arguments":
        extra_args = ("--base-url", "https://source.invalid")
    elif failure == "no-page":
        source_evidence = source_evidence[:1]
    elif failure == "unexpected-kind":
        source_evidence = (*source_evidence[:2], source_evidence[1])
    elif failure == "aliased-output":
        data.mkdir()
        (data / "offline-seed").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match=message):
        capture_offline_evidence(
            request,
            data,
            tmp_path / "dist",
            SeedCaps(),
            extra_args,
            evidence=source_evidence,
            verifier=rust_cli,
        )
    assert not (tmp_path / "outside").exists()
    assert not (tmp_path / "701").exists()
    assert not (data / "offline-seed" / "701").exists()


@pytest.mark.parametrize(
    "locator",
    [
        None,
        "file:///fictional/attachment.txt",
        "https://source.invalid/attachments/a.txt?credential=fictional",
        "https://source.invalid/attachments/signed--fictional/a.txt",
        "https://source.invalid/attachments/ambiguous%20file.txt",
    ],
)
def test_offline_capture_rejects_private_or_unsupported_locators(locator: str | None) -> None:
    with pytest.raises(ValueError, match="attachment URL"):
        offline_seed._safe_locator(locator)


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _rewrite_digest(path: Path, document: dict[str, Any], key: str) -> str:
    del document[key]
    digest = hashlib.sha256(_json_bytes(document)).hexdigest()
    document[key] = digest
    path.write_bytes(_json_bytes(document))
    return digest


@pytest.mark.parametrize(
    ("projection", "reason"),
    [
        ([], "metadata must be JSON objects"),
        ({"status": "succeeded", "kind": "request-json"}, "result does not describe"),
    ],
)
def test_seed_requires_result_metadata_even_when_digests_match(
    tmp_path: Path,
    rust_cli: Path,
    source_evidence: tuple[SourceEvidence, ...],
    projection: object,
    reason: str,
) -> None:
    # Keep the receipt and WACZ linkage consistent so the importer must check
    # the content of this fictional result after the real Rust verifier succeeds.
    source = source_evidence[0]
    result, receipt_path, link_path = (
        tmp_path / "result.json",
        tmp_path / "receipt.json",
        tmp_path / "link.json",
    )
    encoded = _json_bytes(projection)
    result.write_bytes(encoded)
    receipt = json.loads(source.receipt.read_bytes())
    receipt["result"].update(bytes=len(encoded), sha256=hashlib.sha256(encoded).hexdigest())
    link = json.loads(source.link.read_bytes())
    link["receipt_sha256"] = _rewrite_digest(receipt_path, receipt, "receipt_sha256")
    _rewrite_digest(link_path, link, "link_sha256")
    altered = replace(source, result=result, receipt=receipt_path, link=link_path)
    data = tmp_path / "data"
    with pytest.raises(CaptureError) as error:
        capture_offline_evidence(
            REQUEST,
            data,
            tmp_path / "dist",
            SeedCaps(),
            (),
            evidence=(altered, *source_evidence[1:]),
            verifier=rust_cli,
        )
    assert reason in str(error.value.__cause__)
    assert not (data / "offline-seed" / "701").exists()


def test_seed_counts_retained_files_and_response_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_evidence: tuple[SourceEvidence, ...],
) -> None:
    def verified(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(command, returncode=0)

    # This test covers Python accounting. The dedicated handoff runs the real verifier.
    monkeypatch.setattr(offline_seed.subprocess, "run", verified)
    data_dir = tmp_path / "data"
    ledger = tmp_path / "ledger.jsonl"
    capture = partial(
        capture_offline_evidence,
        evidence=source_evidence,
        verifier=tmp_path / "stub-verifier",
    )
    summary = run_seed(
        requests=[REQUEST],
        ledger_path=ledger,
        data_dir=data_dir,
        derived_dir=data_dir / "derived",
        caps=SeedCaps(),
        dry_run=False,
        capture=capture,
    )
    (row,) = _read_rows(ledger)
    retained = data_dir / "offline-seed" / "701"
    for reported in (summary, row):
        assert reported["bytes_written"] == sum(
            path.stat().st_size for path in retained.rglob("*") if path.is_file()
        )
        assert reported["source_response_bytes"] == sum(
            evidence.raw.stat().st_size for evidence in source_evidence
        )


@pytest.mark.parametrize(
    ("counts", "error"),
    [
        ({"bytes_written": -1}, "non-negative byte count"),
        (
            {"bytes_written": 0, "source_response_bytes": True},
            "source response bytes must be a non-negative integer",
        ),
        (
            {"bytes_written": 0, "source_response_bytes": -1},
            "source response bytes must be a non-negative integer",
        ),
    ],
)
def test_seed_rejects_invalid_capture_byte_count(
    tmp_path: Path, counts: dict[str, int], error: str
) -> None:
    derived = _write_rows(tmp_path / "derived.jsonl", [{"request_id": 701}])
    ledger = tmp_path / "ledger.jsonl"

    def invalid_capture(*_args: object) -> dict[str, Any]:
        return {"derived_path": str(derived), **counts}

    with pytest.raises(ValueError, match=error):
        run_seed(
            requests=[REQUEST],
            ledger_path=ledger,
            data_dir=tmp_path / "data",
            derived_dir=derived.parent,
            caps=SeedCaps(),
            dry_run=False,
            capture=invalid_capture,
        )
    assert load_ledger(ledger) == set()


def test_legacy_seed_counts_retained_files_and_response_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    dist_dir = tmp_path / "dist"
    derived = data_dir / "raw" / "701"
    derived.mkdir(parents=True)
    dist_dir.mkdir()
    (derived / "request.json").write_bytes(b"{}")
    warc = data_dir / "capture.warc.gz"
    warc.write_bytes(b"warc")
    wacz = dist_dir / "capture.wacz"
    wacz.write_bytes(b"wacz")
    blob = data_dir / "attachment.txt"
    blob.write_bytes(b"blob")

    def legacy_capture(*_args: object) -> dict[str, Any]:
        return {
            "derived_path": str(derived),
            "warc_path": str(warc),
            "wacz_path": str(wacz),
            "resources": [{"path": str(blob)}, {"path": str(blob)}, {"path": None}],
            "bytes_written": 23,
        }

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", legacy_capture)
    ledger = tmp_path / "ledger.jsonl"
    summary = run_seed(
        requests=[REQUEST],
        ledger_path=ledger,
        data_dir=data_dir,
        derived_dir=derived.parent,
        dist_dir=dist_dir,
        caps=SeedCaps(),
        dry_run=False,
    )
    (row,) = _read_rows(ledger)
    for reported in (summary, row):
        assert reported["bytes_written"] == 14
        assert reported["source_response_bytes"] == 23
