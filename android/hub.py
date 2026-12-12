# SPDX-License-Identifier: GPL-2.0-only
"""The chat connections, independent of the screens.

On the phone this runs inside the background service (chat_service.py), so the
connections survive while the app is minimized and can post notifications. On
a PC (or if the service can't start) it runs inside the app itself.

The Hub holds one Session per server ("host:port"), so you can be on several
servers at once. Each Session owns one JKAClient, reconnects by itself, keeps
the recent messages so a reopened app can show them, and decides when to
notify. Every event carries the server key: emit(kind, payload, key).
"""
from __future__ import annotations

import collections
import threading
import time

from jka_chat import JKAClient, PACKET_INTERVAL, RETRY_REASONS, strip_colors

RECONNECT_DELAY_S = 15
BACKGROUND_SEND_INTERVAL = 1.0  # packets/s while minimized: enough to stay connected
HISTORY = 400
NOTIFY_LINES = 7          # lines shown in an expanded notification
STATUS_EVERY_S = 3        # the "connected" notification updates at most this often
RECORDED = {"chat", "tchat", "whisper", "sent", "print", "center", "sys", "error",
            "connected", "disconnected"}

DEFAULT_SETTINGS = {
    "show_server_msgs": True,   # server prints (duels, joins...) in the chat log
    "notify_whispers": True,    # notifications for whispers while minimized
    "notify_chat": False,       # notifications for public/team chat while minimized
    "sound_whisper": "default",  # "default" (phone default), "silent", or a sound URI
    "sound_chat": "default",
    "server_sounds": {},        # "host:port" -> {"whisper": uri, "chat": uri}
}


def key_of(server: dict) -> str:
  return f"{server['host']}:{server['port']}"


def plain(name: str) -> str:
  return strip_colors(name or "").strip()


def merged_settings(saved: dict | None) -> dict:
  s = dict(DEFAULT_SETTINGS)
  s.update({k: v for k, v in (saved or {}).items() if k in DEFAULT_SETTINGS})
  return s


def sound_for(settings: dict, server: dict | None, kind: str) -> str:
  """The sound for 'whisper' or 'chat' on this server: its own, else the default."""
  if server:
    own = settings.get("server_sounds", {}).get(key_of(server), {}).get(kind)
    if own:
      return own
  return settings.get(f"sound_{kind}") or "default"


def server_title(server: dict | None) -> str:
  if not server:
    return ""
  return plain(server.get("name") or "") or key_of(server)


class Session:
  """One server: its connection, history and notification lines."""

  def __init__(self, server: dict, name: str):
    self.key = key_of(server)
    self.server = dict(server)
    self.name = name or "Padawan"
    self.client: JKAClient | None = None
    self.user_stopped = True
    self.reconnect_timer: threading.Timer | None = None
    self.history: collections.deque = collections.deque(maxlen=HISTORY)
    self.recent: collections.deque = collections.deque(maxlen=NOTIFY_LINES)  # public chat
    self.chat_lines: collections.deque = collections.deque(maxlen=NOTIFY_LINES)  # unseen
    self.whisper_lines: dict[str, collections.deque] = {}  # sender -> conversation

  @property
  def active(self) -> bool:
    """Connected, connecting, or waiting to reconnect."""
    return self.client is not None or self.reconnect_timer is not None

  def cancel_reconnect(self):
    if self.reconnect_timer:
      self.reconnect_timer.cancel()
      self.reconnect_timer = None

  def whisper_log(self, sender: str) -> collections.deque:
    return self.whisper_lines.setdefault(plain(sender).lower(),
                                         collections.deque(maxlen=NOTIFY_LINES))


