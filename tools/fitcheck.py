#!/usr/bin/env python3
"""fitcheck.py — measure CV text against the renderer's real limits.

The renderer refuses rather than shrinking, which is right, but it fails one
field at a time. This reports every field up front so a content file can be
corrected in one pass.

Optimised for a *different* thing than the renderer: it reports the headroom in
points, because "fits with 3 pt to spare" is a warning worth acting on (the
renderer's own wrap and this one differ by a hair on some strings).
"""
from __future__ import annotations

import json
import pathlib
import sys

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

ROOT = pathlib.Path(__file__).resolve().parent.parent
FONTS = ROOT / "assets" / "fonts"

TEXT_X, TITLE_SIZE, TITLE_RIGHT = 151.58, 11.0, 575.0
SUMMARY_SIZE, SUMMARY_W, SUMMARY_LINES = 10.0, 416.5, 4
PANEL_BODY_X, PANEL_TEXT_W = 440.42, 131.5


def register():
    for name, fn in {"Aptos": "Aptos.ttf", "Aptos-Bold": "Aptos-Bold.ttf",
                     "Aptos-Italic": "Aptos-Italic.ttf"}.items():
        pdfmetrics.registerFont(TTFont(name, str(FONTS / fn)))


def wrap_lines(text: str, font: str, size: float, width: float) -> int:
    words, lines, cur = text.split(), 1, ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if pdfmetrics.stringWidth(trial, font, size) <= width:
            cur = trial
        else:
            lines += 1
            cur = w
    return lines


def main() -> int:
    register()
    ok = True
    for path in sys.argv[1:]:
        d = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        print(f"\n{path}")

        tw = pdfmetrics.stringWidth(d["title"], "Aptos-Bold", TITLE_SIZE)
        room = TITLE_RIGHT - TEXT_X
        flag = "ok  " if tw <= room else "FAIL"
        if tw > room:
            ok = False
        print(f"  {flag} title   {tw:6.1f} / {room:.1f} pt"
              f"   ({room - tw:+.1f})")

        n = wrap_lines(d["summary"], "Aptos", SUMMARY_SIZE, SUMMARY_W)
        flag = "ok  " if n <= SUMMARY_LINES else "FAIL"
        if n > SUMMARY_LINES:
            ok = False
        print(f"  {flag} summary {n} lines (max {SUMMARY_LINES}),"
              f" {len(d['summary'])} chars")

        avail = PANEL_TEXT_W - 6.0
        for blk in d.get("sidebar", []):
            if blk.get("type") != "bullets":
                continue
            for item in blk["items"]:
                w = pdfmetrics.stringWidth(item, "Aptos", 8.0)
                flag = "ok  " if w <= avail else "FAIL"
                if w > avail:
                    ok = False
                print(f"  {flag} bullet  {w:6.1f} / {avail:.1f} pt  {item!r}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
