#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox, ttk

import jka_chat  # jka_chat.py next to this file: the in-game chat window

try:
  import jka_update  # jka_update.py: update check / self-update
except ImportError:
  jka_update = None

# Windows fonts, with common Linux fallbacks.
MONO_FONT = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"
UI_FONT = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"

APP_NAME = "JKA Server Browser"
DEFAULT_PORT = 29070
REFRESH_INTERVAL_MS = 10000

# The preset list a new user starts with (until they add or remove a server).
DEFAULT_SERVERS = [
    {"name": "New Sith Empire", "host": "57.129.4.132", "port": 30070},
]

CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    or os.path.expanduser("~/.config"), "JKATracker"
)
CONFIG_FILE = os.path.join(CONFIG_DIR, "servers.json")

GAMETYPES = {
    "0": "Free For All",
    "1": "Holocron FFA",
    "2": "Jedi Master",
    "3": "Duel",
    "4": "Power Duel",
    "6": "Team FFA",
    "7": "Siege",
    "8": "Capture the Flag",
}

# Standard Jedi Academy / Quake 3 color palette
Q3_COLORS = {
    "0": "#666666",  # Black (lightened slightly for visibility)
    "1": "#FF3333",  # Red
    "2": "#33FF33",  # Green
    "3": "#FFFF33",  # Yellow
    "4": "#4D88FF",  # Blue
    "5": "#33FFFF",  # Cyan
    "6": "#FF33FF",  # Magenta
    "7": "#FFFFFF",  # White
    "8": "#FF9900",  # Orange (JKA specific)
    "9": "#999999",  # Gray (JKA specific)
}

DARK_BG = "#1E1E1E"


def parse_q3_segments(text: str) -> list[tuple[str, str]]:
  """Splits text into (segment, color_code) tuples based on ^0-^9 tags."""
  parts = re.split(r"(\^[0-9a-zA-Z])", text)
  current_color = "7"  # Default to white
  segments = []

  for part in parts:
    if len(part) == 2 and part.startswith("^"):
      code = part[1]
      current_color = code if code in Q3_COLORS else "7"
    elif part:
      segments.append((part, current_color))
  return segments


def strip_colors(text: str) -> str:
  return re.sub(r"\^[0-9a-zA-Z]", "", text)


def query_server(host: str, port: int, timeout: float = 3.0) -> dict:
  """Sends a UDP getstatus packet and parses the response."""
  sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  sock.settimeout(timeout)

  try:
    start = time.perf_counter()
    sock.sendto(b"\xff\xff\xff\xffgetstatus\n", (host, port))
    data, _ = sock.recvfrom(65535)
    ping_ms = int((time.perf_counter() - start) * 1000)
  finally:
    sock.close()

  lines = data.decode("latin-1", errors="replace").splitlines()
  if len(lines) < 2 or not lines[0].endswith("statusResponse"):
    raise ValueError("Invalid response from server")

  raw_vars = lines[1].lstrip("\\").split("\\")
  info = {
      raw_vars[i].lower(): raw_vars[i + 1] for i in range(0, len(raw_vars) - 1, 2)
  }

  players = []
  for line in lines[2:]:
    match = re.match(r'^(-?\d+)\s+(\d+)\s+"(.*)"$', line.strip())
    if match:
      score, ping, name = match.groups()
      players.append({
          "raw_name": name,
          "score": int(score),
          "ping": int(ping),
      })

  players.sort(key=lambda p: p["score"], reverse=True)
  return {"info": info, "players": players, "ping": ping_ms}


def parse_address(text: str) -> tuple[str, int]:
  """Parses 'host' or 'host:port' into (host, port)."""
  text = text.strip()
  if not text:
    raise ValueError("Address is empty")
  if ":" in text:
    host, port_str = text.rsplit(":", 1)
    port = int(port_str)
  else:
    host, port = text, DEFAULT_PORT
  host = host.strip()
  if not host or not 0 < port < 65536:
    raise ValueError("Invalid address")
  return host, port


