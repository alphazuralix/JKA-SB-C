#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Update check and self-update for the desktop apps.

On start the app reads this repository's latest GitHub release (one request to
api.github.com). If it is newer than APP_VERSION, a blue "Update" button shows.

- Built programs (.exe on Windows, the Linux binaries) can update themselves:
  download the matching file from the release, check it against the release's
  SHA256SUMS.txt, swap it in place of the running program and restart.
- Run from the Python scripts (git clone), the button opens the release page;
  `git pull` updates the scripts.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import ssl
import subprocess
import sys
import tarfile
import threading
import urllib.request

APP_VERSION = "1.3.0"
REPO = "alphazuralix/JKA-SB-C"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"

CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    or os.path.expanduser("~/.config"), "JKATracker"
)
UPDATE_FILE = os.path.join(CONFIG_DIR, "update.json")

# Release file per app and platform. On Linux both programs are in one archive.
WINDOWS_ASSETS = {"browser": "JKA-Server-Browser.exe", "chat": "JKA-Chat.exe"}
LINUX_ARCHIVE = "jka-tools-linux-x86_64.tar.gz"
LINUX_MEMBERS = {"browser": "JKA-Server-Browser", "chat": "JKA-Chat"}
USER_AGENT = "JKA-Tools-Updater"


# ---------------------------------------------------------------------------
# checking
# ---------------------------------------------------------------------------
def version_tuple(text: str) -> tuple[int, ...]:
  """'v1.10.2' -> (1, 10, 2); anything unparsable -> ()."""
  m = re.match(r"v?(\d+(?:\.\d+)*)", (text or "").strip())
  return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def _ssl_context() -> ssl.SSLContext:
  try:
    import certifi  # present in some installs; the system store works otherwise
    return ssl.create_default_context(cafile=certifi.where())
  except ImportError:
    return ssl.create_default_context()


def _get(url: str, timeout: float = 20, accept: str = "*/*"):
  req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
  return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())


def fetch_latest(timeout: float = 10) -> dict | None:
  """The newest published release as {'version', 'page', 'assets': {name: url}},
  or None on any error (offline, rate limit, ...)."""
  try:
    with _get(API_LATEST, timeout, "application/vnd.github+json") as r:
      data = json.load(r)
  except Exception:  # noqa: BLE001
    return None
  tag = data.get("tag_name", "")
  if not version_tuple(tag) or data.get("draft") or data.get("prerelease"):
    return None
  return {
      "version": tag.lstrip("v"),
      "page": data.get("html_url") or RELEASES_PAGE,
      "assets": {a.get("name", ""): a.get("browser_download_url", "")
                 for a in data.get("assets", [])},
  }


def is_newer(release: dict | None) -> bool:
  return bool(release) and version_tuple(release["version"]) > version_tuple(APP_VERSION)


def load_skipped() -> str:
  try:
    with open(UPDATE_FILE, encoding="utf-8") as f:
      return json.load(f).get("skip", "")
  except (OSError, ValueError, AttributeError):
    return ""


def save_skipped(version: str):
  try:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(UPDATE_FILE, "w", encoding="utf-8") as f:
      json.dump({"skip": version}, f)
  except OSError:
    pass


# ---------------------------------------------------------------------------
# self-update (built programs only)
# ---------------------------------------------------------------------------
def running_program() -> str | None:
  """Path of the running .exe / binary, or None when run as a Python script."""
  if getattr(sys, "frozen", False):
    return os.path.abspath(sys.executable)
  return None


def can_self_update(app: str, release: dict) -> bool:
  exe = running_program()
  if not exe or not os.access(os.path.dirname(exe), os.W_OK):
    return False
  needed = _asset_name(app)
  return bool(needed) and needed in release["assets"] and "SHA256SUMS.txt" in release["assets"]


def _asset_name(app: str) -> str | None:
  if sys.platform == "win32":
    return WINDOWS_ASSETS.get(app)
  if sys.platform.startswith("linux") and app in LINUX_MEMBERS:
    return LINUX_ARCHIVE
  return None


def _download(url: str, progress=None) -> bytes:
  with _get(url, timeout=60) as r:
    total = int(r.headers.get("Content-Length") or 0)
    buf = io.BytesIO()
    while True:
      chunk = r.read(64 * 1024)
      if not chunk:
        break
      buf.write(chunk)
      if progress and total:
        progress(buf.tell() / total)
  return buf.getvalue()


def cleanup_old():
  """Removes the previous program left behind by an update (call at start)."""
  exe = running_program()
  if exe and os.path.exists(exe + ".old"):
    try:
      os.remove(exe + ".old")
    except OSError:
      pass  # the old one may still be closing; next start removes it


