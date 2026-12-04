import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import mirror_nz_index_evidence as mirror


def artifact_payload(digest: str) -> dict[str, Any]:
    return {
        "total_count": 1,
        "artifacts": [
            {
                "id": 123,
                "name": "nz-historical-source-index-456",
                "expired": False,
                "size_in_bytes": 7,
                "digest": f"sha256:{digest}",
            }
        ],
    }


def test_selects_exact_unexpired_artifact_and_validates_digest() -> None:
    digest = "a" * 64
    payload = artifact_payload(digest)
    assert mirror.select_artifact(payload, "456") == (123, 7, digest)
    payload["artifacts"][0]["expired"] = True
    with pytest.raises(ValueError, match="unexpired"):
        mirror.select_artifact(payload, "456")
    payload["artifacts"][0]["expired"] = False
    payload["artifacts"][0]["digest"] = "sha256:invalid"
    with pytest.raises(ValueError, match="SHA-256"):
        mirror.select_artifact(payload, "456")
    with pytest.raises(ValueError, match="numeric"):
        mirror.select_artifact(payload, "../456")


def test_transfer_checks_private_destination_and_remote_bytes(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source.zip"
    source.write_bytes(b"fixture")
    digest = hashlib.sha256(b"fixture").hexdigest()
    uploaded = {}

    class FakeApi:
        def __init__(self, token):
            pass

        def dataset_info(self, dataset):
            return SimpleNamespace(id=dataset, private=True)

        def file_exists(self, **kwargs):
            return False

        def upload_file(self, **kwargs):
            uploaded.update(kwargs)

    monkeypatch.setattr(mirror, "HfApi", FakeApi)
    monkeypatch.setattr(mirror, "hf_hub_download", lambda **kwargs: str(source))
    remote = mirror.mirror(source, "456", 7, digest, "fictional-token", tmp_path)
    assert remote == f"nz-source-index/456/{digest}.zip"
    assert uploaded["repo_id"] == mirror.DATASET
    assert uploaded["path_in_repo"] == remote
    assert uploaded["path_or_fileobj"] == str(source)

    queue_path = mirror.mirror(
        source, "456", 7, digest, "fictional-token", tmp_path, namespace="nz-backfill-queue"
    )
    assert queue_path == f"nz-backfill-queue/456/{digest}.zip"
    assert uploaded["path_in_repo"] == queue_path

    monkeypatch.setattr(
        FakeApi, "dataset_info", lambda self, dataset: SimpleNamespace(id=dataset, private=False)
    )
    with pytest.raises(ValueError, match="private dataset"):
        mirror.mirror(source, "456", 7, digest, "fictional-token", tmp_path)


def test_transfer_rejects_source_and_readback_corruption(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source.zip"
    source.write_bytes(b"fixture")
    digest = hashlib.sha256(b"fixture").hexdigest()
    with pytest.raises(ValueError, match="mismatch"):
        mirror.mirror(source, "456", 7, "a" * 64, "fictional-token", tmp_path)

    class FakeApi:
        def __init__(self, token):
            pass

        def dataset_info(self, dataset):
            return SimpleNamespace(id=dataset, private=True)

        def file_exists(self, **kwargs):
            return True

    corrupted = tmp_path / "remote.zip"
    corrupted.write_bytes(b"changed")
    monkeypatch.setattr(mirror, "HfApi", FakeApi)
    monkeypatch.setattr(mirror, "hf_hub_download", lambda **kwargs: str(corrupted))
    with pytest.raises(ValueError, match="mismatch"):
        mirror.mirror(source, "456", 7, digest, "fictional-token", tmp_path)


def test_entrypoint_transfers_only_selected_artifact_in_hosted_runner(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import json
    import sys

    content = b"fixture"
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(sys, "argv", ["mirror_nz_index_evidence.py", "456"])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", mirror.REPOSITORY)
    monkeypatch.setenv("GH_TOKEN", "fictional-gh-token")
    monkeypatch.setenv("HF_TOKEN", "fictional-hf-token")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if "stdout" in kwargs:
            kwargs["stdout"].write(content)
            return SimpleNamespace()
        return SimpleNamespace(stdout=json.dumps(artifact_payload(digest)))

    def fake_mirror(artifact, run_id, size, expected_digest, token, temp):
        assert artifact.read_bytes() == content
        assert (run_id, size, expected_digest) == ("456", 7, digest)
        return "verified.zip"

    monkeypatch.setattr(mirror.subprocess, "run", fake_run)
    monkeypatch.setattr(mirror, "mirror", fake_mirror)
    mirror.main()
    assert calls[1][-1].endswith("/artifacts/123/zip")
    assert "verified.zip" in capsys.readouterr().out


def test_entrypoint_rejects_non_runner_before_opening_any_file(tmp_path: Path, monkeypatch) -> None:
    import sys

    monkeypatch.setattr(sys, "argv", ["mirror_nz_index_evidence.py", "456"])
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(SystemExit, match="GitHub Actions"):
        mirror.main()


def test_receive_queue_reads_only_exact_private_revision(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "queue.zip"
    source.write_bytes(b"fixture")
    digest = hashlib.sha256(b"fixture").hexdigest()
    revision = "a" * 40
    observed = {}

    class FakeApi:
        def __init__(self, token):
            pass

        def dataset_info(self, dataset, revision):
            return SimpleNamespace(id=dataset, private=True, sha=revision)

    def download(**kwargs):
        observed.update(kwargs)
        return str(source)

    monkeypatch.setattr(mirror, "HfApi", FakeApi)
    monkeypatch.setattr(mirror, "hf_hub_download", download)
    assert mirror.receive_queue(
        "456", digest, revision, "fictional-token", tmp_path
    ) == source
    assert observed["revision"] == revision
    assert observed["filename"] == f"nz-backfill-queue/456/{digest}.zip"
    monkeypatch.setattr(
        FakeApi,
        "dataset_info",
        lambda self, dataset, revision: SimpleNamespace(id=dataset, private=False, sha=revision),
    )
    with pytest.raises(ValueError, match="private dataset"):
        mirror.receive_queue("456", digest, revision, "fictional-token", tmp_path)
    with pytest.raises(ValueError, match="immutable"):
        mirror.receive_queue("456", digest, "main", "fictional-token", tmp_path)
