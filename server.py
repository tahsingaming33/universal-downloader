#!/usr/bin/env python3
"""Universal Downloader web server.

Runs only on this Mac (127.0.0.1). Open http://localhost:8765 in Chrome, paste any
video link, pick a quality, download. Files land in ~/Downloads/Universal Downloader.

    python3 server.py            # or double-click start.command
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import downloader as core

HOST = "127.0.0.1"
PORT = int(os.environ.get("UD_PORT", "8765"))
WEB = Path(__file__).resolve().parent / "web"
ALLOWED_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
LOCAL_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}
# Web copies of the page (e.g. on Vercel) that may talk to this Mac. Exact origins only.
WEB_ORIGINS = {"https://universal-downloader.vercel.app"} | {
    o.strip().rstrip("/") for o in os.environ.get("UD_ALLOWED_ORIGINS", "").split(",") if o.strip()}
ALLOWED_ORIGINS = LOCAL_ORIGINS | WEB_ORIGINS
CHOSEN_DIRS: set[str] = set()   # only folders picked in the Mac's own folder window can be saved to

LAST_DIR: Path | None = None    # remembered so the folder picker opens where you last saved
JOBS: dict[str, dict] = {}       # id -> {"job": Job, "created": ts}
JOBS_LOCK = threading.Lock()
MAX_JOBS = 200


def _version() -> str:
    try:
        return subprocess.run([core.YT_DLP, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return "not installed"


def _applescript_str(p: str) -> str:
    return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'


def choose_folder() -> dict:
    """Show the Mac's own 'Choose folder' window and return the picked path."""
    start = LAST_DIR if LAST_DIR and LAST_DIR.is_dir() else Path.home() / "Downloads"
    choose = (f'POSIX path of (choose folder with prompt "Save the download to:" '
              f'default location (POSIX file {_applescript_str(str(start))}))')
    # System Events brings the window to the front, above Chrome.
    script = f'tell application "System Events"\nactivate\nset p to {choose}\nend tell\nreturn p'
    p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if p.returncode != 0:
        if "-128" in p.stderr:  # user pressed Cancel
            return {"cancelled": True}
        p = subprocess.run(["osascript", "-e", f"return {choose}"], capture_output=True, text=True)
        if p.returncode != 0:
            return {"cancelled": True} if "-128" in p.stderr else {"error_detail": p.stderr.strip()}
    path = p.stdout.strip().rstrip("/") or "/"
    CHOSEN_DIRS.add(path)
    return {"path": path}


