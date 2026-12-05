# Universal Downloader

One paste box for every video site. Paste a link from **YouTube, Instagram, X/Twitter, Pinterest, TikTok, Facebook, Vimeo, Reddit** or any of the 1,800+ sites [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports. It spots the platform, shows a preview, and downloads the **highest quality the video has**: 1080p, 4K or 8K.

- **Video or audio only.** Audio comes as MP3, M4A (original, no re-encode) or WAV (lossless, for editing).
- **Edit-ready (on by default).** YouTube serves 4K/8K as VP9/AV1, which After Effects, Premiere and QuickTime often can't open. Edit-ready converts it to H.264 MP4 at the same resolution with the Mac's hardware encoder (HEVC above 4K). Turn it off to keep the original file.
- **Any quality.** Pick "Best available" or a specific resolution. Vertical videos are labelled by their short side, so a 1080×1920 reel shows as 1080p.
- **Carousels** (Instagram multi-video posts) download every item.
- **Private posts.** Optional "Use my Chrome login" for posts your account can see.
- **Bookmarklet.** Drag "⤓ Download this" to the bookmarks bar, then click it on any video page.
- **Runs only on your computer.** The server listens on 127.0.0.1 only and rejects requests from other websites. Nothing is uploaded anywhere.

## Web link (optional)

The page in `web/` can also be hosted as a static site (this repo's copy is at https://universaldownload.vercel.app). The hosted page does no downloading itself: it talks to `server.py` running on the visitor's own Mac at `http://localhost:8765`. The server only accepts it from origins listed in `WEB_ORIGINS` in `server.py` (or `UD_ALLOWED_ORIGINS=https://your-site.example`), so if you host your own copy, add your exact address there. Chrome asks once to let the site access apps on your device: click Allow.

To start the server automatically at login on macOS, create a LaunchAgent (`~/Library/LaunchAgents/*.plist`) that runs `python3 server.py` with `RunAtLoad` and `KeepAlive`.

## Why it runs locally (not on GitHub Pages)

Browsers can't fetch YouTube or Instagram video directly, because those sites block it. Sites like ytdown or fastdl run a server that does the fetching, and pay for it with ads. This tool runs that server on your own Mac instead: no ads, no limits, full quality. The page needs `server.py` running; a static host like GitHub Pages can't do the downloading.

## Setup (macOS)

```bash
brew install yt-dlp ffmpeg
```

Python 3.9+ is the only other requirement, and it needs no extra packages.

## Use it

Double-click **`start.command`**. It starts the server and opens http://localhost:8765 in your browser. Keep that Terminal window open while you use it.

Or from a terminal:

```bash
python3 server.py --open
```

Every time you click Download, the Mac's own "Choose folder" window opens so you pick where it goes (it starts in the last folder you used). The command line saves to `~/Downloads/Universal Downloader` unless you pass `--out` (or set `UD_OUT=/path`). Change the port with `UD_PORT=9000`.

## Command line

```bash
python3 downloader.py --info "<link>"            # title + qualities, no download
python3 downloader.py "<link>"                   # best quality, edit-ready MP4
python3 downloader.py "<link>" --quality 1080    # cap at 1080p
python3 downloader.py "<link>" --original        # keep VP9/AV1, no conversion
python3 downloader.py "<link>" --audio wav       # audio only: mp3 | m4a | wav
python3 downloader.py "<link>" --out ~/Desktop   # choose folder
python3 downloader.py "<link>" --cookies chrome  # use your Chrome login
python3 downloader.py "<link>" --json            # machine-readable result
```

## When a site stops working

Sites change their pages often. Update yt-dlp first:

```bash
brew upgrade yt-dlp
```

## Files

| File | What it does |
|---|---|
| `downloader.py` | The engine: link cleaning, platform detection, quality list, download, edit-ready conversion, CLI |
| `server.py` | Small local web server (Python standard library only) and JSON API |
| `web/index.html` | The page: paste box, preview, Video/Audio switch, quality picker, download list |
| `start.command` | Double-click launcher for macOS |

## Fair use

Download only what you have the right to: your own uploads, Creative Commons or public-domain videos, or short clips for personal reference. Respect each platform's terms and creators' copyright.
