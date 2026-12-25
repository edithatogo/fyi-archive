#!/usr/bin/env python3
"""Read and update durable NZ real-backfill controller state."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fyi_archive.backfill_state_codec import decode_state, state_body_from_state
from fyi_archive.nz_backfill_state import (
    abandon_range,
    complete_range,
    next_dispatch_offset,
    reserve_range,
)


def main() -> None:
    """Apply one fail-closed controller transition."""
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("reserve", "complete", "abandon", "next"))
    parser.add_argument("--body", dest="state_file", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--start-offset", type=int)
    parser.add_argument("--batch-size", type=int)
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--queue-package", type=Path)
    parser.add_argument("--queue-package-sha256")
    parser.add_argument("--queue-storage-revision")
    parser.add_argument("--manifest-revision")
    parser.add_argument("--source-run-id")
    parser.add_argument("--selected-output", type=Path)
    args = parser.parse_args()

    state = decode_state(args.state_file.read_text(encoding="utf-8"))
    if args.action == "next":
        print(next_dispatch_offset(state))
        return
    if args.output is None or args.run_id is None:
        parser.error("--output and --run-id are required for state updates")
    selected = None
    if args.action == "reserve":
        if args.start_offset is None or args.batch_size is None:
            parser.error("--start-offset and --batch-size are required to reserve")
        queue_digest = None
        if "queue_sha256" in state:
            from scripts.build_reconciled_backfill_queue import verify_queue_package

            if (
                (args.queue_package is None) == (args.queue_storage_revision is None)
                or args.queue_package_sha256 is None
                or args.manifest_revision is None
                or args.source_run_id is None
            ):
                parser.error("bound reservation requires a pinned queue package")
            with tempfile.TemporaryDirectory(prefix="fyi-queue-receive-") as directory:
                package = args.queue_package
                if package is None:
                    from scripts.mirror_nz_index_evidence import receive_queue

                    token = os.environ.get("HF_TOKEN")
                    if not token or args.queue_storage_revision is None:
                        parser.error("private queue retrieval requires HF_TOKEN and exact revision")
                    package = receive_queue(
                        args.source_run_id,
                        args.queue_package_sha256,
                        args.queue_storage_revision,
                        token,
                        Path(directory),
                    )
                checked, rows = verify_queue_package(
                    package,
                    package_sha256=args.queue_package_sha256,
                    manifest_revision=args.manifest_revision,
                    source_run_id=args.source_run_id,
                )
            if len(rows) != state["queue_count"]:
                raise ValueError("verified queue count differs from controller state")
            selected = rows[args.start_offset : args.start_offset + args.batch_size]
            if len(selected) != args.batch_size:
                raise ValueError("selected range differs from requested batch")
            queue_digest = checked["queue_sha256"]
            if not isinstance(queue_digest, str):
                raise ValueError("verified queue digest missing")
        elif args.queue_package is not None or args.queue_storage_revision is not None:
            parser.error("a queue package requires a fresh digest-bound controller state")
        updated = reserve_range(
            state,
            start_offset=args.start_offset,
            batch_size=args.batch_size,
            run_id=args.run_id,
            queue_sha256=queue_digest,
        )
    elif args.action == "complete":
        if args.receipt is None:
            parser.error("--receipt is required to complete")
        receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
        updated = complete_range(state, run_id=args.run_id, receipt=receipt)
    else:
        if args.receipt is None:
            parser.error("--receipt is required to abandon")
        receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
        updated = abandon_range(state, run_id=args.run_id, receipt=receipt)
    if args.selected_output is not None:
        if selected is None or args.selected_output.resolve() == args.output.resolve():
            parser.error("selected output requires a bound reservation and separate path")
        with args.selected_output.open("x", encoding="utf-8") as output:
            output.writelines(json.dumps(row, sort_keys=True) + "\n" for row in selected)
    args.output.write_text(state_body_from_state(updated), encoding="utf-8")


if __name__ == "__main__":
    main()
