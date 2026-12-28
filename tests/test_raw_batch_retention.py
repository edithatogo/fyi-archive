"""Raw restoration must reject metadata-only or corrupted capture packages."""

import gzip
import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest
from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from fyi_archive.raw_batch_retention import build_raw_inventory, verify_raw_inventory
from scripts import preserve_nz_raw_batch


def make_capture(
    root: Path, *, encoded_attachment: bool = False, html: bytes = b"<html>public fixture</html>"
) -> None:
    request = root / "data/raw/requests/example/1"
    request.mkdir(parents=True)
    (request / "request.json").write_text('{"id":1}', encoding="utf-8")
    (request / "page.html").write_bytes(html)
    attachment = root / "data/attachments/object"
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(
        gzip.compress(b"fixture attachment") if encoded_attachment else b"fixture attachment"
    )
    warc = root / "data/warc/capture.warc.gz"
    warc.parent.mkdir(parents=True)
    resources = []
    with warc.open("wb") as stream:
        writer = WARCWriter(stream, gzip=True)
        for kind, payload, path in [
            ("json", b'{"id": 1}', None),
            ("html", html, None),
            ("attachment", attachment.read_bytes(), "data/attachments/object"),
        ]:
            record = writer.create_warc_record(
                "https://example.org/" + kind,
                "response",
                payload=io.BytesIO(payload),
                http_headers=StatusAndHeaders(
                    "200 OK",
                    [("Content-Encoding", "gzip")]
                    if encoded_attachment and kind == "attachment"
                    else [],
                    protocol="HTTP/1.1",
                ),
            )
            writer.write_record(record)
            resources.append({
                "kind": kind,
                "url": "https://example.org/" + kind,
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "path": path,
                "warc_record_id": record.rec_headers.get_header("WARC-Record-ID"),
            })
    (request / "snapshot_meta.json").write_text(
        json.dumps({"resources": resources}), encoding="utf-8"
    )


def test_exact_raw_inventory_survives_clean_directory_restore(tmp_path: Path) -> None:
    make_capture(tmp_path / "capture")
    expected = build_raw_inventory(tmp_path / "capture", expected_requests=1)
    shutil.copytree(tmp_path / "capture", tmp_path / "restored")
    verify_raw_inventory(tmp_path / "restored", expected)
    assert expected["request_count"] == 1
    assert expected["warc_resource_count"] == 3
    assert expected["public_publication_verified"] is False
    (tmp_path / "restored/data/raw/requests/example/1/page.html").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match=r"raw|WARC|retained"):
        verify_raw_inventory(tmp_path / "restored", expected)


