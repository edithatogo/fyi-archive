"""Manifest assembly for derived fyi.org.nz records."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from fyi_archive.instances import (
    DEFAULT_INSTANCE_ID,
    get_instance,
    instance_id_for_source,
    known_sources,
)
from fyi_archive.jurisdictions import authority_manifest_for_au
from fyi_archive.version import __version__

# Backward-compatible default (NZ). Prefer get_instance(...).source for multi-instance.
SOURCE_URL = "https://fyi.org.nz/"


def canonical_sha256(data: dict[str, Any]) -> str:
    """Hash a record with stable JSON ordering."""
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_request_record(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize one derived record into manifest shape."""
    request_id_value = data.get("request_id") or data.get("id")
    if request_id_value is None:
        raise ValueError("derived request record must contain request_id or id")
    request_id = int(request_id_value)
    normalized = {
        "request_id": request_id,
        "url_title": str(data.get("url_title") or f"request-{request_id}"),
        "title": str(data.get("title") or ""),
        "authority": normalize_authority(data.get("authority") or data.get("public_body")),
        "body_tag": data.get("body_tag"),
        "state": str(data.get("state") or ""),
        "html_captured": bool(data.get("html_captured", False)),
        "attachments": data.get("attachments") or [],
        "warc_record_ids": data.get("warc_record_ids") or [],
        "license": data.get("license"),
        "attribution": data.get("attribution"),
        "first_seen": data.get("first_seen"),
        "last_updated": data.get("last_updated"),
    }
    normalized["content_sha256"] = str(data.get("content_sha256") or canonical_sha256(normalized))
    return normalized


def normalize_authority(value: object) -> str:
    """Normalize scalar or FYI object authority values."""
    if isinstance(value, dict):
        return str(value.get("url_name") or value.get("name") or value.get("id") or "")
    return str(value or "")


def load_request_directory_record(request_json_path: Path) -> dict[str, Any]:
    """Load a fyi-cli derived request directory into manifest shape."""
    request_dir = request_json_path.parent
    data = json.loads(request_json_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"request record must be an object: {request_json_path}")
    if not data.get("request_id") and not data.get("id"):
        try:
            data["request_id"] = int(request_dir.name)
        except ValueError as error:
            raise ValueError(f"request directory name is not numeric: {request_dir}") from error
    attachments_path = request_dir / "attachments.json"
    snapshot_meta_path = request_dir / "snapshot_meta.json"
    attachments = (
        json.loads(attachments_path.read_text(encoding="utf-8"))
        if attachments_path.exists()
        else []
    )
    snapshot = (
        json.loads(snapshot_meta_path.read_text(encoding="utf-8"))
        if snapshot_meta_path.exists()
        else {}
    )
    if snapshot.get("source_evidence") is True:
        if not isinstance(attachments, list) or not all(
            isinstance(attachment, dict) for attachment in attachments
        ):
            raise ValueError("source evidence attachments must be a list of objects")
        for attachment in attachments:
            attachment.pop("source_url", None)
    resources = snapshot.get("resources") or []
    data["html_captured"] = (request_dir / "page.html").exists()
    data["attachments"] = attachments
    data["warc_record_ids"] = [
        str(resource["warc_record_id"]) for resource in resources if resource.get("warc_record_id")
    ]
    return normalize_request_record(data)


def load_derived_records(derived_dir: Path) -> list[dict[str, Any]]:
    """Load derived JSON records from a directory."""
    records = []
    for path in sorted(derived_dir.glob("*.json")):
        records.append(normalize_request_record(json.loads(path.read_text(encoding="utf-8"))))
    for path in sorted(derived_dir.glob("**/request.json")):
        records.append(load_request_directory_record(path))
    return records