class Handler(BaseHTTPRequestHandler):
    server_version = "UniversalDownloader/1.0"

    # ---------- plumbing
    def log_message(self, fmt, *args):  # keep the terminal quiet except errors
        if not self.path.startswith("/api/jobs"):
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0]))

    def _host_ok(self) -> bool:
        # Blocks DNS-rebinding: only answer requests addressed to localhost.
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def _origin_ok(self) -> bool:
        # Blocks other websites from starting downloads on this Mac through your browser.
        origin = self.headers.get("Origin")
        return origin is None or origin in ALLOWED_ORIGINS

    def _cors_headers(self) -> dict:
        origin = self.headers.get("Origin")
        if origin in WEB_ORIGINS:
            return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
        return {}

    def do_OPTIONS(self):
        # CORS / Private Network Access preflight from the web copy of the page.
        if not self._host_ok() or self.headers.get("Origin") not in WEB_ORIGINS:
            return self._send(403, b"Forbidden", "text/plain")
        extra = {"Access-Control-Allow-Methods": "GET, POST", "Access-Control-Allow-Headers": "Content-Type",
                 "Access-Control-Max-Age": "600"}
        if self.headers.get("Access-Control-Request-Private-Network"):
            extra["Access-Control-Allow-Private-Network"] = "true"
        self._send(204, b"", "text/plain", extra)

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        extra = {**self._cors_headers(), **(extra or {})}
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj).encode(), "application/json; charset=utf-8")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100_000:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return {}

    def _job(self, jid: str):
        with JOBS_LOCK:
            entry = JOBS.get(jid)
        return entry["job"] if entry else None

    # ---------- GET
    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"Forbidden", "text/plain")
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/icon.svg":
            return self._send(200, (WEB / "icon.svg").read_bytes(), "image/svg+xml")
        if path == "/api/health":
            return self._json(200, {"ok": True, "yt_dlp": _version(), "out_dir": str(core.DEFAULT_OUT)})
        if path == "/api/jobs":
            with JOBS_LOCK:
                items = sorted(JOBS.items(), key=lambda kv: kv[1]["created"], reverse=True)
            return self._json(200, [{"id": jid, **e["job"].to_dict()} for jid, e in items])
        if path.startswith("/api/file/"):
            return self._serve_file(path)
        return self._send(404, b"Not found", "text/plain")

    do_HEAD = do_GET

    def _serve_file(self, path: str):
        parts = path.split("/")  # ['', 'api', 'file', id, index]
        job = self._job(parts[3]) if len(parts) >= 5 else None
        try:
            f = Path(job.files[int(parts[4])]) if job else None
        except (ValueError, IndexError):
            f = None
        if not f or not f.is_file():
            return self._send(404, b"File not found", "text/plain")
        size = f.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        from urllib.parse import quote
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(f.name)}")
        self.end_headers()
        with f.open("rb") as fh:
            while chunk := fh.read(1 << 20):
                self.wfile.write(chunk)

    # ---------- POST
    def do_POST(self):
        if not self._host_ok() or not self._origin_ok():
            return self._json(403, {"error": "Blocked: requests must come from this page."})
        path = urlsplit(self.path).path
        body = self._body()
        cookies = "chrome" if body.get("use_chrome_login") else None
        try:
            if path == "/api/info":
                info = core.get_info(body.get("url", ""), cookies)
                info["thumb_data"] = core.fetch_thumbnail_data_url(info.get("thumbnail"))
                return self._json(200, info)

            if path == "/api/download":
                out_dir = Path(str(body.get("out_dir") or "")).expanduser()
                if (not body.get("out_dir") or not out_dir.is_absolute() or not out_dir.is_dir()
                        or str(out_dir).rstrip("/") not in CHOSEN_DIRS):
                    return self._json(400, {"error": "Choose a folder to save into first."})
                global LAST_DIR
                LAST_DIR = out_dir
                job = core.Job(body.get("url", ""), body.get("quality") or "best",
                               edit_ready=bool(body.get("edit_ready", True)), cookies_browser=cookies,
                               out_dir=out_dir)
                if body.get("title"):
                    job.title = str(body["title"])[:300]
                jid = uuid.uuid4().hex[:10]
                with JOBS_LOCK:
                    JOBS[jid] = {"job": job, "created": time.time()}
                    for old in sorted(JOBS, key=lambda k: JOBS[k]["created"])[:-MAX_JOBS]:
                        JOBS.pop(old, None)
                threading.Thread(target=job.run, daemon=True).start()
                return self._json(200, {"id": jid})

            if path.startswith("/api/jobs/"):
                parts = path.split("/")  # ['', 'api', 'jobs', id, action]
                job = self._job(parts[3]) if len(parts) >= 5 else None
                if not job:
                    return self._json(404, {"error": "No such download"})
                action = parts[4]
                if action == "cancel":
                    job.cancel()
                    return self._json(200, {"ok": True})
                if action in ("reveal", "open"):
                    files = [f for f in job.files if Path(f).exists()]
                    if not files:
                        return self._json(404, {"error": "File is gone (moved or deleted)."})
                    subprocess.run(["open", "-R", files[0]] if action == "reveal" else ["open", files[0]])
                    return self._json(200, {"ok": True})
                if action == "remove":
                    if job.status in ("queued", "downloading", "converting"):
                        job.cancel()
                    with JOBS_LOCK:
                        JOBS.pop(parts[3], None)
                    return self._json(200, {"ok": True})
                return self._json(404, {"error": "Unknown action"})

            if path == "/api/choose-folder":
                return self._json(200, choose_folder())

            if path == "/api/open-folder":
                target = LAST_DIR if LAST_DIR and LAST_DIR.is_dir() else core.DEFAULT_OUT
                target.mkdir(parents=True, exist_ok=True)
                subprocess.run(["open", str(target)])
                return self._json(200, {"ok": True})
        except core.DownloadError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})
        return self._json(404, {"error": "Not found"})


def main():
    try:
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f"Already running → http://localhost:{PORT}")
        if "--open" in sys.argv:
            webbrowser.open(f"http://localhost:{PORT}")
        return
    srv.daemon_threads = True
    print(f"Universal Downloader → http://localhost:{PORT}   (files: {core.DEFAULT_OUT})")
    print("Keep this window open while you use it. Press Ctrl+C to stop.")
    if "--open" in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
