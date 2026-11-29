"""Historical seed CLI."""

from __future__ import annotations

import json
import math
import os
from functools import partial
from pathlib import Path
from typing import Annotated

import typer

from fyi_archive.instances import DEFAULT_INSTANCE_ID, resolve_instance
from fyi_archive.rust_seed import capture_rust_request
from fyi_archive.seed import (
    SeedCaps,
    SeedRequest,
    requests_from_id_range,
    requests_from_jsonl,
    run_seed,
    synthetic_requests,
)

app = typer.Typer(name="seed", help="Run a capped, resumable historical seed.")


@app.command()
def run(
    requests_file: Annotated[
        Path | None,
        typer.Option(help="JSONL request queue from fyi-cli."),
    ] = None,
    ledger_path: Annotated[Path, typer.Option()] = Path("data/_state/ledger.jsonl"),
    data_dir: Annotated[Path, typer.Option()] = Path("data"),
    dist_dir: Annotated[Path, typer.Option()] = Path("dist"),
    derived_dir: Annotated[Path, typer.Option()] = Path("data/derived/requests"),
    date_from: Annotated[str | None, typer.Option()] = None,
    date_to: Annotated[str | None, typer.Option()] = None,
    id_from: Annotated[
        int | None, typer.Option(help="First FYI request ID for fallback queueing.")
    ] = None,
    id_to: Annotated[
        int | None, typer.Option(help="Last FYI request ID for fallback queueing.")
    ] = None,
    request_ref: Annotated[
        str | None, typer.Option(help="One explicit fyi-cli request reference (ID or slug).")
    ] = None,
    allow_undiscovered: Annotated[
        bool,
        typer.Option(help="Allow capture from request IDs when discovery metadata is unavailable."),
    ] = False,
    max_requests: Annotated[int | None, typer.Option()] = None,
    max_bytes: Annotated[int | None, typer.Option()] = None,
    max_runtime_minutes: Annotated[float | None, typer.Option()] = None,
    max_disk_gb: Annotated[float | None, typer.Option()] = None,
    dry_run: Annotated[bool, typer.Option()] = False,
    continue_on_error: Annotated[
        bool,
        typer.Option(help="Record per-request capture failures and continue."),
    ] = False,
    instance: Annotated[
        str,
        typer.Option(
            help="Archive instance id (nz-fyi, au-rtk, …).",
            envvar="FYI_ARCHIVE_INSTANCE",
        ),
    ] = DEFAULT_INSTANCE_ID,
    base_url: Annotated[
        str | None,
        typer.Option(
            help="Override Alaveteli base URL for fyi-cli capture.",
            envvar="FYI_ARCHIVE_BASE_URL",
        ),
    ] = None,
    min_interval: Annotated[
        float,
        typer.Option(
            help="Minimum seconds between requests to the same host.",
            envvar="FYI_ARCHIVE_MIN_INTERVAL",
        ),
    ] = 2.0,
    concurrency: Annotated[
        int,
        typer.Option(
            help="Max concurrent in-flight requests to the site.",
            envvar="FYI_ARCHIVE_CONCURRENCY",
        ),
    ] = 1,
    rust_cli: Annotated[
        Path | None,
        typer.Option(help="Absolute path to the Rust fyi-cli for an NZ shadow capture."),
    ] = None,
) -> None:
    """Run historical seed orchestration."""
    if concurrency < 1:
        raise typer.BadParameter("--concurrency must be positive")
    if max_requests is not None and max_requests < 1:
        raise typer.BadParameter("--max-requests must be positive")
    if request_ref is not None and requests_file is not None:
        raise typer.BadParameter("use either --request-ref or --requests-file, not both")
    if request_ref is not None:
        requests = [SeedRequest(request_id=request_ref, url_title=request_ref)]
    elif requests_file is not None:
        requests = requests_from_jsonl(requests_file, require_slug=rust_cli is not None)
    elif allow_undiscovered and id_from is not None and id_to is not None:
        requests = requests_from_id_range(id_from, id_to)
    elif dry_run:
        requests = synthetic_requests(max_requests)
    else:
        msg = (
            "Non-dry-run seed requires --requests-file, or "
            "--id-from/--id-to with --allow-undiscovered."
        )
        raise typer.BadParameter(msg)

    try:
        archive_instance = resolve_instance(instance_id=instance, base_url=base_url)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error

    fyi_cli_args = [
        "--base-url",
        archive_instance.capture_base_url(),
    ]
    capture = None
    if rust_cli is not None:
        if archive_instance.id != "nz-fyi" or dry_run or requests_file is None or concurrency != 1:
            raise typer.BadParameter("--rust-cli requires an NZ request queue and serial capture")
        if not rust_cli.is_absolute() or not rust_cli.is_file() or not os.access(rust_cli, os.X_OK):
            raise typer.BadParameter("--rust-cli must be an absolute executable file")
        if not math.isfinite(min_interval) or min_interval < 0:
            raise typer.BadParameter("--min-interval must be finite and non-negative")
        if max_runtime_minutes is not None and (
            not math.isfinite(max_runtime_minutes) or max_runtime_minutes <= 0
        ):
            raise typer.BadParameter("--max-runtime-minutes must be finite and positive")
        capture = partial(
            capture_rust_request,
            cli=rust_cli,
            base_url=archive_instance.capture_base_url(),
            derived_root=derived_dir,
            rate_limit_name=archive_instance.rate_limit_name,
            minimum_interval=min_interval,
        )
        fyi_cli_args = []

    summary = run_seed(
        requests=requests,
        ledger_path=ledger_path,
        data_dir=data_dir,
        derived_dir=derived_dir,
        caps=SeedCaps(
            max_requests=max_requests,
            max_bytes=max_bytes,
            max_runtime_minutes=max_runtime_minutes,
            max_disk_gb=max_disk_gb,
        ),
        dry_run=dry_run,
        dist_dir=dist_dir,
        date_from=date_from,
        date_to=date_to,
        fyi_cli_args=fyi_cli_args,
        min_interval_seconds=min_interval if capture is None else 0.0,
        continue_on_error=continue_on_error,
        capture=capture,
    )
    summary["instance_id"] = archive_instance.id
    summary["base_url"] = archive_instance.capture_base_url()
    summary["rate_limit_name"] = archive_instance.rate_limit_name
    typer.echo(json.dumps(summary, indent=2, sort_keys=True))
