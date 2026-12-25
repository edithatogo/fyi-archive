"""Seal an NZ batch and verify its private Hub readback before queue credit."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import ZIP_STORED, ZipFile

from huggingface_hub import HfApi, hf_hub_download
from huggingface_hub.hf_api import DatasetInfo

from fyi_archive.publish.hf_publish import sha256_file
from fyi_archive.raw_batch_retention import MAX_RAW_BYTES, MAX_RAW_FILES, verify_raw_inventory

INDEX_DATASET = "edithatogo/fyi-archive-nz-private-evidence"

SIDECARS = (
    "raw-package-manifest.json",
    "manifests/latest_manifest.json",
    "manifests/latest_manifest.parquet",
    "dist/process-events/events.jsonl",
    "dist/process-events/attachments.jsonl",
    "dist/nz-real-backfill-evidence.json",
)
MAX_PACKAGE_BYTES = MAX_RAW_BYTES + 128 * 1024**2


def safe_relative(value: str) -> Path:
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or not path.parts
        or ".." in path.parts
        or "\\" in value
        or path.as_posix() != value
    ):
        raise ValueError("unsafe package member")
    return Path(*path.parts)


def verified_files(root: Path, *, selected: Path) -> tuple[dict[str, Any], dict[str, Path]]:
    """Verify actual IDs, original objects, and exact sidecars."""
    inventory = json.loads((root / SIDECARS[0]).read_bytes())
    verify_raw_inventory(root, inventory)
    manifest = json.loads((root / SIDECARS[1]).read_bytes())
    rows = [json.loads(line) for line in selected.read_bytes().splitlines()]
    selected_ids = [row["request_id"] for row in rows]
    manifest_ids = [row["request_id"] for row in manifest["requests"]]
    raw_ids = []
    for path in (root / "data/raw/requests").glob("*/*/request.json"):
        if not re.fullmatch(r"[1-9][0-9]*", path.parent.name):
            raise ValueError("invalid raw request identity")
        request = json.loads(path.read_bytes())
        identity = int(path.parent.name)
        if request.get("id", request.get("request_id", identity)) != identity:
            raise ValueError("raw request identity differs from directory")
        raw_ids.append(identity)
    if (
        not selected_ids
        or any(type(identity) is not int or identity < 1 for identity in selected_ids)
        or sorted(selected_ids) != sorted(set(manifest_ids))
        or sorted(selected_ids) != sorted(raw_ids)
        or len(manifest_ids) != len(selected_ids)
    ):
        raise ValueError("batch request identities differ from selected queue")
    evidence = json.loads((root / SIDECARS[-1]).read_bytes())
    if evidence.get("batch_size") != len(rows):
        raise ValueError("batch size differs from selected queue")
    for key, relative in (
        ("raw_package_manifest_sha256", SIDECARS[0]),
        ("manifest_sha256", SIDECARS[1]),
        ("events_sha256", SIDECARS[3]),
        ("attachments_sha256", SIDECARS[4]),
    ):
        if evidence.get(key) != sha256_file(root / relative):
            raise ValueError("batch sidecar digest mismatch")
    names = sorted({item["path"] for item in inventory["files"]} | set(SIDECARS))
    files: dict[str, Path] = {}
    total = 0
    for name in names:
        file = root / safe_relative(name)
        if (
            file.is_symlink()
            or not file.is_file()
            or not file.resolve().is_relative_to(root.resolve())
        ):
            raise ValueError("missing or unsafe package member")
        files[name] = file
        total += file.stat().st_size
    if total > MAX_PACKAGE_BYTES or len(files) > MAX_RAW_FILES + len(SIDECARS):
        raise ValueError("package exceeds retention budget")
    return evidence, files


def build_package(root: Path, output: Path, *, selected: Path) -> dict[str, Any]:
    """Seal verified files into a new bounded package."""
    evidence, files = verified_files(root, selected=selected)
    with ZipFile(output, "x", compression=ZIP_STORED) as archive:
        for name, file in files.items():
            archive.write(file, name)
    if output.stat().st_size > MAX_PACKAGE_BYTES:
        raise ValueError("sealed package exceeds byte budget")
    return evidence


def restore_and_verify(package: Path, destination: Path, *, selected: Path) -> dict[str, Any]:
    """Rebuild independent raw inventory from a bounded exact readback."""
    if package.stat().st_size > MAX_PACKAGE_BYTES:
        raise ValueError("sealed package exceeds byte budget")
    destination.mkdir(parents=True, exist_ok=False)
    with ZipFile(package) as archive:
        members = archive.infolist()
        if len(members) > MAX_RAW_FILES + len(SIDECARS):
            raise ValueError("too many package members")
        names = {member.filename for member in members}
        if len(names) != len(members) or not set(SIDECARS) <= names:
            raise ValueError("missing or duplicate package member")
        if any(member.compress_type != ZIP_STORED or member.is_dir() for member in members):
            raise ValueError("unexpected package member encoding")
        if sum(member.file_size for member in members) > MAX_PACKAGE_BYTES:
            raise ValueError("expanded package exceeds byte budget")
        total = 0
        for member in members:
            relative = safe_relative(member.filename)
            if (
                member.filename not in SIDECARS
                and relative.parts[:1] != ("data",)
                and relative.parts[:2] != ("dist", "site_snapshots")
            ):
                raise ValueError("unexpected package member path")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("xb") as output:
                written = 0
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    written += len(chunk)
                    total += len(chunk)
                    if total > MAX_PACKAGE_BYTES or written > member.file_size:
                        raise ValueError("readback exceeds byte budget")
                    output.write(chunk)
                if written != member.file_size:
                    raise ValueError("readback member size mismatch")
    # Reuse the original-byte verifier without creating another full-size ZIP.
    evidence, files = verified_files(destination, selected=selected)
    if names != set(files):
        raise ValueError("restored package contains unexpected members")
    return evidence


def require_private_raw_dataset(api: HfApi, repo_id: str) -> DatasetInfo:
    """Do not treat the checkpoint dataset as a raw-content destination."""
    if not re.fullmatch(r"edithatogo/[A-Za-z0-9_.-]+", repo_id) or repo_id in {
        INDEX_DATASET,
        "edithatogo/fyi-archive-nz",
    }:
        raise ValueError("separate approved private NZ raw dataset required")
    info = api.dataset_info(repo_id)
    if info.id != repo_id or info.private is not True:
        raise ValueError("raw storage must be the approved private dataset")
    return info


def preserve(
    root: Path,
    *,
    selected: Path,
    repo_id: str,
    token: str,
    run_id: str,
    queue_digest: str,
    scope_digest: str,
) -> dict[str, Any]:
    """Store only in the explicitly configured private raw archive, then read back."""
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("invalid run ID")
    if not all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in (queue_digest, scope_digest)):
        raise ValueError("queue and scope digests required")
    api = HfApi(token=token)
    info = require_private_raw_dataset(api, repo_id)
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        package = temp / "batch.zip"
        evidence = build_package(root, package, selected=selected)
        digest = sha256_file(package)
        remote = f"nz-raw-batches/{queue_digest}/{run_id}/{digest}.zip"
        parent = info.sha
        if not isinstance(parent, str) or not re.fullmatch(r"[a-f0-9]{40}", parent):
            raise ValueError("immutable destination revision required")
        revision = parent
        if not api.file_exists(
            repo_id=repo_id, repo_type="dataset", filename=remote, revision=parent
        ):
            commit = api.upload_file(
                path_or_fileobj=package,
                path_in_repo=remote,
                repo_id=repo_id,
                repo_type="dataset",
                parent_commit=parent,
                commit_message="Retain verified NZ raw batch",
            )
            revision = commit.oid
        if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError("immutable upload revision required")
        current = api.dataset_info(repo_id, revision=revision)
        if current.id != repo_id or current.private is not True or current.sha != revision:
            raise ValueError("private readback revision mismatch")
        downloaded = Path(
            hf_hub_download(
                repo_id=repo_id,
                repo_type="dataset",
                filename=remote,
                revision=revision,
                token=token,
                local_dir=temp / "readback",
                force_download=True,
            )
        )
        readback = sha256_file(downloaded)
        if readback != digest or downloaded.stat().st_size != package.stat().st_size:
            raise ValueError("durable readback digest or size mismatch")
        if restore_and_verify(downloaded, temp / "restored", selected=selected) != evidence:
            raise ValueError("durable readback evidence differs")
        return {
            **evidence,
            "queue_sha256": queue_digest,
            "capture_scope_sha256": scope_digest,
            "durable_package_sha256": digest,
            "durable_readback_sha256": readback,
            "durable_storage_revision": revision,
            "publication": "private-retention-only",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--selected", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REPOSITORY") != "edithatogo/fyi-archive"
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("AUTONOMOUS_NZ_CAPTURE_ENABLED") != "true"
    ):
        raise SystemExit("approved hosted NZ raw retention required")
    # Scope and destination are owner-controlled; never reuse index evidence by default.
    scope_bytes = os.environ["NZ_CAPTURE_SCOPE_JSON"].encode()
    if hashlib.sha256(scope_bytes).hexdigest() != os.environ["NZ_CAPTURE_SCOPE_SHA256"]:
        raise SystemExit("capture scope changed before retention")
    scope = json.loads(scope_bytes)
    receipt = preserve(
        args.root,
        selected=args.selected,
        repo_id=scope["raw_repo_id"],
        token=os.environ["HF_TOKEN"],
        run_id=os.environ["GITHUB_RUN_ID"],
        queue_digest=os.environ["NZ_QUEUE_SHA256"],
        scope_digest=os.environ["NZ_CAPTURE_SCOPE_SHA256"],
    )
    args.output.write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
