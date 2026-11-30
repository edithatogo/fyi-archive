"""Tests for historical seed orchestration."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.utils import strip_ansi
from typer.testing import CliRunner

from fyi_archive.cli import app
from fyi_archive.seed import (
    MAX_QUEUE_LINE_BYTES,
    CaptureError,
    SeedCaps,
    SeedRequest,
    capture_with_fyi_cli,
    capture_with_retry,
    load_ledger,
    requests_from_id_range,
    requests_from_jsonl,
    run_seed,
    synthetic_requests,
)


def test_run_seed_dry_run_writes_ledger_and_derived_records(tmp_path: Path) -> None:
    ledger = tmp_path / "data/_state/ledger.jsonl"
    derived = tmp_path / "data/derived/requests"
    requests = [SeedRequest(request_id=1, url_title="one")]

    summary = run_seed(
        requests=requests,
        ledger_path=ledger,
        data_dir=tmp_path / "data",
        derived_dir=derived,
        caps=SeedCaps(max_requests=10),
        dry_run=True,
        date_from="2026-01-01",
        date_to="2026-01-31",
    )

    assert summary["processed"] == 1
    assert summary["date_from"] == "2026-01-01"
    assert load_ledger(ledger) == {1}
    assert json.loads((derived / "1.json").read_text(encoding="utf-8"))["url_title"] == "one"


def test_run_seed_resumes_completed_requests(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text('{"request_id": 1, "status": "completed"}\n', encoding="utf-8")

    summary = run_seed(
        requests=[SeedRequest(1, "one"), SeedRequest(2, "two")],
        ledger_path=ledger,
        data_dir=tmp_path / "data",
        derived_dir=tmp_path / "derived",
        caps=SeedCaps(max_requests=10),
        dry_run=True,
    )

    assert summary["processed"] == 1
    assert summary["skipped"] == 1
    assert load_ledger(ledger) == {1, 2}


def test_run_seed_stops_at_max_requests(tmp_path: Path) -> None:
    summary = run_seed(
        requests=[SeedRequest(1, "one"), SeedRequest(2, "two")],
        ledger_path=tmp_path / "ledger.jsonl",
        data_dir=tmp_path / "data",
        derived_dir=tmp_path / "derived",
        caps=SeedCaps(max_requests=1),
        dry_run=True,
    )

    assert summary["processed"] == 1
    assert summary["stop_reason"] == "max_requests"


def test_seed_does_not_start_capture_when_queue_read_uses_remaining_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    monkeypatch.setattr("fyi_archive.seed.time.monotonic", lambda: clock[0])

    def slow_queue() -> Iterator[SeedRequest]:
        clock[0] = 65
        yield SeedRequest(42, "fictional")

    def reject_capture(*_args: object) -> dict[str, str]:
        pytest.fail("seed started a capture after its runtime expired")

    ledger = tmp_path / "ledger.jsonl"
    summary = run_seed(
        requests=slow_queue(),
        ledger_path=ledger,
        data_dir=tmp_path,
        derived_dir=tmp_path / "derived",
        caps=SeedCaps(max_runtime_minutes=1),
        dry_run=False,
        capture=reject_capture,
    )
    assert summary["stop_reason"] == "max_runtime_minutes"
    assert summary["processed"] == 0
    assert not ledger.exists()


def test_requests_from_jsonl_streams_discovered_rows_in_source_order(
    tmp_path: Path, monkeypatch
) -> None:
    requests_path = tmp_path / "requests.jsonl"
    requests_path.write_text(
        "\n".join(
            [
                "",
                '{"request_id": "z-last", "url_title": "z-last", "title": "Title", "authority": "agency"}',
                '{"request_id": 2, "url_title": "request-2"}',
                '{"request_id": "a-first", "url_title": "a-first"}',
            ],
        ),
        encoding="utf-8",
    )
    source_lines = requests_path.read_text(encoding="utf-8").splitlines(True)

    class IteratorOnlyHandle:
        def __init__(self, lines: list[str]) -> None:
            self._lines = iter(lines)

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def readline(self, limit: int = -1) -> str:
            line = next(self._lines, "")
            assert 0 < limit <= 1_048_577
            return line[:limit]

    monkeypatch.setattr(
        Path,
        "open",
        lambda *_args, **_kwargs: IteratorOnlyHandle(source_lines),
    )

    rows = list(requests_from_jsonl(requests_path))

    assert rows == [
        SeedRequest("z-last", "z-last", "Title", "agency"),
        SeedRequest(2, "request-2"),
        SeedRequest("a-first", "a-first"),
    ]


def test_requests_from_jsonl_preserves_slug_request_reference(tmp_path: Path) -> None:
    requests_path = tmp_path / "slug.jsonl"
    slug = "solicitud_de_" + "inform" + "acion_sobre_r"
    requests_path.write_text(
        json.dumps({"request_id": slug, "url_title": slug}) + "\n",
        encoding="utf-8",
    )
    assert list(requests_from_jsonl(requests_path)) == [SeedRequest(slug, slug)]


def test_canonical_seed_queue_rejects_synthetic_slug(tmp_path: Path) -> None:
    path = tmp_path / "requests.jsonl"
    path.write_text('{"request_id": 42}\n', encoding="utf-8")
    assert next(requests_from_jsonl(path)) == SeedRequest(42, "request-42")
    with pytest.raises(ValueError, match="must declare a canonical url_title"):
        next(requests_from_jsonl(path, require_slug=True))


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--instance", "au-rtk"], "requires an NZ request queue and serial capture"),
        (["--concurrency", "2"], "requires an NZ request queue and serial capture"),
        (["--min-interval", "nan"], "must be finite and non-negative"),
        (["--max-runtime-minutes", "0"], "must be finite and positive"),
        (["--rust-cli", "relative-client"], "must be an absolute executable file"),
    ],
)
def test_rust_seed_rejects_an_unsupported_configuration(
    tmp_path: Path, options: list[str], message: str
) -> None:
    queue = tmp_path / "queue.jsonl"
    executable = tmp_path / "rust-cli"
    executable.touch(mode=0o700)
    result = CliRunner().invoke(
        app, ["seed", "run", "--requests-file", str(queue), "--rust-cli", str(executable), *options]
    )
    assert result.exit_code == 2
    assert message in " ".join(result.output.split())


def test_requests_from_jsonl_is_demand_driven(tmp_path: Path) -> None:
    requests_path = tmp_path / "requests.jsonl"
    requests_path.write_text(
        '{"request_id": 1}\n{"request_id": 2}\nnot-json\n',
        encoding="utf-8",
    )

    requests = requests_from_jsonl(requests_path)

    assert next(requests) == SeedRequest(1, "request-1")
    assert next(requests) == SeedRequest(2, "request-2")


def test_requests_from_jsonl_rejects_oversized_records(tmp_path: Path) -> None:
    requests_path = tmp_path / "requests.jsonl"
    requests_path.write_text("x" * (MAX_QUEUE_LINE_BYTES + 1), encoding="utf-8")

    with pytest.raises(ValueError, match=r"line 1 exceeds 1048576 bytes"):
        next(requests_from_jsonl(requests_path))


def test_run_seed_stops_queue_consumption_at_request_cap(tmp_path: Path) -> None:
    requests_path = tmp_path / "requests.jsonl"
    requests_path.write_text(
        '{"request_id": 1}\n{"request_id": 2}\nnot-json\n',
        encoding="utf-8",
    )

    summary = run_seed(
        requests=requests_from_jsonl(requests_path),
        ledger_path=tmp_path / "ledger.jsonl",
        data_dir=tmp_path / "data",
        derived_dir=tmp_path / "derived",
        caps=SeedCaps(max_requests=2),
        dry_run=True,
    )

    assert summary["processed"] == 2
    assert summary["stop_reason"] == "max_requests"


@pytest.mark.parametrize("request_id", ["../escape", "sub/path", ".", ".."])
def test_dry_run_capture_rejects_unsafe_request_id(tmp_path: Path, request_id: str) -> None:
    with pytest.raises(ValueError, match="filename-safe"):
        run_seed(
            requests=[SeedRequest(request_id, request_id)],
            ledger_path=tmp_path / "ledger.jsonl",
            data_dir=tmp_path / "data",
            derived_dir=tmp_path / "derived",
            caps=SeedCaps(max_requests=1),
            dry_run=True,
        )

    assert not (tmp_path / "escape.json").exists()


def test_requests_from_id_range_builds_fallback_queue() -> None:
    rows = requests_from_id_range(20000, 20002)

    assert rows == [
        SeedRequest(20000, "request-20000"),
        SeedRequest(20001, "request-20001"),
        SeedRequest(20002, "request-20002"),
    ]


def test_synthetic_requests_requires_positive_explicit_count() -> None:
    assert synthetic_requests(None) == [SeedRequest(1, "dry-run-request-1")]
    assert [row.request_id for row in synthetic_requests(2)] == [1, 2]
    for count in (0, -1):
        with pytest.raises(ValueError, match="must be positive"):
            synthetic_requests(count)


@pytest.mark.parametrize("count", ["0", "-1"])
def test_seed_cli_rejects_non_positive_max_requests(count: str) -> None:
    result = CliRunner().invoke(app, ["seed", "run", "--dry-run", "--max-requests", count])

    assert result.exit_code != 0
    assert "must be positive" in strip_ansi(result.output)


def test_capture_with_fyi_cli_builds_current_capture_command(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def fake_popen(command, **kwargs):  # noqa: ANN001, ANN202
        calls.append((command, kwargs))
        return SimpleNamespace(
            pid=123,
            returncode=0,
            communicate=lambda timeout=None: ('{"derived_path": "derived/20000"}', ""),
        )

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    summary = capture_with_fyi_cli(
        SeedRequest(20000, "request-20000"),
        tmp_path / "data",
        tmp_path / "dist",
        SeedCaps(max_bytes=100, max_runtime_minutes=2, max_disk_gb=1),
        ("--base-url", "https://fyi.example"),
    )

    command, kwargs = calls[0]
    assert command[1:5] == ["-m", "fyi_system.cli", "capture", "20000"]
    assert "--data-dir" in command
    assert "--dist-dir" in command
    assert "--max-bytes" in command
    assert "--max-runtime-minutes" in command
    assert "--max-disk-gb" in command
    assert "--base-url" in command
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.PIPE
    assert kwargs["text"] is True
    assert summary == {"derived_path": "derived/20000"}


def test_capture_with_fyi_cli_converts_subprocess_timeout_to_capture_error(
    tmp_path: Path, monkeypatch
) -> None:
    calls = 0

    def communicate(*, timeout: float | None = None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise subprocess.TimeoutExpired([], timeout or 1.0, stderr="hung")
        return "", ""

    process = SimpleNamespace(
        pid=123,
        returncode=None,
        communicate=communicate,
        kill=lambda: None,
    )
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)
    with pytest.raises(CaptureError) as raised:
        capture_with_fyi_cli(
            SeedRequest(20000, "request-20000"),
            tmp_path / "data",
            tmp_path / "dist",
            SeedCaps(max_runtime_minutes=1),
            (),
        )
    assert raised.value.returncode == 124
    assert "hung" in raised.value.stderr


def test_capture_retry_does_not_repeat_parent_timeout(tmp_path: Path, monkeypatch) -> None:
    calls = 0

    def timed_out(*args, **kwargs):  # noqa: ANN002, ANN003
        nonlocal calls
        calls += 1
        raise CaptureError(
            request_id="request",
            command=[],
            returncode=124,
            stdout="",
            stderr="timed out",
        )

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", timed_out)
    with pytest.raises(CaptureError, match="exit 124"):
        capture_with_retry(
            SeedRequest(20000, "request-20000"),
            tmp_path / "data",
            tmp_path / "dist",
            SeedCaps(max_runtime_minutes=1),
            (),
            retry_attempts=3,
        )
    assert calls == 1


def test_run_seed_non_dry_run_records_capture_summary(tmp_path: Path, monkeypatch) -> None:
    derived_path = tmp_path / "data" / "raw" / "requests" / "agency" / "20000"
    derived_path.mkdir(parents=True)
    (derived_path / "request.json").write_text("{}", encoding="utf-8")

    def fake_capture(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        return {"derived_path": derived_path.as_posix()}

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", fake_capture)

    summary = run_seed(
        requests=[SeedRequest(20000, "request-20000")],
        ledger_path=tmp_path / "ledger.jsonl",
        data_dir=tmp_path / "data",
        derived_dir=tmp_path / "unused",
        dist_dir=tmp_path / "dist",
        caps=SeedCaps(max_requests=1),
        dry_run=False,
    )

    assert summary["processed"] == 1
    assert load_ledger(tmp_path / "ledger.jsonl") == {20000}


def test_run_seed_enforces_interval_between_live_captures(tmp_path: Path, monkeypatch) -> None:
    captured = []
    sleeps = []

    def fake_capture(request, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        captured.append(request.request_id)
        return {"derived_path": str(tmp_path / f"derived-{request.request_id}")}

    clock = iter([0.0, 0.0, 1.0, 1.0, 2.0])
    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", fake_capture)
    monkeypatch.setattr("fyi_archive.seed.time.monotonic", lambda: next(clock))
    monkeypatch.setattr("fyi_archive.seed.time.sleep", sleeps.append)

    summary = run_seed(
        requests=[SeedRequest(1, "one"), SeedRequest(2, "two")],
        ledger_path=tmp_path / "ledger.jsonl",
        data_dir=tmp_path / "data",
        derived_dir=tmp_path / "derived",
        caps=SeedCaps(max_requests=2),
        dry_run=False,
        min_interval_seconds=30,
    )

    assert summary["processed"] == 2
    assert captured == [1, 2]
    assert sleeps == [29.0]


def test_run_seed_can_continue_after_capture_failure(tmp_path: Path, monkeypatch) -> None:
    def fake_capture(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise CaptureError(
            request_id=20000,
            command=["fyi", "capture", "20000"],
            returncode=1,
            stdout="out",
            stderr="err",
        )

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", fake_capture)

    summary = run_seed(
        requests=[SeedRequest(20000, "request-20000")],
        ledger_path=tmp_path / "ledger.jsonl",
        data_dir=tmp_path / "data",
        derived_dir=tmp_path / "unused",
        dist_dir=tmp_path / "dist",
        caps=SeedCaps(max_requests=1),
        dry_run=False,
        continue_on_error=True,
    )

    ledger = [
        json.loads(line)
        for line in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert summary["processed"] == 0
    assert summary["failed"] == 1
    assert ledger[0]["status"] == "failed"
    assert ledger[0]["stderr_tail"] == "err"


def test_capture_with_retry_recovers_from_transient_timeout(tmp_path: Path, monkeypatch) -> None:
    attempts = {"count": 0}

    def fake_capture(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise CaptureError(
                request_id=20000,
                command=["fyi", "capture", "20000"],
                returncode=1,
                stdout="",
                stderr="httpx.ReadTimeout: The read operation timed out",
            )
        return {"derived_path": (tmp_path / "derived" / "20000").as_posix()}

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", fake_capture)
    monkeypatch.setattr("fyi_archive.seed.time.sleep", lambda _seconds: None)

    summary = capture_with_retry(
        SeedRequest(20000, "request-20000"),
        tmp_path / "data",
        tmp_path / "dist",
        SeedCaps(max_requests=1),
        (),
        retry_attempts=2,
        retry_backoff_seconds=0,
    )

    assert attempts["count"] == 2
    assert summary == {"derived_path": (tmp_path / "derived" / "20000").as_posix()}


def test_capture_with_retry_does_not_retry_non_transient_failure(
    tmp_path: Path, monkeypatch
) -> None:
    attempts = {"count": 0}

    def fake_capture(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        attempts["count"] += 1
        raise CaptureError(
            request_id=20000,
            command=["fyi", "capture", "20000"],
            returncode=1,
            stdout="",
            stderr="permission denied",
        )

    monkeypatch.setattr("fyi_archive.seed.capture_with_fyi_cli", fake_capture)
    monkeypatch.setattr("fyi_archive.seed.time.sleep", lambda _seconds: None)

    with pytest.raises(CaptureError):
        capture_with_retry(
            SeedRequest(20000, "request-20000"),
            tmp_path / "data",
            tmp_path / "dist",
            SeedCaps(max_requests=1),
            (),
            retry_attempts=3,
            retry_backoff_seconds=0,
        )

    assert attempts["count"] == 1


def test_seed_cli_dry_run(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "seed",
            "run",
            "--dry-run",
            "--max-requests",
            "2",
            "--ledger-path",
            str(tmp_path / "ledger.jsonl"),
            "--data-dir",
            str(tmp_path / "data"),
            "--derived-dir",
            str(tmp_path / "derived"),
        ],
    )

    assert result.exit_code == 0
    assert '"processed": 2' in result.stdout
