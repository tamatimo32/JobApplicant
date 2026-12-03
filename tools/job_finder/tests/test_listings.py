"""Offline regression tests for filled registry imports and rebuilds."""

import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import build_job_sources_csv as builder
import sync_listings
from job_finder import registry
from job_finder.listings import ListingsError, load_listings, merge_listings


class ListingsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def csv(self, text):
        path = self.root / "input.csv"
        path.write_text(text, encoding="utf-8")
        return path

    def test_full_registry_bom_whitespace_and_http(self):
        path = self.csv('\ufeffid,name,listing_url\na,Name, http://jobs.example.org/open \nb,Other,\n')
        self.assertEqual(load_listings(path), {"a": "http://jobs.example.org/open"})

    def test_invalid_file_rejected(self):
        for text in (
            "id,url\na,https://example.org\n",
            "id,listing_url\na,https://example.org\na,\n",
            "id,listing_url\n,https://example.org\n",
            "id,listing_url\na,https://\n",
            "id,listing_url\na,javascript:alert(1)\n",
            "id,listing_url\na,https://example.org/a b\n",
            "id,listing_url\na,https://example.org:bad/jobs\n",
        ):
            with self.subTest(text=text), self.assertRaises(ListingsError):
                load_listings(self.csv(text))

    def test_merge_by_id_override_and_unknown(self):
        rows = [SimpleNamespace(id="a", listing_url="old"),
                SimpleNamespace(id="b", listing_url="keep")]
        count, unknown = merge_listings(rows, {"a": "new", "x": "unknown"})
        self.assertEqual((count, unknown), (1, ["x"]))
        self.assertEqual([r.listing_url for r in rows], ["new", "keep"])

    def test_import_partial_update_and_unknown_does_not_write(self):
        target = self.root / "listings.csv"
        target.write_text("id,listing_url\na,https://example.org/old\nb,https://example.org/keep\n")
        rows = [SimpleNamespace(id="a"), SimpleNamespace(id="b")]
        with patch.object(sync_listings, "DEFAULT_LISTINGS", target), \
                patch.object(sync_listings, "collect", return_value=rows):
            sync_listings.main([str(self.csv("id,listing_url\na,https://example.org/new\nb,\n"))])
            self.assertEqual(load_listings(target), {
                "a": "https://example.org/new", "b": "https://example.org/keep"})
            before = target.read_bytes()
            with self.assertRaises(SystemExit):
                sync_listings.main([str(self.csv("id,listing_url\nx,https://example.org\n"))])
            self.assertEqual(target.read_bytes(), before)

    def test_tracked_urls_survive_repeated_build_and_reach_source_target(self):
        listings = load_listings(builder.DEFAULT_LISTINGS)
        rows = builder.collect()
        builder.assign_ids(rows)
        self.assertEqual(set(listings), {r.id for r in rows})
        self.assertEqual(len(listings), 1000)
        out = self.root / "registry.csv"
        with patch.object(builder, "OUT_CSV", out):
            for _ in range(2):
                applied, unknown = merge_listings(rows, listings)
                self.assertEqual(applied, len(rows))
                self.assertFalse(unknown)
                builder.write_csv(rows)
                with out.open(newline="") as fh:
                    actual = {r["id"]: r["listing_url"] for r in csv.DictReader(fh)}
                self.assertEqual(actual, listings)
        sources, keywords = registry.load(out)
        self.assertEqual(len(keywords), 173)
        for source in sources:
            self.assertEqual(source.target, listings[source.id])
        # Manual-only links remain available; fetching policy is not rewritten.
        self.assertTrue(any("linkedin." in s.target for s in sources))


if __name__ == "__main__":
    unittest.main()
