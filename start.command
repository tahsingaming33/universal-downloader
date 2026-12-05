#!/bin/zsh
# Double-click to start Universal Downloader and open it in your browser.
cd "$(dirname "$0")"
exec /usr/bin/env python3 server.py --open
