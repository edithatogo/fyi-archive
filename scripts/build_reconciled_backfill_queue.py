"""Build a deterministic fyi-cli queue from a completed reconciled source inventory."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse
from zipfile import ZIP_STORED, ZipFile, ZipInfo


def request_slug(url: object) -> str:
    path = urlparse(str(url or "")).path.rstrip("/")
    prefix = "/request/"
    if not path.startswith(prefix):
        return ""
    slug = path.removeprefix(prefix)
    # HTML and JSON representations identify the same logical request.
    if slug.endswith(".json"):
        slug = slug.removesuffix(".json")
    return slug if slug and "/" not in slug else ""


def _archive_candidates(index: Mapping[str, object]) -> dict[str, list[dict[str, object]]]:
    records = index.get("records")
    if not isinstance(records, list):
        raise ValueError("source index has no records")
    candidates: dict[str, list[dict[str, object]]] = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        candidate = {str(key): value for key, value in row.items()}
        slug = request_slug(candidate.get("source_url"))
        if slug:
            candidates.setdefault(slug, []).append(candidate)
    return candidates


def _canonical_manifest_queue(
    manifest: Mapping[str, object], candidates: Mapping[str, list[dict[str, object]]]
) -> list[dict[str, object]]:
    meta = manifest.get("meta")
    source = meta.get("source") if isinstance(meta, dict) else None
    requests = manifest.get("requests")
    if not isinstance(source, str) or not source:
        raise ValueError("captured manifest has no canonical source URL")
    if not isinstance(requests, list):
        raise ValueError("captured manifest has no requests")

    queue: list[dict[str, object]] = []
    request_ids: set[int | str] = set()
    titles: set[str] = set()
    for request in requests:
        if not isinstance(request, dict):
            raise ValueError("malformed request row in captured manifest")
        if request.get("state") == "dry-run":
            continue
        request_id = request.get("request_id")
        title = request.get("url_title")
        if (
            isinstance(request_id, bool)
            or not isinstance(request_id, (int, str))
            or not str(request_id)
        ):
            raise ValueError("captured manifest contains an invalid request_id")
        if not isinstance(title, str) or not title:
            raise ValueError("captured manifest contains an invalid url_title")
        if request_id in request_ids or title in titles:
            raise ValueError("captured manifest contains duplicate request identities")
        request_ids.add(request_id)
        titles.add(title)
        archive_rows = candidates.get(title, [])
        archive_urls = sorted({
            str(row["source_url"])
            for row in archive_rows
            if isinstance(row.get("source_url"), str) and row["source_url"]
        })
        archive_digest_values: set[str] = set()
        for archive_row in archive_rows:
            values = archive_row.get("internet_archive_digests")
            if not isinstance(values, list):
                continue
            archive_digest_values.update(
                str(digest) for digest in values if isinstance(digest, str) and digest
            )
        queue.append({
            "request_id": request_id,
            "url_title": title,
            "source_url": f"{source.rstrip('/')}/request/{title}",
            "archive_source_urls": archive_urls,
            "archive_digests": sorted(archive_digest_values),
        })
    if not queue:
        raise ValueError("captured manifest has no non-dry-run requests")
    return sorted(
        queue,
        key=lambda row: (
            (
                0,
                int(row["request_id"]),
            )
            if isinstance(row["request_id"], int)
            or (isinstance(row["request_id"], str) and row["request_id"].isdigit())
            else (1, str(row["request_id"]))
        ),
    )


def build_queue(
    index: Mapping[str, object],
    retrieval: Mapping[str, object],
    manifest: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    if retrieval.get("retrieval_status") != "complete" or not retrieval.get("pagination_complete"):
        raise ValueError("reconciled source inventory is incomplete")
    candidates = _archive_candidates(index)
    if manifest is not None:
        return _canonical_manifest_queue(manifest, candidates)
    queue: dict[str, dict[str, object]] = {}
    for rows in candidates.values():
        for row in rows:
            source_url = str(row.get("source_url") or "")
            slug = request_slug(source_url)
            if not slug:
                continue
            candidate: dict[str, object] = {
                "request_id": slug,
                "url_title": slug,
                "source_url": source_url,
            }
            existing = queue.get(slug)
            # Prefer the canonical HTML URL when both representations are present.
            if existing is None or str(existing["source_url"]).endswith(".json"):
                queue[slug] = candidate
    if not queue:
        raise ValueError("completed source inventory has no canonical request URLs")
    return [queue[key] for key in sorted(queue)]


def prepare_queue_package(
    *,
    raw_cdx: Path,
    source_index: Path,
    retrieval_evidence: Path,
    captured_manifest: Path,
    manifest_revision: str,
    manifest_sha256: str,
    source_run_id: str,
    implementation_revision: str,
    output: Path,
) -> dict[str, object]:
    """Seal a completed, pinned index and manifest into a private queue candidate."""
    if not re.fullmatch(r"[0-9]+", source_run_id):
        raise ValueError("source run ID must be numeric")
    for revision in (manifest_revision, implementation_revision):
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError("exact commit revision required")
    retrieval_bytes = retrieval_evidence.read_bytes()
    retrieval = json.loads(retrieval_bytes)
    if retrieval.get("retrieval_status") != "complete" or not retrieval.get("pagination_complete"):
        raise ValueError("reconciled source inventory is incomplete")
    with raw_cdx.open("rb") as source:
        raw_digest = hashlib.file_digest(source, "sha256").hexdigest()
    if raw_digest != retrieval.get("response_sha256"):
        raise ValueError("CDX SHA-256 mismatch")
    manifest_bytes = captured_manifest.read_bytes()
    if hashlib.sha256(manifest_bytes).hexdigest() != manifest_sha256:
        raise ValueError("manifest SHA-256 mismatch")
    index_bytes = source_index.read_bytes()
    index = json.loads(index_bytes)
    manifest = json.loads(manifest_bytes)
    queue = build_queue(index, retrieval, manifest)
    requests = manifest["requests"]
    expected_count = sum(
        isinstance(row, dict) and row.get("state") != "dry-run" for row in requests
    )
    if expected_count != len(queue):
        raise ValueError("queue count differs from eligible manifest")
    manifest_slugs = {str(row["url_title"]) for row in queue}
    archive_only = set(_archive_candidates(index)) - manifest_slugs
    queue_bytes = "".join(json.dumps(row, sort_keys=True) + "\n" for row in queue).encode()
    receipt = {
        "schema": "fyi-archive.nz-backfill-queue-receipt.v1",
        "source_run_id": source_run_id,
        "implementation_revision": implementation_revision,
        "manifest_revision": manifest_revision,
        "manifest_sha256": manifest_sha256,
        "raw_cdx_sha256": raw_digest,
        "retrieval_evidence_sha256": hashlib.sha256(retrieval_bytes).hexdigest(),
        "source_index_sha256": hashlib.sha256(index_bytes).hexdigest(),
        "queue_sha256": hashlib.sha256(queue_bytes).hexdigest(),
        "manifest_count": len(requests),
        "manifest_excluded_count": len(requests) - len(queue),
        "queue_count": len(queue),
        "archive_only_slug_count": len(archive_only),
        "production_lease_authorized": False,
        "archive_completeness_claimed": False,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w") as package:
        package.writestr(ZipInfo("queue.jsonl"), queue_bytes)
        package.writestr(
            ZipInfo("receipt.json"), json.dumps(receipt, sort_keys=True).encode() + b"\n"
        )
    return receipt


def verify_queue_package(
    path: Path, *, package_sha256: str, manifest_revision: str, source_run_id: str
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """Verify a locally received candidate against independently supplied pins."""
    limit = 128 * 1024**2
    if path.stat().st_size > limit:
        raise ValueError("queue package exceeds byte budget")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != package_sha256:
            raise ValueError("queue package SHA-256 mismatch")
        source.seek(0)
        with ZipFile(source) as package:
            members = package.infolist()
            if len(members) != 2 or {item.filename for item in members} != {
                "queue.jsonl",
                "receipt.json",
            }:
                raise ValueError("unexpected queue package members")
            if any(item.compress_type != ZIP_STORED for item in members):
                raise ValueError("queue package must use stored members")
            if sum(item.file_size for item in members) > limit:
                raise ValueError("queue package exceeds member budget")
            receipt = json.loads(package.read("receipt.json"))
            queue_bytes = package.read("queue.jsonl")
    if not isinstance(receipt, dict) or receipt.get("schema") != (
        "fyi-archive.nz-backfill-queue-receipt.v1"
    ):
        raise ValueError("invalid queue receipt schema")
    if receipt.get("source_run_id") != source_run_id or not re.fullmatch(r"[0-9]+", source_run_id):
        raise ValueError("queue source run mismatch")
    if receipt.get("manifest_revision") != manifest_revision or not re.fullmatch(
        r"[a-f0-9]{40}", manifest_revision
    ):
        raise ValueError("queue manifest revision mismatch")
    for key in (
        "manifest_sha256",
        "raw_cdx_sha256",
        "retrieval_evidence_sha256",
        "source_index_sha256",
        "queue_sha256",
    ):
        value = receipt.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
            raise ValueError("invalid queue evidence digest")
    if hashlib.sha256(queue_bytes).hexdigest() != receipt["queue_sha256"]:
        raise ValueError("queue SHA-256 mismatch")
    if receipt.get("production_lease_authorized") is not False or (
        receipt.get("archive_completeness_claimed") is not False
    ):
        raise ValueError("queue candidate must not claim authority or completeness")
    rows = [json.loads(line) for line in queue_bytes.splitlines()]
    count = receipt.get("queue_count")
    if type(count) is not int or count < 1 or len(rows) != count:
        raise ValueError("queue count mismatch")
    manifest_count = receipt.get("manifest_count")
    excluded = receipt.get("manifest_excluded_count")
    archive_only = receipt.get("archive_only_slug_count")
    if (
        type(manifest_count) is not int
        or type(excluded) is not int
        or excluded < 0
        or manifest_count != count + excluded
    ):
        raise ValueError("queue receipt count accounting mismatch")
    if type(archive_only) is not int or archive_only < 0:
        raise ValueError("queue receipt archive-only count is invalid")
    previous_id = 0
    slugs: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid queue row")
        identity = row.get("request_id")
        slug = row.get("url_title")
        if type(identity) is not int or identity <= previous_id:
            raise ValueError("queue IDs must be strictly increasing positive integers")
        if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_.~-]+", slug):
            raise ValueError("invalid canonical request slug")
        if slug in {".", ".."} or slug in slugs:
            raise ValueError("duplicate or unsafe request slug")
        if row.get("source_url") not in {
            f"https://fyi.org.nz/request/{slug}",
            f"https://www.fyi.org.nz/request/{slug}",
        }:
            raise ValueError("queue source URL does not match NZ request identity")
        previous_id = identity
        slugs.add(slug)
    return receipt, rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-index", type=Path, required=True)
    parser.add_argument("--retrieval-evidence", type=Path, required=True)
    parser.add_argument("--captured-manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    queue = build_queue(
        json.loads(args.source_index.read_text(encoding="utf-8")),
        json.loads(args.retrieval_evidence.read_text(encoding="utf-8")),
        (
            json.loads(args.captured_manifest.read_text(encoding="utf-8"))
            if args.captured_manifest
            else None
        ),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in queue), encoding="utf-8"
    )
    print(json.dumps({"queue_count": len(queue), "output": str(args.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
