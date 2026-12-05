#!/usr/bin/env python3
"""Universal Downloader core.

Paste any video link (YouTube, Instagram, X, Pinterest, TikTok, Facebook, Vimeo,
Reddit and 1,800+ other sites yt-dlp supports). It detects the platform, reads the
qualities on offer and downloads the best one. Optionally converts the result so it
opens in QuickTime, After Effects and Premiere ("edit-ready").

Used two ways:
  - by server.py (the web page)
  - straight from the terminal:  python3 downloader.py "<link>" [--quality 1080] [--audio] [--out DIR]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_OUT = Path(os.environ.get("UD_OUT", Path.home() / "Downloads" / "Universal Downloader"))
YT_DLP = shutil.which("yt-dlp") or "/opt/homebrew/bin/yt-dlp"
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# (key, display name, host regex). Order matters only for readability.
PLATFORMS = [
    ("youtube", "YouTube", r"(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$"),
    ("instagram", "Instagram", r"(^|\.)(instagram\.com|instagr\.am)$"),
    ("x", "X", r"(^|\.)(x\.com|twitter\.com)$"),
    ("pinterest", "Pinterest", r"(^|\.)(pinterest\.[a-z.]+|pin\.it)$"),
    ("tiktok", "TikTok", r"(^|\.)tiktok\.com$"),
    ("facebook", "Facebook", r"(^|\.)(facebook\.com|fb\.watch)$"),
    ("vimeo", "Vimeo", r"(^|\.)vimeo\.com$"),
    ("reddit", "Reddit", r"(^|\.)(reddit\.com|redd\.it)$"),
    ("threads", "Threads", r"(^|\.)threads\.(net|com)$"),
]

AUDIO_FORMATS = [
    {"id": "audio:mp3", "label": "MP3 · best quality", "hint": "plays everywhere"},
    {"id": "audio:m4a", "label": "M4A · original", "hint": "no re-encode when the source is AAC"},
    {"id": "audio:wav", "label": "WAV · lossless", "hint": "best for editing"},
]

VIDEO_EXTS = {"mp4", "mkv", "webm", "mov", "m4v", "flv", "avi"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "heic"}


class DownloadError(Exception):
    pass


# ---------------------------------------------------------------- links

def clean_url(text: str) -> str:
    """Pull the first link out of whatever was pasted and make sure it is http(s)."""
    text = (text or "").strip()
    m = re.search(r"https?://\S+", text)
    if m:
        url = m.group(0)
    else:
        url = text.split()[0] if text else ""
        if url and "." in url and not url.startswith(("-", "/")):
            url = "https://" + url
    url = url.rstrip(").,;'\">")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DownloadError("That doesn't look like a link. Paste a full video link.")
    return url


def detect_platform(url: str) -> dict:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    for key, name, rx in PLATFORMS:
        if re.search(rx, host):
            return {"key": key, "name": name}
    return {"key": "other", "name": host.removeprefix("www.") or "Other site"}


# ---------------------------------------------------------------- yt-dlp helpers

def _cookie_args(cookies_browser: str | None) -> list[str]:
    # Opt-in only: reads the user's own browser sign-in for private or login-walled posts.
    if cookies_browser in ("chrome", "safari", "firefox", "brave", "edge", "arc"):
        return ["--cookies-from-browser", cookies_browser]
    return []


def _check_tools():
    if not Path(YT_DLP).exists():
        raise DownloadError("yt-dlp isn't installed. Run: brew install yt-dlp")


def _friendly_error(text: str) -> str:
    lines = [l for l in text.splitlines() if "ERROR" in l] or text.strip().splitlines()[-1:] or ["Unknown error"]
    msg = lines[-1].replace("ERROR: ", "").strip()
    low = msg.lower()
    if "login" in low or "log in" in low or "cookies" in low or "rate-limit" in low or "private" in low:
        msg += "  →  Turn on “Use my Chrome login” and try again (works for posts your account can see)."
    elif "unsupported url" in low:
        msg = "This site or link type isn't supported. Check it's a link to a single post or video."
    elif "no video" in low:
        msg += "  →  This post has no video (it may be photos only)."
    return msg


def get_info(url: str, cookies_browser: str | None = None, timeout: int = 90) -> dict:
    """Read title, thumbnail and available qualities without downloading."""
    _check_tools()
    url = clean_url(url)
    cmd = [YT_DLP, "-J", "--no-warnings", "--no-playlist", "--playlist-items", "1:30",
           *_cookie_args(cookies_browser), "--", url]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise DownloadError("The site took too long to answer. Try again.")
    if p.returncode != 0 or not p.stdout.strip():
        raise DownloadError(_friendly_error(p.stderr or p.stdout))
    return summarize(json.loads(p.stdout), url)


def _height_label(h: int) -> str:
    tag = {4320: "8K", 2160: "4K", 1440: "2K", 1080: "Full HD", 720: "HD"}.get(h)
    return f"{h}p" + (f" · {tag}" if tag else "")


def summarize(info: dict, url: str) -> dict:
    entries = [e for e in (info.get("entries") or []) if e]
    items = entries or [info]
    first = items[0]

    heights: dict[int, float] = {}
    has_video = has_audio = False
    for it in items:
        for f in it.get("formats") or [it]:
            v, a = f.get("vcodec"), f.get("acodec")
            w, hh = f.get("width"), f.get("height")
            h = min(w, hh) if (w and hh) else hh  # "1080p" means the short side, also for vertical video
            if v and v != "none" and h:
                has_video = True
                heights[h] = max(heights.get(h, 0), f.get("fps") or 0)
            elif v not in (None, "none") and not h and (f.get("ext") in VIDEO_EXTS):
                has_video = True
            if a and a != "none":
                has_audio = True
    exts = {(it.get("ext") or "").lower() for it in items}
    is_image = not has_video and not has_audio and bool(exts & IMAGE_EXTS)
    if not has_video and not is_image and any(e in VIDEO_EXTS for e in exts):
        has_video = True

    qualities = []
    if is_image:
        qualities.append({"id": "best", "label": "Original image"})
    else:
        if has_video:
            top = max(heights) if heights else None
            best_label = "Best available" + (f" · {_height_label(top)}" if top else "")
            if top and heights[top] >= 48:
                best_label += f" {int(round(heights[top]))}fps"
            qualities.append({"id": "best", "label": best_label})
            for h in sorted(heights, reverse=True)[1:]:
                if h >= 144:
                    qualities.append({"id": f"h{h}", "label": _height_label(h)})

    return {
        "url": url,
        "platform": detect_platform(url),
        "title": first.get("title") or info.get("title") or "Untitled",
        "uploader": first.get("uploader") or first.get("channel") or info.get("uploader") or "",
        "duration": first.get("duration"),
        "thumbnail": first.get("thumbnail") or info.get("thumbnail"),
        "count": len(items),
        "is_image": is_image,
        "max_height": max(heights) if heights else None,
        "qualities": qualities,
        "has_video": has_video,
        "has_audio": (has_audio or not has_video) and not is_image,
        "audio_formats": [] if is_image else AUDIO_FORMATS,
    }


def fetch_thumbnail_data_url(thumb_url: str | None, limit: int = 3_000_000) -> str | None:
    """Fetch the thumbnail server-side (sites often block hotlinking) and return a data: URL."""
    if not thumb_url or not thumb_url.startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(thumb_url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            ctype = r.headers.get_content_type() or "image/jpeg"
            if not ctype.startswith("image/"):
                return None
            data = r.read(limit + 1)
            if len(data) > limit:
                return None
        return f"data:{ctype};base64," + base64.b64encode(data).decode()
    except Exception:
        return None


# ---------------------------------------------------------------- download

def is_audio(quality: str | None) -> bool:
    return bool(quality) and (quality == "audio" or quality.startswith("audio:"))


def _format_args(quality: str) -> list[str]:
    if is_audio(quality):
        fmt = quality.split(":", 1)[1] if ":" in quality else "mp3"
        if fmt == "m4a":
            return ["-f", "ba[ext=m4a]/ba/b", "-x", "--audio-format", "m4a", "--audio-quality", "0"]
        if fmt == "wav":
            return ["-f", "ba/b", "-x", "--audio-format", "wav"]
        return ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
    args = ["-f", "bv*+ba/b", "--merge-output-format", "mp4/mkv"]
    m = re.fullmatch(r"h(\d{3,4})", quality or "")
    if m:
        args += ["-S", f"res:{m.group(1)}"]  # res = short side; largest at or below it
    return args


class Job:
    """One download. Fields are read by the web server while the worker thread fills them."""

    def __init__(self, url: str, quality: str = "best", edit_ready: bool = True,
                 cookies_browser: str | None = None, out_dir: Path | None = None):
        self.url = clean_url(url)
        self.platform = detect_platform(self.url)
        self.quality = quality or "best"
        self.edit_ready = edit_ready and not is_audio(quality)
        self.cookies_browser = cookies_browser
        self.out_dir = Path(out_dir or DEFAULT_OUT)
        self.status = "queued"          # queued | downloading | converting | done | error | cancelled
        self.phase = "Waiting"
        self.percent = 0.0
        self.speed = None               # bytes/s
        self.eta = None                 # seconds
        self.files: list[str] = []
        self.error = None
        self.title = None
        self._proc: subprocess.Popen | None = None
        self._cancel = False
        self._lock = threading.Lock()

    # -- public
    def to_dict(self) -> dict:
        return {
            "url": self.url, "platform": self.platform, "quality": self.quality,
            "edit_ready": self.edit_ready, "status": self.status, "phase": self.phase,
            "percent": round(self.percent, 1), "speed": self.speed, "eta": self.eta,
            "files": [{"name": Path(f).name, "size": Path(f).stat().st_size if Path(f).exists() else None}
                      for f in self.files],
            "error": self.error, "title": self.title, "out_dir": str(self.out_dir),
        }

    def cancel(self):
        self._cancel = True
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()

    def run(self, on_update=None):
        try:
            self._download(on_update)
            if self.edit_ready and not self._cancel:
                self._make_edit_ready(on_update)
            if self._cancel:
                self.status, self.phase = "cancelled", "Cancelled"
            else:
                self.status, self.phase, self.percent = "done", "Done", 100.0
        except DownloadError as e:
            self.status, self.phase, self.error = ("cancelled", "Cancelled", None) if self._cancel else ("error", "Failed", str(e))
        except Exception as e:  # keep the server alive whatever happens
            self.status, self.phase, self.error = "error", "Failed", f"{type(e).__name__}: {e}"
        if on_update:
            on_update(self)
        return self

    # -- steps
    def _download(self, on_update):
        _check_tools()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.status, self.phase = "downloading", "Starting"
        cmd = [
            YT_DLP, "--newline", "--progress", "--no-warnings", "--no-playlist",
            "--playlist-items", "1:50", "--no-mtime",
            "-P", str(self.out_dir),
            "-o", "%(title).90B [%(id)s].%(ext)s",
            "--progress-template",
            "download:GRAB|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
            "%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s",
            "--print", "before_dl:GRABTITLE|%(title)s",
            "--print", "after_move:GRABFILE|%(filepath)s",
            *_format_args(self.quality),
            *_cookie_args(self.cookies_browser),
            "--", self.url,
        ]
        with self._lock:
            if self._cancel:
                raise DownloadError("cancelled")
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          text=True, bufsize=1)
        tail: list[str] = []
        part, last_done = 1, 0
        for line in self._proc.stdout:
            line = line.rstrip("\n")
            if line.startswith("GRAB|"):
                done, total, est, speed, eta = (_num(x) for x in line.split("|")[1:6])
                total = total or est
                if done is not None and last_done and done < last_done * 0.5:
                    part += 1  # a new stream started (e.g. audio after video)
                last_done = done or 0
                label = "video" if part == 1 else "audio" if part == 2 else f"part {part}"
                if is_audio(self.quality):
                    label = "audio"
                self.phase = f"Downloading {label}"
                if total and done is not None:
                    self.percent = min(99.0, done / total * 100)
                self.speed, self.eta = speed, eta
            elif line.startswith("GRABTITLE|"):
                self.title = self.title or line.split("|", 1)[1]
            elif line.startswith("GRABFILE|"):
                self.files.append(line.split("|", 1)[1])
                self.phase = "Saved"
            else:
                tail = (tail + [line])[-40:]
                if "[Merger]" in line or "[ExtractAudio]" in line or "[VideoRemuxer]" in line:
                    self.phase, self.percent = "Finishing", 99.0
            if on_update:
                on_update(self)
        code = self._proc.wait()
        if self._cancel:
            raise DownloadError("cancelled")
        if code != 0 or not self.files:
            raise DownloadError(_friendly_error("\n".join(tail)))

    def _make_edit_ready(self, on_update):
        """Re-encode VP9/AV1/Opus downloads into H.264/HEVC + AAC MP4 with the Mac's hardware encoder."""
        out_files = []
        for f in self.files:
            src = Path(f)
            if src.suffix.lower().lstrip(".") not in VIDEO_EXTS:
                out_files.append(f)
                continue
            probe = _probe(src)
            v, a = probe.get("vcodec"), probe.get("acodec")
            ok_container = src.suffix.lower() in (".mp4", ".mov", ".m4v")
            ok_video = v in (None, "h264", "hevc", "prores")
            ok_audio = a in (None, "aac", "mp3", "alac", "pcm_s16le")
            if ok_container and ok_video and ok_audio:
                out_files.append(f)
                continue
            self.status, self.phase, self.percent = "converting", "Making edit-ready", 0.0
            self.speed = self.eta = None
            if on_update:
                on_update(self)
            dst = src.with_name(src.stem + " (edit-ready).mp4")
            tmp = src.with_name(src.stem + ".converting.mp4")
            side = probe.get("short_side") or 1080
            if ok_video:
                vargs = ["-c:v", "copy"]
            else:
                # H.264 needs about 2x the bitrate of VP9/AV1 for the same look. Never go above the
                # ceiling for that resolution, never below a floor that keeps edges clean.
                ceiling = (150e6 if side > 2160 else 60e6 if side > 1440 else 35e6 if side > 1080
                           else 20e6 if side > 720 else 10e6 if side > 480 else 5e6 if side > 360
                           else 3e6 if side > 240 else 1.5e6)
                floor = ceiling / 10
                src_rate = probe.get("video_bitrate") or ceiling / 2
                rate = int(min(ceiling, max(floor, src_rate * 2)))
                if side > 2160:  # H.264 can't do 8K; HEVC opens in After Effects/Premiere/QuickTime on Mac
                    vargs = ["-c:v", "hevc_videotoolbox", "-b:v", str(rate), "-tag:v", "hvc1"]
                else:
                    vargs = ["-c:v", "h264_videotoolbox", "-b:v", str(rate), "-profile:v", "high"]
            aargs = ["-c:a", "copy"] if ok_audio else ["-c:a", "aac", "-b:a", "256k"]
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-map", "0:v:0?",
                   "-map", "0:a:0?", *vargs, *aargs, "-movflags", "+faststart",
                   "-progress", "pipe:1", "-nostats", str(tmp)]
            dur = probe.get("duration") or 0
            with self._lock:
                if self._cancel:
                    raise DownloadError("cancelled")
                self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for line in self._proc.stdout:
                if line.startswith("out_time_us=") and dur:
                    us = _num(line.split("=", 1)[1])
                    if us:
                        self.percent = min(99.0, us / 1e6 / dur * 100)
                        if on_update:
                            on_update(self)
            err = self._proc.stderr.read()
            if self._proc.wait() != 0 or self._cancel:
                tmp.unlink(missing_ok=True)
                if self._cancel:
                    raise DownloadError("cancelled")
                # Keep the original if conversion fails; it is still a good file.
                self.phase = "Saved (could not convert; original kept)"
                out_files.append(f)
                print(f"edit-ready conversion failed: {err[-500:]}", file=sys.stderr)
                continue
            tmp.rename(dst)
            src.unlink(missing_ok=True)
            out_files.append(str(dst))
        self.files = out_files


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _probe(path: Path) -> dict:
    try:
        p = subprocess.run([FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=30)
        d = json.loads(p.stdout or "{}")
    except Exception:
        return {}
    fmt = d.get("format") or {}
    out = {"duration": _num(fmt.get("duration"))}
    audio_rate = 0
    for s in d.get("streams", []):
        if s.get("codec_type") == "video" and "vcodec" not in out and s.get("disposition", {}).get("attached_pic") != 1:
            out["vcodec"] = s.get("codec_name")
            w, h = s.get("width"), s.get("height")
            out["short_side"] = min(w, h) if (w and h) else h
            out["video_bitrate"] = _num(s.get("bit_rate"))
        elif s.get("codec_type") == "audio" and "acodec" not in out:
            out["acodec"] = s.get("codec_name")
            audio_rate = _num(s.get("bit_rate")) or 128_000
    if not out.get("video_bitrate"):
        # WebM/MKV streams often carry no per-stream bitrate: estimate from file size.
        total = _num(fmt.get("bit_rate"))
        if not total and out["duration"] and fmt.get("size"):
            total = _num(fmt["size"]) * 8 / out["duration"]
        if total:
            out["video_bitrate"] = max(0, total - audio_rate)
    return out


# ---------------------------------------------------------------- CLI

def _fmt_bytes(n):
    if not n:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Download any video link in the best quality.")
    ap.add_argument("url", help="video/post link (YouTube, Instagram, X, Pinterest, TikTok, ...)")
    ap.add_argument("--info", action="store_true", help="only show title and available qualities")
    ap.add_argument("--quality", default="best", help="best (default), a height like 1080, or audio")
    ap.add_argument("--audio", nargs="?", const="mp3", choices=["mp3", "m4a", "wav"],
                    help="audio only: mp3 (default), m4a or wav")
    ap.add_argument("--original", action="store_true", help="keep the original codec (skip edit-ready conversion)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help=f"output folder (default: {DEFAULT_OUT})")
    ap.add_argument("--cookies", choices=["chrome", "safari", "firefox", "brave", "edge", "arc"],
                    help="use your browser's login for private / login-walled posts")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args(argv)

    try:
        if a.info:
            info = get_info(a.url, a.cookies)
            if a.json:
                print(json.dumps(info, indent=2))
            else:
                print(f"{info['platform']['name']}: {info['title']}"
                      + (f"  ({info['count']} items)" if info["count"] > 1 else ""))
                for q in info["qualities"]:
                    print(f"  {q['id']:<10} {q['label']}")
                for q in info["audio_formats"]:
                    print(f"  {q['id']:<10} {q['label']}")
            return 0
        q = a.quality.lower().strip()
        if a.audio or q.startswith("audio"):
            quality = f"audio:{a.audio}" if a.audio else (q if ":" in q else "audio:mp3")
        elif q == "best":
            quality = "best"
        else:
            quality = "h" + q.lstrip("h").rstrip("p")
        job = Job(a.url, quality, edit_ready=not a.original, cookies_browser=a.cookies, out_dir=Path(a.out))
        last = [None]

        def show(j: Job):
            line = f"\r{j.phase:<22} {j.percent:5.1f}%  {_fmt_bytes(j.speed)}/s"
            if line != last[0] and not a.json:
                sys.stderr.write(line + " " * 8)
                sys.stderr.flush()
                last[0] = line

        job.run(show)
        if not a.json:
            sys.stderr.write("\n")
        if job.status != "done":
            if a.json:
                print(json.dumps(job.to_dict(), indent=2))
            else:
                print(f"Failed: {job.error}", file=sys.stderr)
            return 1
        if a.json:
            d = job.to_dict()
            d["paths"] = job.files
            print(json.dumps(d, indent=2))
        else:
            for f in job.files:
                print(f)
        return 0
    except DownloadError as e:
        print(f"Failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