def self_update(app: str, release: dict, progress=None) -> str:
  """Downloads and installs the release's program in place of the running one.

  Returns the program path to restart. Raises RuntimeError with a readable
  message on any problem (the running program is left as it was).
  """
  exe = running_program()
  name = _asset_name(app)
  if not exe or not name:
    raise RuntimeError("This copy can't update itself.")
  try:
    sums = _download(release["assets"]["SHA256SUMS.txt"]).decode("utf-8", "replace")
    data = _download(release["assets"][name], progress)
  except Exception as e:  # noqa: BLE001
    raise RuntimeError(f"Download failed: {e}") from e

  expected = None
  for line in sums.splitlines():
    parts = line.split()
    if len(parts) == 2 and parts[1].lstrip("*") == name:
      expected = parts[0].lower()
  if not expected or hashlib.sha256(data).hexdigest() != expected:
    raise RuntimeError("The download doesn't match the release's SHA256SUMS.txt; "
                       "nothing was changed.")

  if name == LINUX_ARCHIVE:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
      member = tar.extractfile(LINUX_MEMBERS[app])
      if member is None:
        raise RuntimeError(f"{LINUX_MEMBERS[app]} is missing from {name}.")
      data = member.read()

  new, old = exe + ".new", exe + ".old"
  try:
    with open(new, "wb") as f:
      f.write(data)
    if not sys.platform == "win32":
      os.chmod(new, 0o755)
    if os.path.exists(old):
      os.remove(old)
    os.replace(exe, old)  # a running program can be renamed, not overwritten
    try:
      os.replace(new, exe)
    except OSError:
      os.replace(old, exe)  # put the running one back
      raise
  except OSError as e:
    try:
      os.remove(new)
    except OSError:
      pass
    raise RuntimeError(f"Couldn't replace the program: {e}") from e
  return exe


def restart(exe: str):
  """Starts the updated program as a fresh, independent process."""
  env = dict(os.environ)
  # PyInstaller one-file programs pass state to their children through the
  # environment; the new program must start clean.
  env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
  for key in list(env):
    if key.startswith("_PYI_") or key == "_MEIPASS2":
      env.pop(key)
  kwargs = {"env": env, "cwd": os.path.dirname(exe), "close_fds": True}
  if sys.platform == "win32":
    kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED | NEW_PROCESS_GROUP
  else:
    kwargs["start_new_session"] = True
  subprocess.Popen([exe], **kwargs)  # noqa: S603


# ---------------------------------------------------------------------------
# Tk button + dialog
# ---------------------------------------------------------------------------
def attach_update_button(root, parent, app: str, before_restart, delay_ms: int = 2000):
  """Checks for an update in the background; if there is one, packs a blue
  button on the right of `parent`. before_restart() must close the app."""
  import tkinter as tk

  cleanup_old()
  result: dict = {}

  def work():
    result["release"] = fetch_latest()

  def poll(thread):
    if thread.is_alive():
      root.after(300, poll, thread)
      return
    rel = result.get("release")
    if not is_newer(rel) or load_skipped() == rel["version"]:
      return
    btn = tk.Button(parent, text=f"⬆ Update to v{rel['version']}",
                    bg="#2a62c9", fg="white", activebackground="#3b74db",
                    activeforeground="white", relief="flat", padx=10,
                    cursor="hand2")
    btn.config(command=lambda: UpdateDialog(root, app, rel, btn, before_restart))
    btn.pack(side="right", padx=(0, 8))

  def start():
    t = threading.Thread(target=work, daemon=True)
    t.start()
    root.after(300, poll, t)

  root.after(delay_ms, start)


class UpdateDialog:

  def __init__(self, root, app: str, release: dict, button, before_restart):
    import tkinter as tk
    from tkinter import ttk

    self.root, self.app, self.release = root, app, release
    self.button, self.before_restart = button, before_restart
    self.win = win = tk.Toplevel(root)
    win.title("Update available")
    win.resizable(False, False)
    win.transient(root)
    frm = ttk.Frame(win, padding=16)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text=f"Version {release['version']} is out (you have {APP_VERSION}).",
              font=("TkDefaultFont", 10, "bold")).pack(anchor="w")
    self.self_update = can_self_update(app, release)
    hint = ("Update now downloads it, checks it against the release's checksums,\n"
            "replaces this program and restarts it. Open chats will disconnect."
            if self.self_update else
            "Open the release page to download it.\n"
            "(Running from the Python scripts? Use  git pull  in the folder.)")
    ttk.Label(frm, text=hint, foreground="gray").pack(anchor="w", pady=(6, 10))
    self.progress = ttk.Progressbar(frm, length=360, maximum=1.0)
    self.lbl = ttk.Label(frm, text="")
    btns = ttk.Frame(frm)
    btns.pack(fill="x")
    if self.self_update:
      self.btn_go = ttk.Button(btns, text="Update now", command=self.start)
      self.btn_go.pack(side="left")
    ttk.Button(btns, text="Release page", command=self.open_page).pack(side="left", padx=6)
    ttk.Button(btns, text="Skip this version", command=self.skip).pack(side="left")
    ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
    win.grab_set()

  def open_page(self):
    import webbrowser
    webbrowser.open(self.release["page"])

  def skip(self):
    save_skipped(self.release["version"])
    self.button.destroy()
    self.win.destroy()

  def start(self):
    self.btn_go.config(state="disabled")
    self.progress.pack(anchor="w", pady=(10, 0))
    self.lbl.pack(anchor="w")
    self.lbl.config(text="Downloading...")
    state: dict = {"p": 0.0}

    def work():
      try:
        state["exe"] = self_update(self.app, self.release,
                                   lambda p: state.__setitem__("p", p))
      except RuntimeError as e:
        state["error"] = str(e)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    self.root.after(100, self.poll, t, state)

  def poll(self, thread, state):
    if not self.win.winfo_exists():
      return
    self.progress["value"] = state["p"]
    if thread.is_alive():
      self.root.after(100, self.poll, thread, state)
      return
    if "error" in state:
      self.lbl.config(text=state["error"], foreground="#cc3333")
      self.btn_go.config(state="normal")
      return
    self.lbl.config(text="Installed. Restarting...")
    try:
      restart(state["exe"])
    except OSError as e:
      self.lbl.config(text=f"Updated; please start it again ({e}).")
      return
    self.root.after(300, self.before_restart)
