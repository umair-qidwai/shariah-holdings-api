"""Command-line entry point for the fail-closed Shariah index performance refresh."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from .performance import acquire_charts, build_document, publish
from .sources import HttpDownloader


def _nonnegative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh Shariah index performance (performance.json).")
    parser.add_argument("--output-dir", type=Path, default=Path("data"))
    parser.add_argument("--max-age-days", type=_nonnegative_int, default=7,
                        help="reject a series whose latest close is older than this (default: 7)")
    parser.add_argument("--dry-run", action="store_true", help="validate without writing performance.json")
    args = parser.parse_args(argv)

    now = datetime.now(timezone.utc)
    charts = acquire_charts(HttpDownloader().get_text, now)
    document = build_document(charts, now, max_age_days=args.max_age_days)
    changed = False if args.dry_run else publish(document, args.output_dir)
    status = "dry run" if args.dry_run else ("updated" if changed else "unchanged")
    print(f"Validated performance for {len(document['indexes'])} Shariah indexes [{status}]")
    return 0


def run() -> int:
    try:
        return main()
    except Exception as exc:
        print(f"performance refresh failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