def load_servers() -> list[dict]:
  try:
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
      servers = json.load(f)
    return [
        {"name": s.get("name", ""), "host": s["host"], "port": int(s["port"])}
        for s in servers
    ]
  except (OSError, ValueError, KeyError, TypeError):
    return [dict(s) for s in DEFAULT_SERVERS]


def save_servers(servers: list[dict]):
  os.makedirs(CONFIG_DIR, exist_ok=True)
  with open(CONFIG_FILE, "w", encoding="utf-8") as f:
    json.dump(servers, f, indent=2)


class AddServerDialog(tk.Toplevel):
  """Modal dialog asking for a server address and an optional name."""

  def __init__(self, parent: tk.Tk):
    super().__init__(parent)
    self.title("Add Server")
    self.resizable(False, False)
    self.transient(parent)
    self.result: dict | None = None

    frame = ttk.Frame(self, padding=12)
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text="Address (ip:port):").grid(row=0, column=0, sticky="w")
    self.var_addr = tk.StringVar()
    entry_addr = ttk.Entry(frame, textvariable=self.var_addr, width=32)
    entry_addr.grid(row=0, column=1, pady=4)

    ttk.Label(frame, text="Name (optional):").grid(row=1, column=0, sticky="w")
    self.var_name = tk.StringVar()
    ttk.Entry(frame, textvariable=self.var_name, width=32).grid(
        row=1, column=1, pady=4
    )

    ttk.Label(
        frame,
        text=f"Port defaults to {DEFAULT_PORT} if left out.",
        foreground="gray",
    ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 8))

    buttons = ttk.Frame(frame)
    buttons.grid(row=3, column=0, columnspan=2, sticky="e")
    ttk.Button(buttons, text="Add", command=self._ok).pack(side="left", padx=4)
    ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="left")

    self.bind("<Return>", lambda _e: self._ok())
    self.bind("<Escape>", lambda _e: self.destroy())

    self.update_idletasks()
    x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 3
    self.geometry(f"+{x}+{y}")

    entry_addr.focus_set()
    self.grab_set()
    self.wait_window()

  def _ok(self):
    try:
      host, port = parse_address(self.var_addr.get())
    except ValueError:
      messagebox.showerror(
          "Invalid address",
          "Enter an address like 1.2.3.4:29070",
          parent=self,
      )
      return
    self.result = {"name": self.var_name.get().strip(), "host": host, "port": port}
    self.destroy()


