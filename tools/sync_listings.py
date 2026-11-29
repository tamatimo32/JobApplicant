#!/usr/bin/env python3
"""Import listing URLs from a filled registry into the tracked build input."""

import argparse
import csv
from pathlib import Path

from build_job_sources_csv import DEFAULT_LISTINGS, assign_ids, collect
from job_finder.listings import load_listings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="filled registry or id,listing_url CSV")
    args = parser.parse_args(argv)
    try:
        incoming = load_listings(args.csv)
        existing = load_listings(DEFAULT_LISTINGS) if DEFAULT_LISTINGS.exists() else {}
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    rows = collect()
    assign_ids(rows)
    unknown = sorted(incoming.keys() - {row.id for row in rows})
    if unknown:
        parser.error("unknown registry ids: " + ", ".join(unknown))
    # Partial updates and blank cells never erase previously known URLs.
    existing.update(incoming)
    DEFAULT_LISTINGS.parent.mkdir(parents=True, exist_ok=True)
    temporary = DEFAULT_LISTINGS.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["id", "listing_url"])
        writer.writerows(sorted(existing.items()))
    temporary.replace(DEFAULT_LISTINGS)
    print(f"Imported {len(incoming)} URLs; {len(existing)} saved in {DEFAULT_LISTINGS}")
    print("Next: python3 tools/build_job_sources_csv.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
