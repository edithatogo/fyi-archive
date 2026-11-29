"""Acquire a queued request through the guarded Rust CLI."""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

from fyi_archive.offline_seed import (
    SourceEvidence,
    capture_offline_evidence,
    remaining_timeout,
    request_attachments,
    request_payload,
)
from fyi_archive.seed import CaptureError, SeedCaps, SeedRequest


def capture_rust_request(
    request: SeedRequest,
    data_dir: Path,
    dist_dir: Path,
    caps: SeedCaps,
    _extra_args: Sequence[str],
    *,
    cli: Path,
    base_url: str,
    derived_root: Path,
    rate_limit_name: str,
    minimum_interval: float,
) -> dict[str, Any]:
    """Build private source evidence and submit it to the existing seed importer."""
    try:
        request_id = str(request.request_id)
        if not re.fullmatch(r"[1-9][0-9]{0,18}", request_id) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", request.url_title
        ):
            raise ValueError("Rust capture requires a queued numeric ID and canonical slug")
        page_path = f"/request/{request.url_title}"
        page_url = f"{base_url}{page_path}"
        destination = derived_root / request_id
        pacing_db = data_dir / "_state" / "fyi-cli.db"
        if any(
            path.is_symlink() for root in (destination, pacing_db) for path in (root, *root.parents)
        ):
            raise ValueError("Rust seed paths must not contain symlinks")
        if destination.exists():
            raise FileExistsError("queued request already has a capture directory")
        pacing_db.parent.mkdir(parents=True, exist_ok=True)
        deadline = (
            time.monotonic() + caps.max_runtime_minutes * 60
            if caps.max_runtime_minutes is not None
            else None
        )
        evidence: list[SourceEvidence] = []
        remaining_bytes = caps.max_bytes
        with TemporaryDirectory(prefix=".rust-seed-", dir=pacing_db.parent) as scratch:

            def fetch(path: str, kind: str) -> SourceEvidence:
                nonlocal remaining_bytes
                if remaining_bytes is not None and remaining_bytes <= 0:
                    raise ValueError("seed byte cap exhausted")
                directory = Path(scratch) / str(len(evidence))
                directory.mkdir(mode=0o700)
                item = SourceEvidence(
                    kind,
                    directory / "raw",
                    directory / "result.json",
                    directory / "receipt.json",
                    directory / "capture.wacz",
                    directory / "link.json",
                )
                argv = [
                    str(cli),
                    "fetch-source-resource",
                    path,
                    "--kind",
                    kind,
                    "--base-url",
                    base_url,
                    "--raw-file",
                    str(item.raw),
                    "--result-file",
                    str(item.result),
                    "--receipt",
                    str(item.receipt),
                    "--wacz",
                    str(item.wacz),
                    "--archive-link",
                    str(item.link),
                    "--shared-rate-limit-db",
                    str(pacing_db),
                    "--rate-limit-name",
                    rate_limit_name,
                    "--minimum-interval-seconds",
                    str(minimum_interval),
                ]
                if remaining_bytes is not None:
                    argv.extend(("--max-response-bytes", str(remaining_bytes)))
                subprocess.run(  # noqa: S603 - operator-selected Rust CLI and fixed capture arguments
                    argv,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=remaining_timeout(deadline, 90),
                )
                if remaining_bytes is not None:
                    remaining_bytes -= sum(
                        file.stat().st_size
                        for file in (item.raw, item.result, item.receipt, item.wacz, item.link)
                    )
                    if remaining_bytes < 0:
                        raise ValueError("Rust evidence exceeds the seed byte cap")
                evidence.append(item)
                return item

            raw = fetch(f"{page_path}.json", "request-json").raw
            payload = request_payload(raw.read_bytes(), request)
            page = fetch(page_path, "request-page").raw.read_bytes()
            for locator in request_attachments(payload, page, page_url):
                fetch(urlsplit(locator).path, "attachment")
            return capture_offline_evidence(
                request,
                data_dir,
                dist_dir,
                caps,
                (),
                evidence=evidence,
                verifier=cli,
                derived_root=derived_root,
                expected_page_url=page_url,
                deadline=deadline,
            )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise CaptureError(
            request_id=request.request_id,
            command=["rust-source-capture"],
            returncode=1,
            stdout="",
            stderr="Rust source capture failed or exceeded its bounds",
        ) from error
