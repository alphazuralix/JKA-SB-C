# SPDX-License-Identifier: GPL-2.0-only
"""How the chat screens talk to the Hub (hub.py).

LocalLink: the Hub runs inside the app (PC, or when the service can't start).
RemoteLink / LinkServer: the Hub runs in the background service; the two talk
over a TCP socket on 127.0.0.1 with one JSON object per line. The service writes
its port and a random token to a file in the app's private folder; a client
must send that token first, so other apps on the phone can't use the link.

Both links offer the same methods and call on_event(kind, payload, key) with
the Hub's events (key = "host:port" of the server), plus "snapshot" (after
sync(), key None) and "link_lost" (key None). link.view(key) gives one
server's connection with the same names as a JKAClient (say, tell, players(),
client_num, entered, rename).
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


class ServerView:
  """One server's connection through a link."""

  def __init__(self, link, key: str):
    self.link, self.key = link, key

  def _st(self) -> dict:
    return self.link.states.get(self.key) or {}

  def players(self) -> dict:
    return self.link.players(self.key)

  @property
  def client_num(self):
    return self._st().get("client_num")

  @property
  def entered(self) -> bool:
    return bool(self._st().get("entered"))

  @property
  def active(self) -> bool:
    return bool(self._st().get("active"))

  def say(self, text, team=False):
    self.link.say(self.key, text, team)

  def tell(self, client_id, text):
    if client_id is not None:
      self.link.tell(self.key, int(client_id), text)

  def rename(self, name):
    self.link.rename(self.key, name)

  def disconnect(self, wait: float = 0):
    self.link.disconnect(self.key, wait)


class _Base:
  states: dict

  def _track(self, kind, payload, key):
    if kind == "state" and key:
      self.states[key] = payload
    elif kind == "snapshot":
      self.states = {k: v.get("state") or {} for k, v in
                     (payload.get("sessions") or {}).items()}

  def view(self, key: str) -> ServerView:
    return ServerView(self, key)

  def active(self, key: str) -> bool:
    return bool((self.states.get(key) or {}).get("active"))

  def active_keys(self) -> list[str]:
    return [k for k, st in self.states.items() if st.get("active")]

  def players(self, key: str) -> dict:
    return _int_keys((self.states.get(key) or {}).get("players"))


class LocalLink(_Base):

  def __init__(self, on_event, notifier=None):
    self.on_event = on_event
    self.states: dict = {}
    self.hub = Hub(self._emit, notifier)

  def _emit(self, kind, payload, key=None):
    self._track(kind, payload, key)
    self.on_event(kind, payload, key)

  def connect(self, server, name):
    self.hub.connect(server, name)

  def disconnect(self, key, wait: float = 0):
    self.hub.disconnect(key, wait)

  def disconnect_all(self, wait: float = 0):
    self.hub.disconnect_all(wait)

  def say(self, key, text, team=False):
    self.hub.say(key, text, team)

  def tell(self, key, client_id, text):
    self.hub.tell(key, client_id, text)

  def rename(self, key, name):
    self.hub.rename(key, name)

  def set_visible(self, visible):
    self.hub.set_visible(visible)

  def set_settings(self, settings):
    self.hub.set_settings(settings)

  def sync(self):
    self._emit("snapshot", self.hub.snapshot())

  def players(self, key) -> dict:  # live from the client, not the last event
    return self.hub.players(key)

  def close(self):
    pass


class RemoteLink(_Base):

  def __init__(self, folder: str, on_event, timeout: float = 2.0):
    """Raises OSError if the service isn't running (no file / refused)."""
    with open(os.path.join(folder, LINK_FILE), encoding="utf-8") as f:
      info = json.load(f)
    self.on_event = on_event
    self.states: dict = {}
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
          kind, payload, key = msg.get("ev"), msg.get("p"), msg.get("k")
          self._track(kind, payload, key)
          self.on_event(kind, payload, key)
    except (OSError, ValueError):
      pass
    self._lost()

  def _lost(self):
    if not self.closed:
      self.closed = True
      self.states = {}
      self.on_event("link_lost", None, None)

  def connect(self, server, name):
    self._cmd("connect", server=server, name=name)

  def disconnect(self, key, wait: float = 0):
    self._cmd("disconnect", key=key)

  def disconnect_all(self, wait: float = 0):
    self._cmd("disconnect_all")

  def say(self, key, text, team=False):
    self._cmd("say", key=key, text=text, team=team)

  def tell(self, key, client_id, text):
    self._cmd("tell", key=key, cid=client_id, text=text)

  def rename(self, key, name):
    self._cmd("rename", key=key, name=name)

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

  def broadcast(self, kind, payload, key=None):
    data = (json.dumps({"ev": kind, "p": payload, "k": key}) + "\n").encode("utf-8")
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
          try:
            self._dispatch(conn, msg)
          except (KeyError, TypeError, ValueError):
            pass  # a bad command is ignored; it must not drop the app's link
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
    op, hub, key = msg.get("op"), self.hub, msg.get("key", "")
    if op == "connect":
      hub.connect(msg["server"], msg.get("name", ""))
    elif op == "disconnect":
      hub.disconnect(key)
    elif op == "disconnect_all":
      hub.disconnect_all()
    elif op == "say":
      hub.say(key, msg.get("text", ""), bool(msg.get("team")))
    elif op == "tell":
      hub.tell(key, int(msg["cid"]), msg.get("text", ""))
    elif op == "rename":
      hub.rename(key, msg.get("name", ""))
    elif op == "visible":
      hub.set_visible(bool(msg.get("value")))
    elif op == "settings":
      hub.set_settings(msg.get("value") or {})
    elif op == "sync":
      data = (json.dumps({"ev": "snapshot", "p": hub.snapshot(), "k": None})
              + "\n").encode("utf-8")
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