@pytest.mark.parametrize(
    "missing",
    [
        "data/warc/capture.warc.gz",
        "data/attachments/object",
        "data/raw/requests/example/1/page.html",
    ],
)
def test_missing_raw_object_fails(tmp_path: Path, missing: str) -> None:
    make_capture(tmp_path)
    (tmp_path / missing).unlink()
    with pytest.raises(ValueError, match=r"raw|WARC|retained"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_metadata_only_and_wrong_request_count_fail(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"raw|WARC|retained"):
        build_raw_inventory(tmp_path, expected_requests=1)
    make_capture(tmp_path)
    with pytest.raises(ValueError, match=r"raw|WARC|retained"):
        build_raw_inventory(tmp_path, expected_requests=2)


def test_symlink_cannot_enter_retained_package(tmp_path: Path) -> None:
    make_capture(tmp_path)
    (tmp_path / "data/link").symlink_to(tmp_path / "data/attachments/object")
    with pytest.raises(ValueError, match="unsafe"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_workflow_restores_raw_before_crediting_progress() -> None:
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/nz_real_backfill_batch.yml"
    ).read_text(encoding="utf-8")
    assert "verify_raw_batch.py build" in workflow
    assert "preserve_nz_raw_batch.py" in workflow
    assert workflow.index("preserve_nz_raw_batch.py") < workflow.index(
        "- name: Complete durable NZ range receipt"
    )
    assert "data/\n            dist/site_snapshots/" not in workflow
    assert "raw_package_manifest_sha256" in workflow
    assert "--receipt .tmp/nz-durable-receipt.json" in workflow
    assert "--fyi-cli-version 1.2.0" not in workflow


def test_attachment_path_escape_is_rejected(tmp_path: Path) -> None:
    make_capture(tmp_path)
    metadata = tmp_path / "data/raw/requests/example/1/snapshot_meta.json"
    document = json.loads(metadata.read_text(encoding="utf-8"))
    document["resources"][-1]["path"] = "../outside"
    metadata.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="unsafe attachment"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_response_url_matches_its_warc_target(tmp_path: Path) -> None:
    make_capture(tmp_path)
    metadata = tmp_path / "data/raw/requests/example/1/snapshot_meta.json"
    document = json.loads(metadata.read_bytes())
    document["resources"][0]["url"] = "https://example.org/another-request.json"
    metadata.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt WARC response"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_response_requires_a_warc_target(tmp_path: Path) -> None:
    make_capture(tmp_path)
    warc = tmp_path / "data/warc/capture.warc.gz"
    original = gzip.decompress(warc.read_bytes())
    target_header = b"WARC-Target-URI: https://example.org/json\r\n"
    assert target_header in original
    warc.write_bytes(gzip.compress(original.replace(target_header, b"WARC-Target-URI:\r\n", 1)))
    with pytest.raises(ValueError, match="missing WARC response target"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_missing_response_kind_and_wrong_receipt_fail(tmp_path: Path) -> None:
    make_capture(tmp_path)
    expected = build_raw_inventory(tmp_path, expected_requests=1)
    expected["total_bytes"] += 1
    with pytest.raises(ValueError, match="differs"):
        verify_raw_inventory(tmp_path, expected)
    metadata = tmp_path / "data/raw/requests/example/1/snapshot_meta.json"
    document = json.loads(metadata.read_text(encoding="utf-8"))
    document["resources"] = document["resources"][1:]
    metadata.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="JSON and HTML"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_retention_file_budget_is_enforced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_capture(tmp_path)
    monkeypatch.setattr("fyi_archive.raw_batch_retention.MAX_RAW_FILES", 1)
    with pytest.raises(ValueError, match="budget"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_hashes_stored_payload_without_second_http_content_decoding(tmp_path: Path) -> None:
    """Capture bytes are already HTTP-decoded; a gzip file must stay a gzip file."""
    make_capture(tmp_path, encoded_attachment=True)
    inventory = build_raw_inventory(tmp_path, expected_requests=1)
    assert inventory["warc_resource_count"] == 3


def test_single_gzip_member_with_multiple_warc_records(tmp_path: Path) -> None:
    """The pinned capture adapter wraps the entire WARC in one gzip member."""
    make_capture(tmp_path)
    warc = tmp_path / "data/warc/capture.warc.gz"
    warc.write_bytes(gzip.compress(gzip.decompress(warc.read_bytes())))
    assert build_raw_inventory(tmp_path, expected_requests=1)["warc_resource_count"] == 3


def test_expanded_warc_container_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_capture(tmp_path)
    warc = tmp_path / "data/warc/capture.warc.gz"
    warc.write_bytes(gzip.compress(b"x" * 100_000))
    monkeypatch.setattr("fyi_archive.raw_batch_retention.MAX_RAW_BYTES", 10_000)
    with pytest.raises(ValueError, match=r"expanded WARC.*budget"):
        build_raw_inventory(tmp_path, expected_requests=1)


def test_post_capture_failures_have_retained_diagnostics_before_lease_release() -> None:
    workflow = (
        Path(__file__).parents[1] / ".github/workflows/nz_real_backfill_batch.yml"
    ).read_text()
    assert (
        workflow.index("- name: Complete durable NZ range receipt")
        < workflow.index("- name: Retain sanitized failed-range marker")
        < workflow.index("- name: Upload sanitized failed-range marker")
    )


def test_missing_attachment_is_retained_as_gap_and_blocks_credit(tmp_path: Path) -> None:
    make_capture(tmp_path, html=b'<a href="/request/1/attach/1/missing.pdf">file</a>')
    inventory = build_raw_inventory(tmp_path, expected_requests=1)
    assert inventory["attachment_census"][0]["missing_count"] == 1
    assert inventory["attachment_census"][0]["http_status"] is None
    with pytest.raises(ValueError, match="attachment gaps"):
        verify_raw_inventory(tmp_path, inventory)


def test_complete_attachment_census_does_not_infer_country_completeness(tmp_path: Path) -> None:
    make_capture(tmp_path)
    inventory = build_raw_inventory(tmp_path, expected_requests=1)
    assert inventory["attachment_census"][0]["missing_count"] == 0
    assert inventory["attachment_census"][0]["scope"] == "pinned_adapter_discovery"
    verify_raw_inventory(tmp_path, inventory)


def test_private_raw_batch_reconstructs_original_bytes_and_rejects_wrong_ids(
    tmp_path: Path,
) -> None:
    root = tmp_path / "capture"
    make_capture(root)
    inventory = build_raw_inventory(root, expected_requests=1)
    (root / "raw-package-manifest.json").write_text(json.dumps(inventory), encoding="utf-8")
    (root / "manifests").mkdir()
    (root / "manifests/latest_manifest.json").write_text(
        '{"requests":[{"request_id":1}]}', encoding="utf-8"
    )
    (root / "manifests/latest_manifest.parquet").write_bytes(b"fictional parquet")
    (root / "dist/process-events").mkdir(parents=True)
    (root / "dist/process-events/events.jsonl").write_text("{}\n", encoding="utf-8")
    (root / "dist/process-events/attachments.jsonl").write_text("", encoding="utf-8")
    evidence: dict[str, object] = {"batch_size": 1}
    for key, relative in (
        ("raw_package_manifest_sha256", "raw-package-manifest.json"),
        ("manifest_sha256", "manifests/latest_manifest.json"),
        ("events_sha256", "dist/process-events/events.jsonl"),
        ("attachments_sha256", "dist/process-events/attachments.jsonl"),
    ):
        evidence[key] = hashlib.sha256((root / relative).read_bytes()).hexdigest()
    (root / "dist/nz-real-backfill-evidence.json").write_text(
        json.dumps(evidence), encoding="utf-8"
    )
    selected = tmp_path / "selected.jsonl"
    selected.write_text('{"request_id":1}\n', encoding="utf-8")
    package = tmp_path / "batch.zip"
    assert preserve_nz_raw_batch.build_package(root, package, selected=selected) == evidence
    assert (
        preserve_nz_raw_batch.restore_and_verify(package, tmp_path / "restore", selected=selected)
        == evidence
    )
    selected.write_text('{"request_id":2}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="identities"):
        preserve_nz_raw_batch.build_package(root, tmp_path / "bad.zip", selected=selected)
    selected.write_text('{"request_id":1}\\n', encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        preserve_nz_raw_batch.build_package(root, tmp_path / "bad-json.zip", selected=selected)
    selected.write_text('{"request_id":1}\n', encoding="utf-8")
    (root / "data/raw/requests/example/1").rename(root / "data/raw/requests/example/invalid")
    inventory = build_raw_inventory(root, expected_requests=1)
    (root / "raw-package-manifest.json").write_text(json.dumps(inventory), encoding="utf-8")
    with pytest.raises(ValueError, match="raw request identity"):
        preserve_nz_raw_batch.build_package(root, tmp_path / "bad-name.zip", selected=selected)
