"""Read a full registry or an id,listing_url CSV without losing manual links."""

import csv
from pathlib import Path
from urllib.parse import urlsplit


class ListingsError(ValueError):
    pass


def load_listings(path):
    """Validate and return nonempty listing URLs keyed by stable registry id.

    Empty cells do not erase existing URLs. Restricted domains are retained:
    fetching policy belongs to the fetcher, not the registry builder.
    """
    with Path(path).open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not {"id", "listing_url"}.issubset(reader.fieldnames or []):
            raise ListingsError(f"{path}: expected id and listing_url columns")
        result = {}
        seen = set()
        for line, row in enumerate(reader, 2):
            sid = (row.get("id") or "").strip()
            url = (row.get("listing_url") or "").strip()
            if not sid:
                raise ListingsError(f"{path}:{line}: missing id")
            if sid in seen:
                raise ListingsError(f"{path}:{line}: duplicate id {sid}")
            seen.add(sid)
            if not url:
                continue
            try:
                parsed = urlsplit(url)
                valid = parsed.scheme in {"http", "https"} and parsed.hostname
                parsed.port  # reject malformed port numbers too
            except ValueError:
                valid = False
            if not valid or any(c.isspace() for c in url):
                raise ListingsError(f"{path}:{line}: invalid listing_url {url!r}")
            result[sid] = url
    return result


def merge_listings(rows, listings):
    """Apply URLs by id; the supplied CSV wins. Return applied, unknown ids."""
    known = {row.id for row in rows}
    for row in rows:
        if row.id in listings:
            row.listing_url = listings[row.id]
    return len(known & listings.keys()), sorted(listings.keys() - known)
