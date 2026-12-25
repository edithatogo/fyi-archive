"""Mirror a verified GitHub index artifact to the private NZ evidence dataset."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal

from huggingface_hub import HfApi, hf_hub_download

REPOSITORY = "edithatogo/fyi-archive"
DATASET = "edithatogo/fyi-archive-nz-private-evidence"


def sha256_file(path: Path) -> str:
    """Return the SHA-256 of a file without loading it into memory."""
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def select_artifact(payload: dict[str, Any], run_id: str) -> tuple[int, int, str]:
    """Select the exact unexpired artifact and its GitHub-provided digest."""
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("source run ID must be numeric")
    if payload.get("total_count", 0) > 100:
        raise ValueError("too many artifacts to select safely")
    wanted = f"nz-historical-source-index-{run_id}"
    matches = [item for item in payload["artifacts"] if item.get("name") == wanted]
    if len(matches) != 1 or matches[0].get("expired") is not False:
        raise ValueError("expected exactly one unexpired NZ source-index artifact")
    artifact = matches[0]
    digest = artifact.get("digest", "")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("artifact has no valid GitHub SHA-256")
    artifact_id = artifact.get("id")
    size = artifact.get("size_in_bytes")
    if (
        not isinstance(artifact_id, int)
        or artifact_id <= 0
        or not isinstance(size, int)
        or size <= 0
    ):
        raise ValueError("invalid artifact identity or size")
    return artifact_id, size, digest.removeprefix("sha256:")


def verify_file(path: Path, size: int, digest: str) -> None:
    """Fail closed unless the file matches the expected source artifact."""
    if path.stat().st_size != size or sha256_file(path) != digest:
        raise ValueError("artifact size or SHA-256 mismatch")


def mirror(
    artifact: Path,
    run_id: str,
    size: int,
    digest: str,
    token: str,
    temp: Path,
    *,
    namespace: Literal["nz-source-index", "nz-backfill-queue"] = "nz-source-index",
) -> str:
    """Copy to the private dataset and read back exact remote bytes."""
    if namespace not in {"nz-source-index", "nz-backfill-queue"}:
        raise ValueError("unknown NZ evidence namespace")
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("source run ID must be numeric")
    verify_file(artifact, size, digest)
    api = HfApi(token=token)
    info = api.dataset_info(DATASET)
    if info.id != DATASET or info.private is not True:
        raise ValueError("destination must be the expected private dataset")
    remote_path = f"{namespace}/{run_id}/{digest}.zip"
    if not api.file_exists(repo_id=DATASET, repo_type="dataset", filename=remote_path):
        api.upload_file(
            path_or_fileobj=str(artifact),
            path_in_repo=remote_path,
            repo_id=DATASET,
            repo_type="dataset",
            commit_message=f"Preserve NZ evidence from run {run_id}",
        )
    downloaded = hf_hub_download(
        repo_id=DATASET,
        repo_type="dataset",
        filename=remote_path,
        token=token,
        local_dir=temp / "readback",
        force_download=True,
    )
    verify_file(Path(downloaded), size, digest)
    return remote_path


def receive_queue(run_id: str, digest: str, revision: str, token: str, temp: Path) -> Path:
    """Read a sealed queue from the existing private dataset at an exact revision."""
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("source run ID must be numeric")
    if not re.fullmatch(r"[a-f0-9]{40}", revision) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("immutable revision and digest required")
    api = HfApi(token=token)
    info = api.dataset_info(DATASET, revision=revision)
    if info.id != DATASET or info.private is not True or info.sha != revision:
        raise ValueError("source must be the expected private dataset revision")
    remote_path = f"nz-backfill-queue/{run_id}/{digest}.zip"
    downloaded = Path(
        hf_hub_download(
            repo_id=DATASET,
            repo_type="dataset",
            filename=remote_path,
            revision=revision,
            token=token,
            local_dir=temp,
            force_download=True,
        )
    )
    if sha256_file(downloaded) != digest:
        raise ValueError("queue package SHA-256 mismatch")
    return downloaded


def main() -> None:
    """Run only inside the GitHub-hosted transfer job."""
    if len(sys.argv) != 2 or not re.fullmatch(r"[0-9]+", sys.argv[1]):
        raise SystemExit("usage: mirror_nz_index_evidence.py SOURCE_RUN_ID")
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
    ):
        raise SystemExit("transfer must run in the expected GitHub Actions repository")
    if not os.environ.get("GH_TOKEN") or not os.environ.get("HF_TOKEN"):
        raise SystemExit("GitHub and Hugging Face tokens are required")
    run_id = sys.argv[1]
    endpoint = f"repos/{REPOSITORY}/actions/runs/{run_id}/artifacts?per_page=100"
    result = subprocess.run(["gh", "api", endpoint], check=True, capture_output=True, text=True)
    artifact_id, size, digest = select_artifact(json.loads(result.stdout), run_id)
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temp_dir:
        temp = Path(temp_dir)
        artifact = temp / "source-index.zip"
        with artifact.open("wb") as output:
            subprocess.run(
                ["gh", "api", f"repos/{REPOSITORY}/actions/artifacts/{artifact_id}/zip"],
                check=True,
                stdout=output,
            )
        remote_path = mirror(artifact, run_id, size, digest, os.environ["HF_TOKEN"], temp)
    print(f"Verified private dataset {DATASET}/{remote_path}; bytes={size}; sha256={digest}")


if __name__ == "__main__":
    main()