class Hub:

  def __init__(self, emit, notifier=None):
    """emit(kind, payload, key) sends an event to the screens (any thread).
    notifier: object with whisper(...), chat(...), status(...), clear() or None."""
    self.emit = emit
    self.notifier = notifier
    self.lock = threading.RLock()
    self.sessions: dict[str, Session] = {}
    self.visible = True
    self.settings = merged_settings(None)
    self.status_timer: threading.Timer | None = None
    self.status_last = 0.0

  # ----- commands from the screens -----
  def connect(self, server: dict, name: str):
    """Joins this server (others stay connected). No-op if already on it."""
    with self.lock:
      key = key_of(server)
      s = self.sessions.get(key)
      if s is None:
        s = self.sessions[key] = Session(server, name)
      elif s.active and not s.user_stopped:
        self._emit_state(s)
        return
      # a connection still saying goodbye (you just left) finishes on its own;
      # its events are ignored from now on
      s.server, s.name = dict(server), name or s.name
      s.cancel_reconnect()
      s.user_stopped = False
      self._start_client(s)

  def _start_client(self, s: Session):
    client = JKAClient(s.server["host"], s.server["port"], s.name, None)
    # events from a client that has since been replaced are ignored, so an old
    # connection's "disconnected" can never cut off the new one
    client.on_event = lambda kind, payload, c=client: self._on_client_event(s, c, kind, payload)
    if not self.visible:
      client.send_interval = BACKGROUND_SEND_INTERVAL
    s.client = client
    client.start()
    self._record(s, "sys", f"Connecting to {s.key} as {s.name}...")
    self._emit_state(s)

  def disconnect(self, key: str, wait: float = 0):
    with self.lock:
      s = self.sessions.get(key)
      if not s:
        return
      s.cancel_reconnect()
      s.user_stopped = True
      client = s.client
      if client:
        client.stop()
    if client and wait:
      client.join(wait)  # let the "disconnect" reach the server
    self._emit_state(s)

  def disconnect_all(self, wait: float = 0):
    with self.lock:
      clients = []
      for s in self.sessions.values():
        s.cancel_reconnect()
        s.user_stopped = True
        if s.client:
          s.client.stop()
          clients.append(s.client)
    deadline = time.monotonic() + wait
    for c in clients:
      c.join(max(0.0, deadline - time.monotonic()))

  def say(self, key: str, text: str, team: bool = False):
    s = self.sessions.get(key)
    if s and s.client:
      s.client.say(text, team=team)

  def tell(self, key: str, client_id: int, text: str):
    with self.lock:
      s = self.sessions.get(key)
      if not s or not s.client:
        return
      target = s.client.players().get(client_id, {}).get("name", f"#{client_id}")
      s.client.tell(client_id, text)
      # our own whisper, so a reopened app shows both sides of the conversation
      self._record(s, "sent", {"name": target, "text": text})
      s.whisper_log(target).append(f"You: {plain(text)}")

  def rename(self, key: str, name: str):
    with self.lock:
      s = self.sessions.get(key)
      name = (name or "").strip()
      if not s or not name:
        return
      s.name = name
      if s.client:
        s.client.rename(name)
      self._emit_state(s)

  def set_visible(self, visible: bool):
    with self.lock:
      self.visible = visible
      for s in self.sessions.values():
        if s.client:
          s.client.send_interval = PACKET_INTERVAL if visible else BACKGROUND_SEND_INTERVAL
        if visible:
          s.chat_lines.clear()
          s.whisper_lines.clear()
      if visible and self.notifier:
        self.notifier.clear()
    self._status_soon()

  def set_settings(self, settings: dict):
    self.settings = merged_settings(settings)

  @property
  def active(self) -> bool:
    return any(s.active for s in list(self.sessions.values()))

  @property
  def idle(self) -> bool:
    return not self.active

  def active_sessions(self) -> list[Session]:
    return [s for s in list(self.sessions.values()) if s.active]

  # ----- state for the screens -----
  def players(self, key: str) -> dict:
    s = self.sessions.get(key)
    return s.client.players() if s and s.client else {}

  def state(self, key: str) -> dict:
    s = self.sessions.get(key)
    c = s.client if s else None
    return {
        "key": key,
        "active": bool(s and s.active),
        "connected": bool(c),
        "entered": bool(c and c.entered),
        "client_num": c.client_num if c else None,
        "players": {str(k): v for k, v in self.players(key).items()},
        "server": s.server if s else None,
        "name": s.name if s else "",
    }

  def snapshot(self) -> dict:
    with self.lock:
      return {"sessions": {k: {"state": self.state(k), "history": list(s.history)}
                           for k, s in self.sessions.items()}}

  def _emit_state(self, s: Session):
    self.emit("state", self.state(s.key), s.key)
    self._status_soon()

  # ----- events from the network threads -----
  def _record(self, s: Session, kind, payload):
    if kind in RECORDED:
      s.history.append([kind, payload])
    self.emit(kind, payload, s.key)

  def _on_client_event(self, s: Session, client, kind, payload):
    with self.lock:
      if client is not s.client:
        return  # an old connection winding down
      if s.user_stopped and kind != "disconnected":
        return  # you left: it's only finishing its goodbye
      if kind == "disconnected":
        self._on_disconnected(s, payload)
        return
      self._record(s, kind, payload)
      if kind in ("connected", "players"):
        self._emit_state(s)
      if kind in ("chat", "tchat") and isinstance(payload, dict):
        team = "(team) " if kind == "tchat" else ""
        s.recent.append(f"{team}{plain(payload.get('name'))}: {plain(payload.get('text'))}")
        if not self.visible:
          self._status_soon()
      if not self.visible:
        self._maybe_notify(s, kind, payload)

  def _on_disconnected(self, s: Session, reason):
    s.client = None
    self._record(s, "disconnected", {"reason": reason or "", "user": s.user_stopped})
    if not s.user_stopped and any(r in (reason or "") for r in RETRY_REASONS):
      self._record(s, "sys", f"Reconnecting in {RECONNECT_DELAY_S}s...")
      s.reconnect_timer = threading.Timer(RECONNECT_DELAY_S, self._reconnect, args=(s,))
      s.reconnect_timer.daemon = True
      s.reconnect_timer.start()
    self._emit_state(s)

  def _reconnect(self, s: Session):
    with self.lock:
      s.reconnect_timer = None
      if not s.user_stopped and not s.client:
        self._start_client(s)

  # ----- notifications -----
  def _is_me(self, s: Session, name: str) -> bool:
    return plain(name).lower() == plain(s.name).lower()

  def _maybe_notify(self, s: Session, kind, payload):
    if not self.notifier or not isinstance(payload, dict):
      return
    sender, text = payload.get("name", ""), payload.get("text", "")
    if self._is_me(s, sender):
      return
    title = server_title(s.server)
    if kind == "whisper" and self.settings["notify_whispers"]:
      lines = s.whisper_log(sender)
      lines.append(f"{plain(sender)}: {plain(text)}")
      self.notifier.whisper(s.server, title, plain(sender), plain(text), list(lines),
                            sound_for(self.settings, s.server, "whisper"))
    elif kind in ("chat", "tchat") and self.settings["notify_chat"]:
      team = "(team) " if kind == "tchat" else ""
      s.chat_lines.append(f"{team}{plain(sender)}: {plain(text)}")
      self.notifier.chat(s.server, title, list(s.chat_lines),
                         sound_for(self.settings, s.server, "chat"))

  def _status_soon(self):
    """Refreshes the permanent 'connected' notification (throttled)."""
    if not self.notifier or self.visible:
      return
    with self.lock:
      if self.status_timer:
        return
      delay = max(0.0, STATUS_EVERY_S - (time.monotonic() - self.status_last))
      self.status_timer = threading.Timer(delay, self._post_status)
      self.status_timer.daemon = True
      self.status_timer.start()

  def _post_status(self):
    with self.lock:
      self.status_timer = None
      self.status_last = time.monotonic()
      if self.visible:
        return
      live = self.active_sessions()
      if not live:
        return
      if len(live) == 1:
        title = f"Connected to {server_title(live[0].server)}"
        lines = list(live[0].recent)
      else:
        title = f"Connected to {len(live)} servers"
        lines = []
        for s in live:
          short = server_title(s.server)[:14]
          lines += [f"[{short}] {line}" for line in list(s.recent)[-3:]]
      summary = ", ".join(server_title(s.server) for s in live)
    try:
      self.notifier.status(title, lines[-NOTIFY_LINES:] or ["No chat yet"], summary)
    except Exception:  # noqa: BLE001  (a notification problem must not stop the chat)
      pass