class JKABrowserApp:

  def __init__(self, root: tk.Tk):
    self.root = root
    self.root.title(APP_NAME)
    self.root.geometry("1000x600")
    self.root.minsize(820, 480)

    self.servers = load_servers()
    self.results: dict[str, dict] = {}  # key -> {"data": ..., "error": ...}
    self.pool = ThreadPoolExecutor(max_workers=16)
    self.pending = 0
    self.refresh_job = None
    self.chats: dict[str, jka_chat.ChatApp] = {}  # server key -> open chat

    self._build_ui()
    self._populate_list()
    if self.servers:
      self.tree.selection_set(self._key(self.servers[0]))
    self.root.protocol("WM_DELETE_WINDOW", self._on_close)
    self.refresh()
    if jka_update:
      jka_update.attach_update_button(root, self.toolbar, "browser", self._on_close)

  # ---------- helpers ----------

  @staticmethod
  def _key(server: dict) -> str:
    return f"{server['host']}:{server['port']}"

  def _server_by_key(self, key: str) -> dict | None:
    for s in self.servers:
      if self._key(s) == key:
        return s
    return None

  def _setup_color_tags(self, text_widget: tk.Text):
    """Registers ^0-^9 color tags on a Text widget."""
    for code, hex_color in Q3_COLORS.items():
      text_widget.tag_configure(f"c_{code}", foreground=hex_color)

  def _insert_colored_text(self, text_widget: tk.Text, raw_text: str):
    """Inserts Q3-colored string into a Text widget."""
    for segment, code in parse_q3_segments(raw_text):
      text_widget.insert("end", segment, f"c_{code}")

  # ---------- UI ----------

  def _build_ui(self):
    # Toolbar
    toolbar = self.toolbar = ttk.Frame(self.root, padding=(10, 8, 10, 0))
    toolbar.pack(fill="x")

    ttk.Button(toolbar, text="Add Server", command=self.add_server).pack(
        side="left"
    )
    ttk.Button(toolbar, text="Remove Server", command=self.remove_server).pack(
        side="left", padx=6
    )
    self.btn_refresh = ttk.Button(
        toolbar, text="Refresh Servers", command=self.refresh
    )
    self.btn_refresh.pack(side="left")
    ttk.Button(toolbar, text="Chat", command=self.open_chat).pack(
        side="left", padx=6
    )

    ttk.Separator(toolbar, orient="vertical").pack(
        side="left", fill="y", padx=10
    )
    ttk.Button(toolbar, text="Import...", command=self.import_servers).pack(
        side="left"
    )
    ttk.Button(toolbar, text="Export...", command=self.export_servers).pack(
        side="left", padx=6
    )

    self.lbl_footer = ttk.Label(
        toolbar,
        text=f"Auto-refreshes every {REFRESH_INTERVAL_MS // 1000}s",
        foreground="gray",
    )
    self.lbl_footer.pack(side="right")

    paned = ttk.PanedWindow(self.root, orient="horizontal")
    paned.pack(fill="both", expand=True, padx=10, pady=10)

    # ----- Left: server list -----
    list_frame = ttk.Frame(paned)
    paned.add(list_frame, weight=3)

    columns = ("name", "map", "mode", "players", "ping")
    self.tree = ttk.Treeview(
        list_frame, columns=columns, show="headings", selectmode="browse"
    )
    headings = {
        "name": ("Server", 230, "w"),
        "map": ("Map", 110, "w"),
        "mode": ("Gametype", 100, "w"),
        "players": ("Players", 60, "center"),
        "ping": ("Ping", 55, "center"),
    }
    for col, (text, width, anchor) in headings.items():
      self.tree.heading(col, text=text)
      self.tree.column(col, width=width, anchor=anchor, stretch=(col == "name"))

    self.tree.tag_configure("offline", foreground="#CC3333")
    self.tree.tag_configure("waiting", foreground="gray")

    tree_scroll = ttk.Scrollbar(
        list_frame, orient="vertical", command=self.tree.yview
    )
    self.tree.configure(yscrollcommand=tree_scroll.set)
    self.tree.pack(side="left", fill="both", expand=True)
    tree_scroll.pack(side="right", fill="y")

    self.tree.bind("<<TreeviewSelect>>", lambda _e: self._show_details())
    self.tree.bind("<Delete>", lambda _e: self.remove_server())
    self.tree.bind("<Control-c>", lambda _e: self.copy_connect())
    self.tree.bind("<Button-3>", self._on_right_click)
    self.tree.bind("<Double-1>", self._on_double_click)

    self.menu = tk.Menu(self.root, tearoff=0)
    self.menu.add_command(label="Open chat", command=self.open_chat)
    self.menu.add_separator()
    self.menu.add_command(
        label="Copy connect command", command=self.copy_connect
    )
    self.menu.add_command(label="Copy address", command=self.copy_address)
    self.menu.add_separator()
    self.menu.add_command(label="Refresh", command=self.refresh)
    self.menu.add_command(label="Remove server", command=self.remove_server)

    # ----- Right: details -----
    detail = ttk.Frame(paned)
    paned.add(detail, weight=2)

    header = tk.Frame(detail, bg=DARK_BG, padx=10, pady=8)
    header.pack(fill="x")

    self.txt_hostname = tk.Text(
        header,
        height=1,
        bg=DARK_BG,
        fg="#FFFFFF",
        bd=0,
        font=(MONO_FONT, 11, "bold"),
        wrap="none",
        cursor="arrow",
    )
    self.txt_hostname.pack(fill="x")
    self._setup_color_tags(self.txt_hostname)
    self.txt_hostname.config(state="disabled")

    status_row = tk.Frame(header, bg=DARK_BG)
    status_row.pack(fill="x")

    self.lbl_status = tk.Label(
        status_row, text="", bg=DARK_BG, fg="#AAAAAA", font=(UI_FONT, 9)
    )
    self.lbl_status.pack(side="left")

    self.btn_copy = ttk.Button(
        status_row, text="Copy connect", command=self.copy_connect
    )
    self.btn_copy.pack(side="right")

    info_box = ttk.LabelFrame(detail, text="Server Info", padding=10)
    info_box.pack(fill="x", pady=(8, 0))

    self.var_map = tk.StringVar(value="-")
    self.var_mode = tk.StringVar(value="-")
    self.var_players = tk.StringVar(value="-")
    self.var_mod = tk.StringVar(value="-")

    fields = [
        ("Map:", self.var_map, 0, 0),
        ("Gametype:", self.var_mode, 0, 2),
        ("Players:", self.var_players, 1, 0),
        ("Mod:", self.var_mod, 1, 2),
    ]
    for label_text, var, r, c in fields:
      ttk.Label(info_box, text=label_text, font=(UI_FONT, 9, "bold")).grid(
          row=r, column=c, sticky="w", padx=(0, 5), pady=2
      )
      ttk.Label(info_box, textvariable=var, width=17).grid(
          row=r, column=c + 1, sticky="w", padx=(0, 10), pady=2
      )

    notebook = ttk.Notebook(detail)
    notebook.pack(fill="both", expand=True, pady=(8, 0))

    self.txt_players = self._make_dark_text(notebook)
    notebook.add(self.txt_players.master, text="Players")
    self.txt_players.tag_configure("header", foreground="#888888")

    self.txt_vars = self._make_dark_text(notebook)
    notebook.add(self.txt_vars.master, text="Server Variables")
    self.txt_vars.tag_configure("key", foreground="#88AAFF")

    self._clear_details("Select a server")

  def _make_dark_text(self, parent) -> tk.Text:
    frame = tk.Frame(parent, bg=DARK_BG, bd=1, relief="sunken")
    text = tk.Text(
        frame,
        bg=DARK_BG,
        fg="#FFFFFF",
        bd=0,
        padx=8,
        pady=6,
        font=(MONO_FONT, 10),
        cursor="arrow",
        wrap="none",
        state="disabled",
    )
    scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    text.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    self._setup_color_tags(text)
    return text

  # ---------- server list ----------

  def _populate_list(self):
    selected = self.tree.selection()
    self.tree.delete(*self.tree.get_children())
    for s in self.servers:
      key = self._key(s)
      self.tree.insert("", "end", iid=key, values=self._row_values(s))
      self._apply_row_tag(key)
    if selected and self.tree.exists(selected[0]):
      self.tree.selection_set(selected[0])

  def _row_values(self, server: dict) -> tuple:
    key = self._key(server)
    result = self.results.get(key)
    label = server["name"] or key
    if result is None:
      return (label, "...", "", "", "")
    if result["error"]:
      return (label, "Offline", "", "", "")
    info = result["data"]["info"]
    if not server["name"]:
      label = strip_colors(info.get("sv_hostname", key)).strip() or key
    gametype_id = info.get("g_gametype", "")
    return (
        label,
        info.get("mapname", "?"),
        GAMETYPES.get(gametype_id, f"Mode {gametype_id}"),
        f"{len(result['data']['players'])}/{info.get('sv_maxclients', '?')}",
        f"{result['data']['ping']}ms",
    )

  def _apply_row_tag(self, key: str):
    result = self.results.get(key)
    if result is None:
      tags = ("waiting",)
    elif result["error"]:
      tags = ("offline",)
    else:
      tags = ()
    self.tree.item(key, tags=tags)

  def add_server(self):
    dialog = AddServerDialog(self.root)
    if not dialog.result:
      return
    key = self._key(dialog.result)
    if self._server_by_key(key):
      messagebox.showinfo(APP_NAME, f"{key} is already in the list.")
      self.tree.selection_set(key)
      self.tree.see(key)
      return
    self.servers.append(dialog.result)
    self._save()
    self._populate_list()
    self.tree.selection_set(key)
    self.tree.see(key)
    self._query_one(dialog.result)

  def remove_server(self):
    selected = self.tree.selection()
    if not selected:
      messagebox.showinfo(APP_NAME, "Select a server to remove first.")
      return
    key = selected[0]
    server = self._server_by_key(key)
    if server is None:
      return
    label = self.tree.item(key, "values")[0]
    if not messagebox.askyesno(APP_NAME, f"Remove {label} ({key})?"):
      return
    self.servers.remove(server)
    self.results.pop(key, None)
    self._save()
    self._populate_list()
    if self.servers:
      self.tree.selection_set(self._key(self.servers[0]))
    else:
      self._clear_details("No servers — click Add Server")

  def _save(self):
    try:
      save_servers(self.servers)
    except OSError as e:
      messagebox.showerror(APP_NAME, f"Could not save the server list:\n{e}")

  # ---------- clipboard ----------

  def _flash(self, message: str):
    """Shows a short message in the toolbar, then restores the hint."""
    self.lbl_footer.config(text=message, foreground="#228822")
    if getattr(self, "_flash_job", None):
      self.root.after_cancel(self._flash_job)
    self._flash_job = self.root.after(
        2500,
        lambda: self.lbl_footer.config(
            text=f"Auto-refreshes every {REFRESH_INTERVAL_MS // 1000}s",
            foreground="gray",
        ),
    )

  def _copy(self, text: str):
    self.root.clipboard_clear()
    self.root.clipboard_append(text)
    self.root.update()  # keep the clipboard after the app closes
    self._flash(f"Copied: {text}")

  def _selected_key(self) -> str | None:
    selected = self.tree.selection()
    return selected[0] if selected else None

  def copy_connect(self):
    key = self._selected_key()
    if key:
      self._copy(f"connect {key}")

  def copy_address(self):
    key = self._selected_key()
    if key:
      self._copy(key)

  # ---------- chat ----------

  def open_chat(self):
    """Opens a chat window for the selected server and joins it."""
    key = self._selected_key()
    if not key:
      messagebox.showinfo(APP_NAME, "Select a server to chat on first.")
      return
    if key in self.chats:
      self.chats[key].focus()
      return
    server = self._server_by_key(key)
    label = (server or {}).get("name") or ""
    text = f"{label} — {key}" if label else key
    window = tk.Toplevel(self.root)
    self.chats[key] = jka_chat.ChatApp(
        window, server=text, autoconnect=True,
        on_closed=lambda _app, k=key: self.chats.pop(k, None),
    )

  def _on_double_click(self, event):
    if self.tree.identify_row(event.y):
      self.open_chat()

  def _on_close(self):
    for chat in list(self.chats.values()):
      chat.close()
    self.root.destroy()

  def _on_right_click(self, event):
    row = self.tree.identify_row(event.y)
    if not row:
      return
    self.tree.selection_set(row)
    self.tree.focus(row)
    self.menu.tk_popup(event.x_root, event.y_root)

  # ---------- import / export ----------

  def export_servers(self):
    path = filedialog.asksaveasfilename(
        parent=self.root,
        title="Export server list",
        defaultextension=".json",
        initialfile="jka_servers.json",
        filetypes=[("Server list (JSON)", "*.json"), ("Text file", "*.txt")],
    )
    if not path:
      return
    try:
      with open(path, "w", encoding="utf-8") as f:
        if path.lower().endswith(".txt"):
          for s in self.servers:
            line = self._key(s)
            if s["name"]:
              line += f" {s['name']}"
            f.write(line + "\n")
        else:
          json.dump(self.servers, f, indent=2)
    except OSError as e:
      messagebox.showerror(APP_NAME, f"Could not export:\n{e}")
      return
    self._flash(f"Exported {len(self.servers)} servers")

  @staticmethod
  def _read_server_file(path: str) -> list[dict]:
    """Reads a JSON list of servers, or a text file of 'ip:port [name]' lines."""
    with open(path, "r", encoding="utf-8-sig") as f:
      content = f.read()

    servers = []
    try:
      data = json.loads(content)
    except ValueError:
      data = None

    if data is not None:
      if isinstance(data, dict):
        data = data.get("servers", [])
      for item in data:
        if isinstance(item, str):
          host, port = parse_address(item)
          servers.append({"name": "", "host": host, "port": port})
        elif isinstance(item, dict) and "host" in item:
          servers.append({
              "name": str(item.get("name", "")),
              "host": str(item["host"]),
              "port": int(item.get("port", DEFAULT_PORT)),
          })
      return servers

    for line in content.splitlines():
      line = line.strip()
      if not line or line.startswith(("#", "//")):
        continue
      if line.lower().startswith("connect "):
        line = line[8:].strip()
      addr, _, name = line.partition(" ")
      host, port = parse_address(addr)
      servers.append({"name": name.strip(), "host": host, "port": port})
    return servers

  def import_servers(self):
    path = filedialog.askopenfilename(
        parent=self.root,
        title="Import server list",
        filetypes=[
            ("Server lists", "*.json *.txt"),
            ("All files", "*.*"),
        ],
    )
    if not path:
      return
    try:
      imported = self._read_server_file(path)
    except (OSError, ValueError, TypeError) as e:
      messagebox.showerror(APP_NAME, f"Could not read that file:\n{e}")
      return

    added = []
    seen = {self._key(s) for s in self.servers}
    for s in imported:
      key = self._key(s)
      if key not in seen:
        seen.add(key)
        added.append(s)
    skipped = len(imported) - len(added)

    if added:
      self.servers.extend(added)
      self._save()
      self._populate_list()
      for s in added:
        self._query_one(s)

    msg = f"Added {len(added)} server(s)."
    if skipped:
      msg += f"\n{skipped} already in the list were skipped."
    messagebox.showinfo(APP_NAME, msg)

  # ---------- querying ----------

  def refresh(self):
    if self.refresh_job is not None:
      self.root.after_cancel(self.refresh_job)
      self.refresh_job = None
    if not self.servers:
      self._schedule_next()
      return
    self.btn_refresh.config(state="disabled")
    self.pending = len(self.servers)
    for s in list(self.servers):
      self._query_one(s, counted=True)

  def _query_one(self, server: dict, counted: bool = False):
    def work():
      try:
        data = query_server(server["host"], server["port"])
        result = {"data": data, "error": None}
      except (socket.timeout, TimeoutError):
        result = {"data": None, "error": "no response"}
      except (ConnectionResetError, ConnectionRefusedError):
        result = {"data": None, "error": "port closed"}
      except socket.gaierror:
        result = {"data": None, "error": "unknown host"}
      except Exception as e:  # noqa: BLE001 - show any failure as offline
        result = {"data": None, "error": str(e) or e.__class__.__name__}
      self.root.after(0, self._on_result, server, result, counted)

    self.pool.submit(work)

  def _on_result(self, server: dict, result: dict, counted: bool):
    key = self._key(server)
    if self._server_by_key(key) is not None:
      self.results[key] = result
      if self.tree.exists(key):
        self.tree.item(key, values=self._row_values(server))
        self._apply_row_tag(key)
      selected = self.tree.selection()
      if selected and selected[0] == key:
        self._show_details()
    if counted:
      self.pending -= 1
      if self.pending <= 0:
        self.btn_refresh.config(state="normal")
        self._schedule_next()

  def _schedule_next(self):
    self.refresh_job = self.root.after(REFRESH_INTERVAL_MS, self.refresh)

  # ---------- details pane ----------

  def _set_text(self, widget: tk.Text):
    widget.config(state="normal")
    widget.delete("1.0", "end")

  def _clear_details(self, message: str, status: str = "", color: str = "#AAAAAA"):
    self._set_text(self.txt_hostname)
    self.txt_hostname.insert("1.0", message, "c_7")
    self.txt_hostname.config(state="disabled")
    self.lbl_status.config(text=status, fg=color)
    for var in (self.var_map, self.var_mode, self.var_players, self.var_mod):
      var.set("-")
    for widget in (self.txt_players, self.txt_vars):
      self._set_text(widget)
      widget.config(state="disabled")

  def _show_details(self):
    selected = self.tree.selection()
    if not selected:
      return
    key = selected[0]
    server = self._server_by_key(key)
    if server is None:
      return
    result = self.results.get(key)

    if result is None:
      self._clear_details("Querying...", key)
      return
    if result["error"]:
      self._clear_details(
          server["name"] or "Server Offline / Unreachable",
          f"Offline • {key} ({result['error']})",
          "#FF5555",
      )
      self._set_text(self.txt_hostname)
      self.txt_hostname.insert("1.0", "Server Offline / Unreachable", "c_1")
      self.txt_hostname.config(state="disabled")
      return

    info = result["data"]["info"]
    players = result["data"]["players"]

    self._set_text(self.txt_hostname)
    self._insert_colored_text(
        self.txt_hostname, info.get("sv_hostname", "Unknown Server")
    )
    self.txt_hostname.config(state="disabled")

    self.lbl_status.config(
        text=f"Online • {key} • {result['data']['ping']}ms", fg="#55FF55"
    )
    gametype_id = info.get("g_gametype", "")
    self.var_map.set(info.get("mapname", "Unknown"))
    self.var_mode.set(GAMETYPES.get(gametype_id, f"Mode {gametype_id}"))
    self.var_players.set(f"{len(players)} / {info.get('sv_maxclients', '?')}")
    self.var_mod.set(info.get("gamename", "basejka"))

    # Players tab (keep the scroll position across auto-refreshes)
    yview = self.txt_players.yview()[0]
    self._set_text(self.txt_players)
    self.txt_players.insert(
        "end", f"{'SCORE':<7} {'PING':<8} PLAYER NAME\n", "header"
    )
    self.txt_players.insert("end", "-" * 48 + "\n", "header")
    if not players:
      self.txt_players.insert("end", "No players online\n", "header")
    for p in players:
      ping_str = "BOT" if p["ping"] == 0 else f"{p['ping']}ms"
      self.txt_players.insert("end", f"{p['score']:<7} {ping_str:<8} ", "c_7")
      self._insert_colored_text(self.txt_players, p["raw_name"])
      self.txt_players.insert("end", "\n")
    self.txt_players.yview_moveto(yview)
    self.txt_players.config(state="disabled")

    # Server variables tab
    yview = self.txt_vars.yview()[0]
    self._set_text(self.txt_vars)
    width = max((len(k) for k in info), default=0) + 2
    for k in sorted(info):
      self.txt_vars.insert("end", f"{k:<{width}}", "key")
      self._insert_colored_text(self.txt_vars, info[k])
      self.txt_vars.insert("end", "\n")
    self.txt_vars.yview_moveto(yview)
    self.txt_vars.config(state="disabled")


if __name__ == "__main__":
  root = tk.Tk()
  app = JKABrowserApp(root)
  root.mainloop()
