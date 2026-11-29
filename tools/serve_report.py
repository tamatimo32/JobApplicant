#!/usr/bin/env python3
"""Serve the generated report on 0.0.0.0 so the preview works.

Usage:  python3 tools/serve_report.py [--port 8899] [--db data/job_finder/…]
It regenerates the HTML on every request, so a crawl followed by a refresh
shows the new ranking without restarting anything, and exposes endpoints to
delete recorded postings directly from the browser UI.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse as up
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from job_finder.report import render      # noqa: E402
from job_finder.store import Store        # noqa: E402


def _latest_run_id(store: Store) -> int | None:
    row = store.con.execute("SELECT MAX(id) AS id FROM runs").fetchone()
    return row["id"] if row else None


def make_handler(db: Path, title: str, out_html: Path | None = None):
    report_path = out_html or (ROOT / "out" / "opportunities.html")

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> bytes:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            length = max(0, min(length, 65536))
            return self.rfile.read(length) if length else b""

        def _rerender(self) -> Path:
            store = Store(db)
            try:
                run_id = _latest_run_id(store)
            finally:
                store.close()
            return render(db, report_path, run_id=run_id, title=title)

        def do_GET(self):                                 # noqa: N802
            path = self.path.split("?")[0]
            if path not in ("/", "/index.html", "/opportunities.html"):
                self.send_error(404)
                return
            try:
                out = self._rerender()
                body = out.read_bytes()
            except Exception as exc:                      # noqa: BLE001
                body = (f"<h1>Report could not be built</h1><pre>{exc}</pre>"
                        "<p>Run <code>python3 tools/jobfinder.py demo</code> first "
                        f"(it writes {db}).</p>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):                                # noqa: N802
            path = self.path.split("?")[0]
            if path == "/api/postings/clear":
                store = Store(db)
                try:
                    deleted = store.clear_postings()
                finally:
                    store.close()
                try:
                    self._rerender()
                except Exception:                         # noqa: BLE001
                    pass
                accept = (self.headers.get("Accept") or "").lower()
                if "application/json" in accept:
                    self._send_json(200, {"ok": True, "deleted": deleted})
                else:
                    self.send_response(303)
                    self.send_header("Location", "/")
                    self.end_headers()
                return

            if path == "/api/postings/delete":
                raw = self._read_body().decode("utf-8", "replace")
                fp = ""
                if raw.strip().startswith("{"):
                    try:
                        fp = str(json.loads(raw).get("fingerprint") or "").strip()
                    except json.JSONDecodeError:
                        fp = ""
                elif raw:
                    fp = (up.parse_qs(raw).get("fingerprint") or [""])[0].strip()
                if not fp:
                    self._send_json(400, {"ok": False, "error": "missing fingerprint"})
                    return
                store = Store(db)
                try:
                    removed = store.delete_posting(fp)
                finally:
                    store.close()
                try:
                    self._rerender()
                except Exception:                         # noqa: BLE001
                    pass
                self._send_json(200, {"ok": True, "deleted": int(removed)})
                return

            self.send_error(404)

        def do_DELETE(self):                              # noqa: N802
            path = self.path.split("?")[0]
            if path in ("/api/postings", "/api/postings/clear"):
                store = Store(db)
                try:
                    deleted = store.clear_postings()
                finally:
                    store.close()
                try:
                    self._rerender()
                except Exception:                         # noqa: BLE001
                    pass
                self._send_json(200, {"ok": True, "deleted": deleted})
                return
            self.send_error(404)

        def log_message(self, fmt, *args):
            sys.stderr.write("  " + fmt % args + "\n")

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    # Must match jobfinder.py's DEFAULT_DB (opportunities.db).
    ap.add_argument("--db",
                    default=str(ROOT / "data" / "job_finder" / "opportunities.db"))
    ap.add_argument("--title", default="Ranked opportunities")
    args = ap.parse_args()

    handler = make_handler(Path(args.db), args.title)
    srv = ThreadingHTTPServer(("0.0.0.0", args.port), handler)
    print(f"serving {args.db} on http://0.0.0.0:{args.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
