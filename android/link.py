# SPDX-License-Identifier: GPL-2.0-only
"""How the chat screen talks to the Hub (hub.py).

LocalLink: the Hub runs inside the app (PC, or when the service can't start).
RemoteLink / LinkServer: the Hub runs in the background service; the two talk
over a TCP socket on 127.0.0.1 with one JSON object per line. The service writes
its port and a random token to a file in the app's private folder; a client
must send that token first, so other apps on the phone can't use the link.

Both links offer the same methods and call on_event(kind, payload) with the
Hub's events, plus "snapshot" (after sync()) and "link_lost".
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import threading

from hub import Hub

LINK_FILE = "chat_link.json"


def _int_keys(players: dict) -> dict:
  return {int(k): v for k, v in (players or {}).items()}


class _StateMixin:
  """Players / ids as last reported by the Hub (same names as JKAClient)."""
  _state: dict

  def players(self) -> dict:
    return _int_keys(self._state.get("players"))

  @property
  def client_num(self):
    return self._state.get("client_num")

  @property
  def entered(self) -> bool:
    return bool(self._state.get("entered"))

  @property
  def active(self) -> bool:
    return bool(self._state.get("active"))


class LocalLink(_StateMixin):

  def __init__(self, on_event, notifier=None):
    self.on_event = on_event
    self._state: dict = {}
    self.hub = Hub(self._emit, notifier)
    self._state = self.hub.state()

  def _emit(self, kind, payload):
    if kind == "state":
      self._state = payload
    self.on_event(kind, payload)

  def connect(self, server, name):
    self.hub.connect(server, name)

  def disconnect(self, wait: float = 0):
    self.hub.disconnect(wait)

  def say(self, text, team=False):
    self.hub.say(text, team)

  def tell(self, client_id, text):
    self.hub.tell(client_id, text)

  def rename(self, name):
    self.hub.rename(name)

  def set_visible(self, visible):
    self.hub.set_visible(visible)

  def set_settings(self, settings):
    self.hub.set_settings(settings)

  def sync(self):
    snap = self.hub.snapshot()
    self._state = snap["state"]
    self.on_event("snapshot", snap)

  def players(self) -> dict:  # live from the client, not the last event
    return self.hub.players()

  def close(self):
    pass


class RemoteLink(_StateMixin):

  def __init__(self, folder: str, on_event, timeout: float = 2.0):
    """Raises OSError if the service isn't running (no file / refused)."""
    with open(os.path.join(folder, LINK_FILE), encoding="utf-8") as f:
      info = json.load(f)
    self.on_event = on_event
    self._state: dict = {}
    self._send_lock = threading.Lock()
    self.sock = socket.create_connection(("127.0.0.1", int(info["port"])), timeout)
    self.sock.settimeout(None)
    self._send({"op": "auth", "token": info["token"]})
    self.closed = False
    threading.Thread(target=self._reader, daemon=True).start()

  def _send(self, obj):
    data = (json.dumps(obj) + "\n").encode("utf-8")
    with self._send_lock:
      self.sock.sendall(data)

  def _cmd(self, op, **kw):
    try:
      self._send({"op": op, **kw})
    except OSError:
      self._lost()

  def _reader(self):
    buf = b""
    try:
      while True:
        chunk = self.sock.recv(65536)
        if not chunk:
          break
        buf += chunk
        while b"\n" in buf:
          line, buf = buf.split(b"\n", 1)
          msg = json.loads(line)
          kind, payload = msg.get("ev"), msg.get("p")
          if kind == "state":
            self._state = payload
          elif kind == "snapshot":
            self._state = payload["state"]
          self.on_event(kind, payload)
    except (OSError, ValueError):
      pass
    self._lost()

  def _lost(self):
    if not self.closed:
      self.closed = True
      self._state = {}
      self.on_event("link_lost", None)

  def connect(self, server, name):
    self._cmd("connect", server=server, name=name)

  def disconnect(self, wait: float = 0):
    self._cmd("disconnect")

  def say(self, text, team=False):
    self._cmd("say", text=text, team=team)

  def tell(self, client_id, text):
    self._cmd("tell", cid=client_id, text=text)

  def rename(self, name):
    self._cmd("rename", name=name)

  def set_visible(self, visible):
    self._cmd("visible", value=bool(visible))

  def set_settings(self, settings):
    self._cmd("settings", value=settings)

  def sync(self):
    self._cmd("sync")

  def close(self):
    self.closed = True
    try:
      self.sock.close()
    except OSError:
      pass


class LinkServer:
  """Runs in the service: serves the Hub to the app over 127.0.0.1."""

  def __init__(self, hub_factory, folder: str):
    """hub_factory(emit) -> Hub. Writes the port/token file into folder."""
    self.token = secrets.token_hex(16)
    self.clients: list[socket.socket] = []
    self.lock = threading.Lock()
    self.hub = hub_factory(self.broadcast)
    self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self.srv.bind(("127.0.0.1", 0))
    self.srv.listen(4)
    self.path = os.path.join(folder, LINK_FILE)
    tmp = self.path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
      json.dump({"port": self.srv.getsockname()[1], "token": self.token}, f)
    os.replace(tmp, self.path)
    threading.Thread(target=self._accept, daemon=True).start()

  def broadcast(self, kind, payload):
    data = (json.dumps({"ev": kind, "p": payload}) + "\n").encode("utf-8")
    with self.lock:
      for c in list(self.clients):
        try:
          c.sendall(data)
        except OSError:
          self.clients.remove(c)

  def _accept(self):
    while True:
      try:
        conn, _ = self.srv.accept()
      except OSError:
        return
      threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

  def _serve(self, conn: socket.socket):
    buf, authed = b"", False
    try:
      while True:
        chunk = conn.recv(65536)
        if not chunk:
          break
        buf += chunk
        while b"\n" in buf:
          line, buf = buf.split(b"\n", 1)
          msg = json.loads(line)
          if not authed:
            if msg.get("op") != "auth" or not secrets.compare_digest(
                str(msg.get("token", "")), self.token):
              return
            authed = True
            with self.lock:
              self.clients.append(conn)
            continue
          self._dispatch(conn, msg)
    except (OSError, ValueError):
      pass
    finally:
      with self.lock:
        if conn in self.clients:
          self.clients.remove(conn)
      try:
        conn.close()
      except OSError:
        pass

  def _dispatch(self, conn, msg):
    op, hub = msg.get("op"), self.hub
    if op == "connect":
      hub.connect(msg["server"], msg.get("name", ""))
    elif op == "disconnect":
      hub.disconnect()
    elif op == "say":
      hub.say(msg.get("text", ""), bool(msg.get("team")))
    elif op == "tell":
      hub.tell(int(msg["cid"]), msg.get("text", ""))
    elif op == "rename":
      hub.rename(msg.get("name", ""))
    elif op == "visible":
      hub.set_visible(bool(msg.get("value")))
    elif op == "settings":
      hub.set_settings(msg.get("value") or {})
    elif op == "sync":
      data = (json.dumps({"ev": "snapshot", "p": hub.snapshot()}) + "\n").encode("utf-8")
      with self.lock:
        conn.sendall(data)

  @property
  def ui_attached(self) -> bool:
    with self.lock:
      return bool(self.clients)

  def close(self):
    try:
      self.srv.close()
    except OSError:
      pass
    try:
      os.remove(self.path)
    except OSError:
      pass