def load_manifest_records(manifest_path: Path) -> list[dict[str, Any]]:
    """Load request records from an existing manifest."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate_manifest(manifest)
    return list(manifest["requests"])


def merge_manifest_records(manifest_paths: list[Path]) -> list[dict[str, Any]]:
    """Merge manifests by request ID, with later manifests replacing earlier ones."""
    by_request_id: dict[int, dict[str, Any]] = {}
    for manifest_path in manifest_paths:
        for record in load_manifest_records(manifest_path):
            by_request_id[int(record["request_id"])] = record
    return [by_request_id[request_id] for request_id in sorted(by_request_id)]


def reconcile_additive_records(
    manifest_paths: list[Path], *, instance_id: str, jurisdiction: str | None
) -> list[dict[str, Any]]:
    """Union a frozen baseline and candidate deltas; never replace conflicting records."""
    if len(manifest_paths) < 2:
        raise ValueError("a baseline and at least one candidate manifest are required")
    by_request_id: dict[int, dict[str, Any]] = {}
    source = get_instance(instance_id).source
    expected_jurisdiction = jurisdiction.upper() if jurisdiction else None
    for path in manifest_paths:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        validate_manifest(manifest)
        meta = manifest["meta"]
        observed_jurisdiction = meta.get("jurisdiction")
        observed_jurisdiction = observed_jurisdiction.upper() if observed_jurisdiction else None
        if meta["source"] != source or observed_jurisdiction != expected_jurisdiction:
            raise ValueError("additive candidate source or jurisdiction mismatch")
        seen: set[int] = set()
        for record in manifest["requests"]:
            request_id = record["request_id"]
            if request_id in seen:
                raise ValueError("duplicate request identity within additive input")
            seen.add(request_id)
            if record.get("state") == "dry-run":
                raise ValueError("synthetic records are not eligible for additive reconciliation")
            previous = by_request_id.get(request_id)
            if previous is not None and canonical_sha256(previous) != canonical_sha256(record):
                raise ValueError("conflicting request records require explicit reconciliation")
            by_request_id[request_id] = record
    return [by_request_id[key] for key in sorted(by_request_id)]


def build_manifest(
    records: list[dict[str, Any]],
    fyi_cli_version: str,
    *,
    instance_id: str = DEFAULT_INSTANCE_ID,
    jurisdiction: str | None = None,
) -> dict[str, Any]:
    """Build a manifest document for the given archive instance."""
    instance = get_instance(instance_id)
    meta: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": instance.source,
        "instance_id": instance.id,
        "version": __version__,
        "record_count": len(records),
        "schema": "schemas/manifest.schema.json",
        "fyi_cli_version": fyi_cli_version,
    }
    if jurisdiction is not None and str(jurisdiction).strip():
        meta["jurisdiction"] = str(jurisdiction).strip().upper()
    return {
        "meta": meta,
        "requests": records,
    }


def validate_manifest(manifest: dict[str, Any]) -> None:
    """Validate the subset required by schemas/manifest.schema.json."""
    meta = manifest.get("meta")
    requests = manifest.get("requests")
    if not isinstance(meta, dict) or not isinstance(requests, list):
        msg = "Manifest must contain object 'meta' and array 'requests'"
        raise ValueError(msg)
    source = meta.get("source")
    if not isinstance(source, str) or source not in known_sources():
        allowed = ", ".join(sorted(known_sources()))
        msg = f"Manifest source must be one of: {allowed}"
        raise ValueError(msg)
    instance_id = meta.get("instance_id")
    if instance_id is None:
        # Legacy NZ manifests omit instance_id; infer from source.
        inferred = instance_id_for_source(source)
        if inferred is None:
            msg = "Manifest meta.instance_id missing and source is not catalogued"
            raise ValueError(msg)
        instance_id = inferred
    if not isinstance(instance_id, str):
        msg = "Manifest meta.instance_id must be a string"
        raise ValueError(msg)
    instance = get_instance(instance_id)
    if source != instance.source:
        msg = (
            f"Manifest source {source!r} does not match instance "
            f"{instance_id!r} source {instance.source!r}"
        )
        raise ValueError(msg)
    jurisdiction = meta.get("jurisdiction")
    if jurisdiction is not None and not isinstance(jurisdiction, str):
        msg = "Manifest meta.jurisdiction must be a string when present"
        raise ValueError(msg)
    if isinstance(jurisdiction, str) and jurisdiction:
        expected_jurisdiction = jurisdiction.upper()
        for record in requests:
            record_jurisdiction = record.get("jurisdiction")
            if (
                isinstance(record_jurisdiction, str)
                and record_jurisdiction
                and record_jurisdiction.upper() != expected_jurisdiction
            ):
                raise ValueError("Manifest record jurisdiction does not match meta.jurisdiction")
    if meta.get("record_count") != len(requests):
        msg = "Manifest record_count does not match request count"
        raise ValueError(msg)
    for record in requests:
        if not isinstance(record.get("request_id"), int) or record["request_id"] < 1:
            msg = "Manifest request_id must be a positive integer"
            raise ValueError(msg)
        digest = record.get("content_sha256")
        if not isinstance(digest, str) or len(digest) != 64:
            msg = "Manifest content_sha256 must be a 64-character hex string"
            raise ValueError(msg)


def write_manifest_outputs(
    *,
    manifest: dict[str, Any],
    manifest_path: Path,
    parquet_path: Path,
    authorities_path: Path,
    instance_id: str = DEFAULT_INSTANCE_ID,
) -> None:
    """Write JSON, Parquet, and authority summary outputs."""
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    requests = manifest["requests"]
    pl.DataFrame(requests).write_parquet(parquet_path)

    if instance_id == "au-rtk":
        authorities_document = authority_manifest_for_au(requests)
    else:
        authorities = sorted({
            record.get("authority", "") for record in requests if record.get("authority")
        })
        authorities_document = {"authorities": authorities}
    authorities_path.write_text(
        json.dumps(authorities_document, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def assemble_manifest(
    *,
    derived_dir: Path,
    manifest_path: Path,
    parquet_path: Path,
    authorities_path: Path,
    fyi_cli_version: str,
    instance_id: str = DEFAULT_INSTANCE_ID,
    jurisdiction: str | None = None,
) -> dict[str, Any]:
    """Assemble and write the latest manifest from derived records."""
    records = load_derived_records(derived_dir)
    manifest = build_manifest(
        records,
        fyi_cli_version,
        instance_id=instance_id,
        jurisdiction=jurisdiction,
    )
    validate_manifest(manifest)
    write_manifest_outputs(
        manifest=manifest,
        manifest_path=manifest_path,
        parquet_path=parquet_path,
        authorities_path=authorities_path,
        instance_id=instance_id,
    )
    return manifest


def merge_manifests(
    *,
    manifest_paths: list[Path],
    manifest_path: Path,
    parquet_path: Path,
    authorities_path: Path,
    fyi_cli_version: str,
    instance_id: str = DEFAULT_INSTANCE_ID,
    jurisdiction: str | None = None,
    additive_only: bool = False,
) -> dict[str, Any]:
    """Merge existing manifest JSON files and write consolidated outputs."""
    records = (
        reconcile_additive_records(
            manifest_paths, instance_id=instance_id, jurisdiction=jurisdiction
        )
        if additive_only
        else merge_manifest_records(manifest_paths)
    )
    manifest = build_manifest(
        records,
        fyi_cli_version,
        instance_id=instance_id,
        jurisdiction=jurisdiction,
    )
    validate_manifest(manifest)
    write_manifest_outputs(
        manifest=manifest,
        manifest_path=manifest_path,
        parquet_path=parquet_path,
        authorities_path=authorities_path,
        instance_id=instance_id,
    )
    return manifest
