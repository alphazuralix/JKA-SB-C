#!/bin/sh
# Starts JKA Server Browser from source. Needs python3 (3.8+) with Tk.
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is not installed. See README.md." >&2
  exit 1
fi
if ! python3 -c "import tkinter" >/dev/null 2>&1; then
  echo "Tk for Python is missing. Install it, e.g.:" >&2
  echo "  Debian/Ubuntu/Mint: sudo apt install python3-tk" >&2
  echo "  Fedora:             sudo dnf install python3-tkinter" >&2
  echo "  Arch/Manjaro:       sudo pacman -S tk" >&2
  exit 1
fi
exec python3 jka_server_browser.py "$@"
