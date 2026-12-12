# SPDX-License-Identifier: GPL-2.0-only
"""The chat connection, independent of the screens.

On the phone this runs inside the background service (chat_service.py), so the
connection survives while the app is minimized and can post notifications. On a
PC (or if the service can't start) it runs inside the app itself.

The Hub owns one JKAClient, reconnects by itself, keeps the recent messages so a
reopened app can show them, and decides when to notify.
"""
from __future__ import annotations

import collections
import threading

from jka_chat import JKAClient, PACKET_INTERVAL, RETRY_REASONS, strip_colors

RECONNECT_DELAY_S = 15
BACKGROUND_SEND_INTERVAL = 1.0  # packets/s while minimized: enough to stay connected
HISTORY = 400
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


class Hub:

  def __init__(self, emit, notifier=None):
    """emit(kind, payload) sends an event to the screens (any thread).
    notifier: object with whisper(...), chat(...), clear() or None."""
    self.emit = emit
    self.notifier = notifier
    self.lock = threading.RLock()
    self.client: JKAClient | None = None
    self.server: dict | None = None
    self.name = "Padawan"
    self.user_stopped = True
    self.reconnect_timer: threading.Timer | None = None
    self.history: collections.deque = collections.deque(maxlen=HISTORY)
    self.visible = True
    self.settings = merged_settings(None)
    self.unseen: dict[str, int] = {}

  # ----- commands from the screens -----
  def connect(self, server: dict, name: str):
    with self.lock:
      self._cancel_reconnect()
      if self.client:
        self.user_stopped = True
        self.client.stop()
      if not self.server or key_of(self.server) != key_of(server):
        self.history.clear()
      self.server, self.name = dict(server), name or "Padawan"
      self.user_stopped = False
      self._start_client()

  def _start_client(self):
    self.client = JKAClient(self.server["host"], self.server["port"], self.name,
                            self._on_client_event)
    if not self.visible:
      self.client.send_interval = BACKGROUND_SEND_INTERVAL
    self.client.start()
    self._record("sys", f"Connecting to {key_of(self.server)} as {self.name}...")
    self._emit_state()

  def disconnect(self, wait: float = 0):
    with self.lock:
      self._cancel_reconnect()
      self.user_stopped = True
      client = self.client
      if client:
        client.stop()
    if client and wait:
      client.join(wait)  # let the "disconnect" reach the server
    self._emit_state()

  def say(self, text: str, team: bool = False):
    if self.client:
      self.client.say(text, team=team)

  def tell(self, client_id: int, text: str):
    with self.lock:
      if not self.client:
        return
      target = self.client.players().get(client_id, {}).get("name", f"#{client_id}")
      self.client.tell(client_id, text)
      # our own whisper, so a reopened app shows both sides of the conversation
      self._record("sent", {"name": target, "text": text})

  def rename(self, name: str):
    with self.lock:
      name = (name or "").strip()
      if not name:
        return
      self.name = name
      if self.client:
        self.client.rename(name)
      self._emit_state()

  def set_visible(self, visible: bool):
    with self.lock:
      self.visible = visible
      if self.client:
        self.client.send_interval = PACKET_INTERVAL if visible else BACKGROUND_SEND_INTERVAL
      if visible:
        self.unseen.clear()
        if self.notifier:
          self.notifier.clear()

  def set_settings(self, settings: dict):
    self.settings = merged_settings(settings)

  @property
  def active(self) -> bool:
    """Connected, connecting, or waiting to reconnect."""
    return self.client is not None or self.reconnect_timer is not None

  @property
  def idle(self) -> bool:
    return not self.active

  # ----- state for the screens -----
  def players(self) -> dict:
    return self.client.players() if self.client else {}

  def state(self) -> dict:
    c = self.client
    return {
        "active": self.active,
        "connected": bool(c),
        "entered": bool(c and c.entered),
        "client_num": c.client_num if c else None,
        "players": {str(k): v for k, v in self.players().items()},
        "server": self.server,
        "name": self.name,
    }

  def snapshot(self) -> dict:
    with self.lock:
      return {"state": self.state(), "history": list(self.history)}

  def _emit_state(self):
    self.emit("state", self.state())

  # ----- events from the network thread -----
  def _record(self, kind, payload):
    if kind in RECORDED:
      self.history.append([kind, payload])
    self.emit(kind, payload)

  def _on_client_event(self, kind, payload):
    with self.lock:
      if kind == "disconnected":
        self._on_disconnected(payload)
        return
      self._record(kind, payload)
      if kind in ("connected", "players"):
        self._emit_state()
      if not self.visible:
        self._maybe_notify(kind, payload)

  def _on_disconnected(self, reason):
    self.client = None
    self._record("disconnected", {"reason": reason or "", "user": self.user_stopped})
    if not self.user_stopped and any(r in (reason or "") for r in RETRY_REASONS):
      self._record("sys", f"Reconnecting in {RECONNECT_DELAY_S}s...")
      self.reconnect_timer = threading.Timer(RECONNECT_DELAY_S, self._reconnect)
      self.reconnect_timer.daemon = True
      self.reconnect_timer.start()
    self._emit_state()

  def _reconnect(self):
    with self.lock:
      self.reconnect_timer = None
      if not self.user_stopped and self.server and not self.client:
        self._start_client()

  def _cancel_reconnect(self):
    if self.reconnect_timer:
      self.reconnect_timer.cancel()
      self.reconnect_timer = None

  # ----- notifications -----
  def _is_me(self, name: str) -> bool:
    return plain(name).lower() == plain(self.name).lower()

  def _maybe_notify(self, kind, payload):
    if not self.notifier or not isinstance(payload, dict):
      return
    sender, text = payload.get("name", ""), payload.get("text", "")
    if self._is_me(sender):
      return
    title = (self.server or {}).get("name") or (key_of(self.server) if self.server else "")
    if kind == "whisper" and self.settings["notify_whispers"]:
      self.notifier.whisper(self.server, title, plain(sender), plain(text),
                            sound_for(self.settings, self.server, "whisper"))
    elif kind in ("chat", "tchat") and self.settings["notify_chat"]:
      k = key_of(self.server)
      self.unseen[k] = self.unseen.get(k, 0) + 1
      prefix = "(team) " if kind == "tchat" else ""
      self.notifier.chat(self.server, title, f"{prefix}{plain(sender)}: {plain(text)}",
                         self.unseen[k], sound_for(self.settings, self.server, "chat"))
