"""Build or verify a bounded raw-retention inventory; never publish payloads."""

import argparse
import json
from pathlib import Path

from fyi_archive.raw_batch_retention import (
    build_raw_inventory,
    verify_raw_inventory,
    verify_raw_source_parity,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "verify", "parity"))
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--legacy-root", type=Path)
    parser.add_argument("--expected-requests", type=int)
    parser.add_argument("--rust-cli", type=Path)
    parser.add_argument("--manifest", type=Path, default=Path("raw-package-manifest.json"))
    args = parser.parse_args()
    if args.action == "build":
        if args.expected_requests is None:
            parser.error("--expected-requests is required for build")
        result = build_raw_inventory(
            args.root, expected_requests=args.expected_requests, rust_cli=args.rust_cli
        )
        args.manifest.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    elif args.action == "verify":
        expected = json.loads(args.manifest.read_text(encoding="utf-8"))
        verify_raw_inventory(args.root, expected, rust_cli=args.rust_cli)
        print("Retained raw package verified; public publication not asserted.")
    else:
        if args.legacy_root is None or args.rust_cli is None or args.expected_requests is None:
            parser.error("parity requires --legacy-root, --rust-cli and --expected-requests")
        verify_raw_source_parity(
            args.legacy_root,
            args.root,
            expected_requests=args.expected_requests,
            rust_cli=args.rust_cli,
        )
        print("Verified raw source observations match.")


if __name__ == "__main__":
    main()
