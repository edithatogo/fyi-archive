import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts.build_reconciled_backfill_queue import (
    build_queue,
    prepare_queue_package,
    verify_queue_package,
)


def test_build_queue_requires_complete_retrieval_and_sorts_slugs() -> None:
    index = {
        "records": [
            {"source_url": "https://www.fyi.org.nz/request/zeta"},
            {"source_url": "https://www.fyi.org.nz/request/alpha"},
            {"source_url": "https://www.fyi.org.nz/request/alpha"},
            {"source_url": "https://www.fyi.org.nz/request/alpha/response/1"},
        ]
    }
    retrieval = {"retrieval_status": "complete", "pagination_complete": True}
    assert build_queue(index, retrieval) == [
        {
            "request_id": "alpha",
            "url_title": "alpha",
            "source_url": "https://www.fyi.org.nz/request/alpha",
        },
        {
            "request_id": "zeta",
            "url_title": "zeta",
            "source_url": "https://www.fyi.org.nz/request/zeta",
        },
    ]


def test_build_queue_rejects_incomplete_retrieval() -> None:
    try:
        build_queue({"records": []}, {"retrieval_status": "failed", "pagination_complete": False})
    except ValueError as error:
        assert "incomplete" in str(error)
    else:
        raise AssertionError("incomplete retrieval must fail closed")


def test_build_queue_collapses_html_and_json_representations() -> None:
    index = {
        "records": [
            {"source_url": "https://fyi.org.nz/request/42-title"},
            {"source_url": "https://fyi.org.nz/request/42-title.json"},
        ]
    }
    retrieval = {"retrieval_status": "complete", "pagination_complete": True}
    assert build_queue(index, retrieval) == [
        {
            "request_id": "42-title",
            "url_title": "42-title",
            "source_url": "https://fyi.org.nz/request/42-title",
        }
    ]


def test_build_queue_uses_canonical_live_manifest_and_keeps_archive_evidence() -> None:
    index = {
        "records": [
            {
                "source_url": "https://www.fyi.org.nz/request/alpha",
                "internet_archive_digests": ["digest-alpha"],
            },
            {"source_url": "https://www.fyi.org.nz/request/legacy-only"},
        ]
    }
    retrieval = {"retrieval_status": "complete", "pagination_complete": True}
    manifest = {
        "meta": {"source": "https://fyi.org.nz/"},
        "requests": [
            {"request_id": 2, "url_title": "alpha", "state": ""},
            {"request_id": 3, "url_title": "not-in-cdx", "state": ""},
            {"request_id": 1, "url_title": "dry-run-request-1", "state": "dry-run"},
        ],
    }

    assert build_queue(index, retrieval, manifest) == [
        {
            "request_id": 2,
            "url_title": "alpha",
            "source_url": "https://fyi.org.nz/request/alpha",
            "archive_source_urls": ["https://www.fyi.org.nz/request/alpha"],
            "archive_digests": ["digest-alpha"],
        },
        {
            "request_id": 3,
            "url_title": "not-in-cdx",
            "source_url": "https://fyi.org.nz/request/not-in-cdx",
            "archive_source_urls": [],
            "archive_digests": [],
        },
    ]


def test_hosted_queue_package_pins_inputs_and_accounts_for_archive_only(tmp_path: Path) -> None:
    raw = tmp_path / "cdx.json"
    raw.write_text("[]", encoding="utf-8")
    index = tmp_path / "index.json"
    index.write_text(
        json.dumps({
            "records": [
                {"source_url": "https://www.fyi.org.nz/request/example"},
                {"source_url": "https://www.fyi.org.nz/request/archive-only"},
            ]
        }),
        encoding="utf-8",
    )
    retrieval = tmp_path / "retrieval.json"
    retrieval.write_text(
        json.dumps({
            "retrieval_status": "complete",
            "pagination_complete": True,
            "response_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
        }),
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({
            "meta": {"source": "https://www.fyi.org.nz"},
            "requests": [
                {"request_id": 1, "url_title": "example", "state": "waiting"},
                {"request_id": 2, "url_title": "dry-run", "state": "dry-run"},
            ],
        }),
        encoding="utf-8",
    )
    manifest_digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    output = tmp_path / "queue.zip"

    def prepare(expected_digest: str = manifest_digest) -> dict[str, object]:
        return prepare_queue_package(
            raw_cdx=raw,
            source_index=index,
            retrieval_evidence=retrieval,
            captured_manifest=manifest,
            manifest_revision="a" * 40,
            manifest_sha256=expected_digest,
            source_run_id="123",
            implementation_revision="b" * 40,
            output=output,
        )

    receipt = prepare()
    assert receipt["queue_count"] == 1
    assert receipt["archive_only_slug_count"] == 1
    assert receipt["manifest_excluded_count"] == 1
    assert receipt["production_lease_authorized"] is False
    assert receipt["archive_completeness_claimed"] is False
    with ZipFile(output) as package:
        assert set(package.namelist()) == {"queue.jsonl", "receipt.json"}
        assert hashlib.sha256(package.read("queue.jsonl")).hexdigest() == receipt["queue_sha256"]
        assert json.loads(package.read("receipt.json")) == receipt
    package_digest = hashlib.sha256(output.read_bytes()).hexdigest()
    checked, rows = verify_queue_package(
        output,
        package_sha256=package_digest,
        manifest_revision="a" * 40,
        source_run_id="123",
    )
    assert checked == receipt
    assert len(rows) == 1
    assert rows[0]["request_id"] == 1
    with pytest.raises(ValueError, match="source run"):
        verify_queue_package(
            output,
            package_sha256=package_digest,
            manifest_revision="a" * 40,
            source_run_id="124",
        )
    with pytest.raises(ValueError, match="package SHA-256"):
        verify_queue_package(
            output,
            package_sha256="0" * 64,
            manifest_revision="a" * 40,
            source_run_id="123",
        )
    with ZipFile(output, "w") as package:
        package.writestr("queue.jsonl", '{"request_id": 2}\n')
        package.writestr("receipt.json", json.dumps(receipt))
    with pytest.raises(ValueError, match="queue SHA-256"):
        verify_queue_package(
            output,
            package_sha256=hashlib.sha256(output.read_bytes()).hexdigest(),
            manifest_revision="a" * 40,
            source_run_id="123",
        )
    with pytest.raises(ValueError, match="manifest SHA-256"):
        prepare("0" * 64)
    raw.write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError, match="CDX SHA-256"):
        prepare()
    retrieval.write_text(
        json.dumps({"retrieval_status": "failed", "pagination_complete": False}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="incomplete"):
        prepare()


def test_queue_rejects_malformed_rows_instead_of_counting_exclusions() -> None:
    index = {"records": []}
    retrieval = {"retrieval_status": "complete", "pagination_complete": True}
    manifest = {
        "meta": {"source": "https://fyi.org.nz/"},
        "requests": [{"request_id": 1, "url_title": "example"}, None],
    }
    with pytest.raises(ValueError, match="malformed request row"):
        build_queue(index, retrieval, manifest)
