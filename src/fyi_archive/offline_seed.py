"""Import already acquired source evidence into the seed's local request store.

This explicitly selected adapter performs no acquisition and does not replace
the legacy capture command. The caller supplies the receipt verifier and all
evidence files. A private snapshot is verified before it is marked complete.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, override
from urllib.parse import quote, unquote, urljoin, urlsplit

from fyi_archive.seed import SAFE_REQUEST_ID, CaptureError, SeedCaps, SeedRequest

MAX_ATTACHMENT_COUNT = 100
MAX_EVIDENCE_FILE_BYTES = 32 * 1024 * 1024
ATTACHMENT_FIELDS = (
    "attachments",
    "incoming_message_attachments",
    "outgoing_message_attachments",
    "documents",
    "files",
)


@dataclass(frozen=True, slots=True)
class SourceEvidence:
    """Five files produced for one source response by fyi-cli."""

    kind: str
    raw: Path
    result: Path
    receipt: Path
    wacz: Path
    link: Path


def _safe_locator(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("attachment URL is missing")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("attachment URL must name an HTTP origin")
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value)
    ):
        raise ValueError("attachment URL is not safe to persist")
    path = parsed.path
    for _ in range(4):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    if (
        "%" in path
        or any(c.isspace() or ord(c) < 32 or c == "\\" for c in path)
        or ("/attachments/" in path.lower() and "--" in path)
    ):
        raise ValueError("attachment URL contains a signed or ambiguous path")
    return value


class _AttachmentLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: dict[str, None] = {}

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if "/attach/" in href and "/attach/html/" not in href:
                self.links.setdefault(href, None)
                if len(self.links) > MAX_ATTACHMENT_COUNT:
                    raise ValueError("request attachment inventory exceeds its limit")


def request_payload(raw: bytes, request: SeedRequest) -> dict[str, Any]:
    """Check captured JSON against the exact queued request identity."""
    payload = json.loads(raw)
    if (
        not isinstance(payload, dict)
        or str(payload.get("id")) != str(request.request_id)
        or payload.get("url_title") != request.url_title
    ):
        raise ValueError("request JSON does not match the seed queue")
    return payload


def request_attachments(
    payload: dict[str, Any], page: bytes, page_url: str
) -> dict[str, str | None]:
    """Select explicit attachment URLs on the captured public request."""
    declared = payload.get("attachments", [])
    if not isinstance(declared, list) or len(declared) > MAX_ATTACHMENT_COUNT:
        raise ValueError("invalid request attachment inventory")
    # Reject legacy inventory shapes this capture profile cannot account for.
    if any(payload.get(key) for key in ATTACHMENT_FIELDS[1:]):
        raise ValueError("unsupported request attachment inventory")
    remaining = [value for key, value in payload.items() if key != "attachments"]
    while remaining:
        value = remaining.pop()
        if isinstance(value, dict):
            if any(value.get(key) for key in ATTACHMENT_FIELDS):
                raise ValueError("unsupported nested request attachment inventory")
            remaining.extend(value.values())
        elif isinstance(value, list):
            remaining.extend(value)
    origin = urlsplit(page_url)
    response_paths = (origin.path + "/response/",)
    request_id = str(payload.get("id", ""))
    if (
        request_id.isascii()
        and request_id.isdecimal()
        and origin.path.startswith(f"/request/{request_id}-")
    ):
        response_paths += (f"/request/{request_id}/response/",)
    attachments: dict[str, str | None] = {}

    def collect(reference: object, content_type: object) -> None:
        if not isinstance(reference, str) or not reference.strip():
            raise ValueError("invalid request attachment")
        url = _safe_locator(urljoin(page_url, reference))
        target = urlsplit(url)
        on_request = (
            target.path.startswith(response_paths)
            and "/attach/" in target.path
            and "/attach/html/" not in target.path
        )
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc) or not (
            on_request or target.path.startswith("/attachments/")
        ):
            raise ValueError("attachment does not belong to the selected source request")
        if content_type is not None and not isinstance(content_type, str):
            raise ValueError("invalid attachment content type")
        attachments.setdefault(url, content_type)
        if len(attachments) > MAX_ATTACHMENT_COUNT:
            raise ValueError("request attachment inventory exceeds its limit")

    for item in declared:
        if not isinstance(item, dict):
            raise ValueError("invalid request attachment")
        collect(item.get("url"), item.get("content_type"))
    links = _AttachmentLinks()
    links.feed(page.decode("utf-8", errors="replace"))
    links.close()
    for href in links.links:
        collect(href, None)
    return attachments


def remaining_timeout(deadline: float | None, limit: float) -> float:
    """Bound one subprocess by the remaining seed runtime."""
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("seed runtime exhausted")
    return min(remaining, limit)


def _copy_regular(source: Path, destination: Path, limit: int) -> None:
    if any(path.is_symlink() for path in (source, *source.parents)) or not source.is_file():
        raise ValueError("source evidence must be a regular, non-symlink file")
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as reader, destination.open("xb") as writer:
        metadata = os.fstat(reader.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            raise ValueError("source evidence is not a bounded regular file")
        copied = 0
        while chunk := reader.read(1024 * 1024):
            copied += len(chunk)
            if copied > limit:
                raise ValueError("source evidence exceeds the offline handoff limit")
            writer.write(chunk)


def capture_offline_evidence(
    request: SeedRequest,
    data_dir: Path,
    _dist_dir: Path,
    caps: SeedCaps,
    extra_args: Sequence[str],
    *,
    evidence: Sequence[SourceEvidence],
    verifier: Path,
    derived_root: Path | None = None,
    expected_page_url: str | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Verify and stage a single request's offline evidence for ``run_seed``.

    The derived request is a projection: its raw JSON is retained unchanged in
    evidence and attachment WARC identifiers are placed in the sidecar consumed
    by the Rust process-event exporter. Existing handoffs are never replaced.
    """
    request_id = str(request.request_id)
    if request_id in {".", ".."} or SAFE_REQUEST_ID.fullmatch(request_id) is None:
        raise ValueError("request_id must be a filename-safe identifier")
    if extra_args:
        raise ValueError("offline evidence import does not accept source CLI arguments")
    if not evidence or [item.kind for item in evidence[:2]] != ["request-json", "request-page"]:
        raise ValueError("offline handoff requires request JSON and page evidence first")
    if any(item.kind != "attachment" for item in evidence[2:]):
        raise ValueError("offline handoff contains an unexpected source kind")

    root = derived_root if derived_root is not None else data_dir / "offline-seed"
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise ValueError("offline handoff path must not contain symlinks")
    root.mkdir(parents=True, exist_ok=True)
    destination = root / request_id
    destination.mkdir(mode=0o700)  # fail rather than replacing an earlier capture
    try:
        snapshot = destination / "evidence"
        snapshot.mkdir(mode=0o700)
        resources: list[tuple[SourceEvidence, dict[str, Any], dict[str, Any], Path]] = []
        total_bytes = 0
        for index, item in enumerate(evidence):
            copied = {}
            for label in ("raw", "result", "receipt", "wacz", "link"):
                extension = "wacz" if label == "wacz" else "raw" if label == "raw" else "json"
                target = snapshot / f"{index}-{label}.{extension}"
                limit = MAX_EVIDENCE_FILE_BYTES
                if caps.max_bytes is not None:
                    limit = min(limit, max(0, caps.max_bytes - total_bytes))
                _copy_regular(getattr(item, label), target, limit)
                copied[label] = target
                total_bytes += target.stat().st_size
            checked = subprocess.run(  # noqa: S603 - explicit local verifier and fixed arguments
                [
                    str(verifier),
                    "verify-acquisition-receipt",
                    str(copied["receipt"]),
                    "--raw-file",
                    str(copied["raw"]),
                    "--result-file",
                    str(copied["result"]),
                    "--wacz",
                    str(copied["wacz"]),
                    "--archive-link",
                    str(copied["link"]),
                ],
                capture_output=True,
                check=False,
                timeout=remaining_timeout(deadline, 30),
            )
            if checked.returncode:
                raise ValueError("source receipt and archive verification failed")
            receipt = json.loads(copied["receipt"].read_bytes())
            link = json.loads(copied["link"].read_bytes())
            result = json.loads(copied["result"].read_bytes())
            if not all(isinstance(value, dict) for value in (receipt, link, result)):
                raise ValueError("source evidence metadata must be JSON objects")
            responses = receipt.get("responses")
            if (
                receipt.get("status") != "succeeded"
                or receipt.get("request_bounds", {}).get("kind") != item.kind
                or not isinstance(responses, list)
                or len(responses) != 1
            ):
                raise ValueError("source receipt does not describe one successful response")
            response = responses[0]
            if not isinstance(response, dict) or response.get("status") != 200:
                raise ValueError("source receipt does not describe a complete HTTP response")
            if (
                result.get("status") != "succeeded"
                or result.get("kind") != item.kind
                or result.get("sha256") != response.get("sha256")
                or result.get("bytes") != response.get("bytes")
            ):
                raise ValueError("source result does not describe the verified response")
            resources.append((item, receipt, link, copied["raw"]))

        json_url = urlsplit(_safe_locator(resources[0][1]["responses"][0]["url"]))
        captured_page_url = _safe_locator(resources[1][1]["responses"][0]["url"])
        page_url = urlsplit(captured_page_url)
        if (
            (json_url.scheme, json_url.netloc) != (page_url.scheme, page_url.netloc)
            or json_url.path != page_url.path + ".json"
            or page_url.path.rsplit("/", 1)[-1] != quote(request.url_title, safe="")
            or (expected_page_url is not None and captured_page_url != expected_page_url)
        ):
            raise ValueError("request JSON and page do not describe the queued case")
        raw_request = request_payload(resources[0][3].read_bytes(), request)
        page = resources[1][3].read_bytes()
        expected_attachments = request_attachments(raw_request, page, captured_page_url)
        raw_request.pop("attachments", None)
        if len(expected_attachments) != len(resources[2:]):
            raise ValueError("request attachment inventory does not match source evidence")
        attachment_sidecar = []
        for (locator, content_type), (_, receipt, link, raw) in zip(
            expected_attachments.items(), resources[2:], strict=True
        ):
            if locator != receipt["responses"][0].get("url"):
                raise ValueError("attachment URL does not match its verified receipt")
            attachment_sidecar.append({
                "content_type": content_type,
                "size": raw.stat().st_size,
                "source_url": locator,
                "warc_record_id": link["record_id"],
            })
        derived_bytes = (json.dumps(raw_request, sort_keys=True) + "\n").encode("utf-8")
        sidecar_bytes = (json.dumps(attachment_sidecar, sort_keys=True) + "\n").encode("utf-8")
        metadata = {
            "source_evidence": True,
            "resources": [
                {"kind": item.kind, "warc_record_id": link["record_id"]}
                for item, _, link, _ in resources
            ],
        }
        metadata_bytes = (json.dumps(metadata, sort_keys=True) + "\n").encode("utf-8")
        total_bytes += len(derived_bytes) + len(sidecar_bytes) + len(page) + len(metadata_bytes)
        if caps.max_bytes is not None and total_bytes > caps.max_bytes:
            raise ValueError("offline evidence exceeds the seed byte cap")
        remaining_timeout(deadline, 30)
        derived = destination / "request.json"
        derived.write_bytes(derived_bytes)
        (destination / "attachments.json").write_bytes(sidecar_bytes)
        (destination / "page.html").write_bytes(page)
        (destination / "snapshot_meta.json").write_bytes(metadata_bytes)
        return {
            "derived_path": str(derived),
            "bytes_written": total_bytes,
            "source_response_bytes": sum(raw.stat().st_size for _, _, _, raw in resources),
        }
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        shutil.rmtree(destination)
        raise CaptureError(
            request_id=request.request_id,
            command=["offline-evidence-import"],
            returncode=1,
            stdout="",
            stderr="offline evidence import failed verification or validation",
        ) from error
