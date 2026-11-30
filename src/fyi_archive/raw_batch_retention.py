"""Verify raw capture bytes before a temporary artifact can earn queue credit."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from typing import Any, BinaryIO
from urllib.parse import urlsplit

from fyi_system.fetch import extract_request_artifacts
from warcio.archiveiterator import ArchiveIterator

from fyi_archive.archive_package import sha256_file
from fyi_archive.offline_seed import (
    MAX_ATTACHMENT_COUNT,
    MAX_EVIDENCE_FILE_BYTES,
    SourceEvidence,
    capture_offline_evidence,
)
from fyi_archive.seed import CaptureError, SeedCaps, SeedRequest

MAX_RAW_BYTES = 2 * 1024**3
MAX_RAW_FILES = 10000


def _digest_stream(stream: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        size += len(chunk)
        if size > MAX_RAW_BYTES:
            raise ValueError("raw response exceeds retention byte budget")
        digest.update(chunk)
    return digest.hexdigest(), size


def _safe_file(root: Path, path: Path) -> Path:
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("missing or unsafe raw object")
    return path


def _warc_resources(root: Path) -> dict[str, tuple[str, str, int]]:
    result: dict[str, tuple[str, str, int]] = {}
    total = 0
    expanded_total = 0
    for path in sorted((root / "data/warc").glob("*.warc.gz")):
        # fyi-cli uses a single gzip member for multiple records. Expand only
        # the outer container with a shared byte budget; preserve original bytes.
        with (
            gzip.open(_safe_file(root, path), "rb") as compressed,
            SpooledTemporaryFile(max_size=8 * 1024**2) as stream,
        ):
            for chunk in iter(lambda: compressed.read(1024 * 1024), b""):
                expanded_total += len(chunk)
                if expanded_total > MAX_RAW_BYTES:
                    raise ValueError("expanded WARC container exceeds retention budget")
                stream.write(chunk)
            stream.seek(0)
            for record in ArchiveIterator(stream):
                if record.rec_type != "response":
                    continue
                identity = record.rec_headers.get_header("WARC-Record-ID")
                if not identity or identity in result:
                    raise ValueError("missing or duplicate WARC record identity")
                target = record.rec_headers.get_header("WARC-Target-URI")
                if not target:
                    raise ValueError("missing WARC response target")
                # HTTP content was already decoded by the capture adapter.
                digest, size = _digest_stream(record.raw_stream)
                total += size
                if total > MAX_RAW_BYTES:
                    raise ValueError("raw batch exceeds decompressed byte budget")
                result[identity] = (target, digest, size)
    return result


def _check_request(
    root: Path,
    request: Path,
    warc: dict[str, tuple[str, str, int]],
    resources: list[dict[str, Any]],
) -> set[str]:
    if not {"json", "html"}.issubset({row["kind"] for row in resources}):
        raise ValueError("raw JSON and HTML response evidence required")
    identities: set[str] = set()
    for row in resources:
        identity = row["warc_record_id"]
        expected = (row["sha256"], row["size"])
        if warc.get(identity) != (row["url"], *expected):
            raise ValueError("missing or corrupt WARC response")
        identities.add(identity)
        path = None
        if row["kind"] == "html":
            path = request.parent / "page.html"
        elif row["kind"] == "attachment":
            relative = Path(row["path"])
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or relative.parts[:2] != ("data", "attachments")
            ):
                raise ValueError("unsafe attachment path")
            path = root / relative
        if path is not None:
            _safe_file(root, path)
            if (sha256_file(path), path.stat().st_size) != expected:
                raise ValueError("raw object digest or size mismatch")
    return identities


def _attachment_census(
    root: Path, request: Path, resources: list[dict[str, Any]], source_json: Path
) -> dict[str, Any]:
    base_url = next(row["url"] for row in resources if row["kind"] == "html")
    document = json.loads(_safe_file(root, source_json).read_text(encoding="utf-8"))
    html = _safe_file(root, request.parent / "page.html").read_bytes()
    discovered = extract_request_artifacts(document, html=html, base_url=base_url)
    expected = {row["url"] for row in discovered["attachments"]}
    retained = {row["url"] for row in resources if row["kind"] == "attachment"}
    missing = expected - retained
    return {
        "request_path": request.relative_to(root).as_posix(),
        "scope": "pinned_adapter_discovery",
        "expected_count": len(expected),
        "retained_count": len(retained),
        "missing_count": len(missing),
        "missing_url_sha256": sorted(hashlib.sha256(url.encode()).hexdigest() for url in missing),
        "http_status": None,
    }


def _check_linked_request(
    root: Path, request: Path, resources: list[dict[str, Any]], rust_cli: Path
) -> tuple[set[str], list[dict[str, Any]]]:
    """Reverify each retained response and reconstruct its derived request."""
    case = request.parent
    if not 2 <= len(resources) <= MAX_ATTACHMENT_COUNT + 2:
        raise ValueError("invalid linked source resource count")
    evidence_dir = case / "evidence"
    evidence = [
        SourceEvidence(
            resource["kind"],
            _safe_file(root, evidence_dir / f"{index}-raw.raw"),
            _safe_file(root, evidence_dir / f"{index}-result.json"),
            _safe_file(root, evidence_dir / f"{index}-receipt.json"),
            _safe_file(root, evidence_dir / f"{index}-wacz.wacz"),
            _safe_file(root, evidence_dir / f"{index}-link.json"),
        )
        for index, resource in enumerate(resources)
    ]
    if len(list(evidence_dir.iterdir())) != 5 * len(evidence):
        raise ValueError("unexpected object in linked source evidence")
    if evidence[1].receipt.stat().st_size > MAX_EVIDENCE_FILE_BYTES:
        raise ValueError("linked page receipt exceeds its verification budget")
    try:
        page_receipt = json.loads(evidence[1].receipt.read_bytes())
        page_url = page_receipt["responses"][0]["url"]
        slug = urlsplit(page_url).path.rsplit("/", 1)[-1]
        with TemporaryDirectory(prefix="fyi-retained-source-") as workspace:
            checked = capture_offline_evidence(
                SeedRequest(request_id=case.name, url_title=slug),
                Path(workspace).resolve(),
                Path(workspace),
                SeedCaps(max_bytes=MAX_RAW_BYTES),
                (),
                evidence=evidence,
                verifier=rust_cli,
            )
            rebuilt = Path(checked["derived_path"]).parent
            for name in ("request.json", "page.html", "attachments.json", "snapshot_meta.json"):
                if sha256_file(_safe_file(root, case / name)) != sha256_file(rebuilt / name):
                    raise ValueError(
                        "retained linked request differs from verified source evidence"
                    )
    except (CaptureError, IndexError, KeyError, TypeError) as error:
        raise ValueError("retained linked source verification failed") from error
    attachments = json.loads((case / "attachments.json").read_bytes())
    census_resources = [{"kind": "html", "url": page_url}]
    census_resources.extend(
        {"kind": "attachment", "url": attachment["source_url"]} for attachment in attachments
    )
    return {resource["warc_record_id"] for resource in resources}, census_resources


def build_raw_inventory(
    root: Path, *, expected_requests: int, rust_cli: Path | None = None
) -> dict[str, Any]:
    """Require reconstructable original responses, not a manifest-only artifact."""
    requests = sorted((root / "data/raw/requests").glob("*/*/request.json"))
    if expected_requests < 1 or len(requests) != expected_requests:
        raise ValueError("raw request count does not match the credited batch")
    paths = []
    total = 0
    for directory in (root / "data", root / "dist/site_snapshots"):
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError("unsafe symlink in raw package")
            if path.is_dir():
                continue
            _safe_file(root, path)
            total += path.stat().st_size
            paths.append(path)
            if len(paths) > MAX_RAW_FILES or total > MAX_RAW_BYTES:
                raise ValueError("raw package exceeds retention budget")
    warc = _warc_resources(root)
    required: set[str] = set()
    attachment_census = []
    for request in requests:
        metadata = json.loads(_safe_file(root, request.parent / "snapshot_meta.json").read_bytes())
        resources = metadata["resources"]
        source_json = request
        if metadata.get("source_evidence") is True:
            if rust_cli is None or not rust_cli.is_absolute():
                raise ValueError("linked source evidence requires an absolute Rust verifier path")
            identities, resources = _check_linked_request(root, request, resources, rust_cli)
            source_json = request.parent / "evidence/0-raw.raw"
        else:
            identities = _check_request(root, request, warc, resources)
        required.update(identities)
        attachment_census.append(_attachment_census(root, request, resources, source_json))
    return {
        "schema": "fyi-archive.raw-batch-inventory.v1",
        "request_count": len(requests),
        "warc_resource_count": len(required),
        "attachment_census": attachment_census,
        "total_bytes": total,
        "public_publication_verified": False,
        "storage_scope": "temporary GitHub artifact; durable publication still required",
        "files": [
            {
                "path": path.relative_to(root).as_posix(),
                "sha256": sha256_file(path),
                "size": path.stat().st_size,
            }
            for path in paths
        ],
    }


def verify_raw_inventory(
    root: Path, expected: dict[str, Any], *, rust_cli: Path | None = None
) -> None:
    """Rebuild the inventory from freshly downloaded bytes and compare exactly."""
    actual = build_raw_inventory(
        root, expected_requests=expected["request_count"], rust_cli=rust_cli
    )
    if actual != expected:
        raise ValueError("restored raw package differs from pre-upload inventory")
    if any(row["missing_count"] for row in actual["attachment_census"]):
        raise ValueError("retained attachment gaps prevent queue credit")


def _source_observations(
    root: Path, inventory: dict[str, Any], *, linked: bool
) -> dict[str, list[tuple[str, str, str, int]]]:
    hashes = {file["path"]: file["sha256"] for file in inventory["files"]}

    def read_verified(path: Path) -> dict[str, Any]:
        payload = _safe_file(root, path).read_bytes()
        if hashlib.sha256(payload).hexdigest() != hashes.get(path.relative_to(root).as_posix()):
            raise ValueError("retained source metadata changed after verification")
        return json.loads(payload)

    observations: dict[str, list[tuple[str, str, str, int]]] = {}
    kinds = {"request-json": "json", "request-page": "html", "attachment": "attachment"}
    for path in sorted((root / "data/raw/requests").glob("*/*/snapshot_meta.json")):
        metadata = read_verified(path)
        if (metadata.get("source_evidence") is True) != linked:
            raise ValueError("source parity requires separate legacy and Rust batch roots")
        request_id = path.parent.name
        if request_id in observations:
            raise ValueError("duplicate request in source parity")
        responses = []
        for index, resource in enumerate(metadata["resources"]):
            if linked:
                receipt = read_verified(path.parent / f"evidence/{index}-receipt.json")
                response = receipt["responses"][0]
                kind = kinds[resource["kind"]]
                url, digest, size = response["url"], response["sha256"], response["bytes"]
            else:
                kind = resource["kind"]
                url, digest, size = resource["url"], resource["sha256"], resource["size"]
            responses.append((kind, url, digest, size))
        if not linked:
            page = next(url for kind, url, _, _ in responses if kind == "html")
            url_parts = urlsplit(page)
            request_path = url_parts.path.rsplit("/", 1)[0]
            numeric_json = url_parts._replace(path=f"{request_path}/{request_id}.json").geturl()
            canonical_json = url_parts._replace(path=f"{url_parts.path}.json").geturl()
            responses = [
                (
                    kind,
                    canonical_json if kind == "json" and url == numeric_json else url,
                    digest,
                    size,
                )
                for kind, url, digest, size in responses
            ]
        observations[request_id] = responses
    return observations


def verify_raw_source_parity(
    legacy_root: Path, rust_root: Path, *, expected_requests: int, rust_cli: Path
) -> None:
    """Verify both batch roots and compare their ordered source observations."""
    legacy = build_raw_inventory(legacy_root, expected_requests=expected_requests)
    rust = build_raw_inventory(rust_root, expected_requests=expected_requests, rust_cli=rust_cli)
    if any(row["missing_count"] for item in (legacy, rust) for row in item["attachment_census"]):
        raise ValueError("retained attachment gaps prevent source parity")
    old = _source_observations(legacy_root, legacy, linked=False)
    new = _source_observations(rust_root, rust, linked=True)
    if len(old) != expected_requests or len(new) != expected_requests:
        raise ValueError("source parity requires each request exactly once")
    mismatches = sum(
        old.get(request_id) != new.get(request_id) for request_id in old.keys() | new.keys()
    )
    if mismatches:
        raise ValueError(f"raw source parity differs for {mismatches} request(s)")
