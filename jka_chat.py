#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Minimal Jedi Academy (protocol 26) client: connects, sits as spectator,
receives chat/print server commands and sends client commands (say).

Protocol details follow the GPL OpenJK source (msg.cpp, huffman.cpp,
net_chan.cpp, cl_parse.cpp, cl_main.cpp, cl_net_chan.cpp)."""

from __future__ import annotations

import random
import socket
import struct
import sys
import threading
import time

# ----------------------------------------------------------------------------
# Static Huffman table used inside netchan messages (Q3 TA frequency table).
# Codes are root-to-leaf bit strings for bytes 0..255.
# ----------------------------------------------------------------------------
_HUFF_CODES = """
01 11011 0001001 0011011 10000101 10001000 0000100 111111 10101 0010110 1001011 1101000 1100100 101101 10011100 001101010
1010010 000110100 000011111 000111111 1011101110 1100111111 1101010001 1100010011 001011110 1011000110 1101010100 1100011011 1101011110 11000010 111100100 00101011
111011 1100101100 001000100 1011001101 1010001111 1001111111 1011000011 1011001111 001010010 0011010110 1100110000 0010100000 1000111001 0000111101 001011111 00011110
1110010 11000011 11110111 111010011 11001010 10001101 101100000 100001101 111000000 100011110 100110011 1000100110 1100010010 001111010 001000101 1100111110
11110011 0000101 0011111 0010000 10000100 10001010 000000010 000011100 101111001 1100011000 1110101101 1000111011 101110011 1101010101 1110001110 1100110011
001101001 1011100100 1101011010 1101011011 1100101110 1000111010 1100011110 1100110001 1110101100 1101001101 000011101 000101010 111000110 101000001 110101110 00011011
110011110 00111100 110101011 111100011 111010010 0000110 10000010 111100101 001110 00010100 101111010 001000110 00011001 111100010 00110000 11001101
10100001 00110001 11100010 10011110 1001101 0000001 11101000 10011000 11010010 10000111 11000101 11001110 11110110 0001011 0001000 1010011
111110 1001010 0011001 1011111 11110000 11000001 10000000 11100001 11100110 11100111 11101010 00101110 110100111 001000111 100000010 101100100
100011001 1100011010 000000011 1110101111 1101010000 1010001010 1101011000 1011110000 1101010011 1001111100 1100011100 1010001001 1101010010 1000110000 1101011111 1001110110
001010001 1001111110 1100110010 0011010000 1011101101 1000001110 1011100011 1000101110 000111001 1000011000 1100011101 1010001011 1101011001 1011001100 1101001100 1011001010
000111000 1000001111 1011110001 0011110111 1010001100 0011010111 1100011111 1001100101 1100101111 0010100001 1100000001 0011110110 1011100101 1000000111 1100011001 1011000100
00101010 110000001 10111010 000001 1001000 1110001111 1110000011 00011101 100011111 0011010001 1010001000 1100000000 1011100010 1010001110 1011001011 1011100000
000000000 1001110111 1011101100 1000000110 1011000010 1001110100 1011001110 0010100111 1011110110 0010100110 1011000111 0001101010 1011110111 1000001100 1011101111 0001111100
100010110 100010010 1001100100 0001111101 1100010000 1000111000 1100101101 1000100111 1001001 1000110001 1110000010 1000011001 1100010001 00011000 1010000001 1000001101
1110101110 0000111100 1010001101 0000000011 1000101111 0001010111 1011100001 00000000101 1010000000 0001101011 1001111101 0001010110 1001110101 1011000101 1111010 001001
""".split()

CODE_BITS = [tuple(int(b) for b in c) for c in _HUFF_CODES]


def _build_trie():
  root = [None, None]
  for sym, code in enumerate(CODE_BITS):
    node = root
    for b in code[:-1]:
      if node[b] is None:
        node[b] = [None, None]
      node = node[b]
    node[code[-1]] = sym
  return root


TRIE = _build_trie()


# ----------------------------------------------------------------------------
# Adaptive Huffman (only needed to compress the OOB "connect" packet).
# ----------------------------------------------------------------------------
_NYT = 256
_INTERNAL = 257


class _Node:
  __slots__ = ("left", "right", "parent", "next", "prev", "head", "weight", "symbol")

  def __init__(self):
    self.left = self.right = self.parent = self.next = self.prev = None
    self.head = None
    self.weight = 0
    self.symbol = 0


class _Cell:
  __slots__ = ("node",)

  def __init__(self):
    self.node = None


class _AdaptiveHuff:

  def __init__(self):
    self.freelist = []
    self.loc = [None] * (_INTERNAL + 1)
    nyt = _Node()
    nyt.symbol = _NYT
    self.tree = self.lhead = nyt
    self.loc[_NYT] = nyt

  def _get_cell(self):
    return self.freelist.pop() if self.freelist else _Cell()

  def _free_cell(self, cell):
    cell.node = None
    self.freelist.append(cell)

  def _swap(self, n1, n2):
    p1, p2 = n1.parent, n2.parent
    if p1:
      if p1.left is n1:
        p1.left = n2
      else:
        p1.right = n2
    else:
      self.tree = n2
    if p2:
      if p2.left is n2:
        p2.left = n1
      else:
        p2.right = n1
    else:
      self.tree = n1
    n1.parent, n2.parent = p2, p1

  @staticmethod
  def _swaplist(n1, n2):
    t = n1.next
    n1.next = n2.next
    n2.next = t
    t = n1.prev
    n1.prev = n2.prev
    n2.prev = t
    if n1.next is n1:
      n1.next = n2
    if n2.next is n2:
      n2.next = n1
    if n1.next:
      n1.next.prev = n1
    if n2.next:
      n2.next.prev = n2
    if n1.prev:
      n1.prev.next = n1
    if n2.prev:
      n2.prev.next = n2

  def _increment(self, node):
    if node is None:
      return
    if node.next is not None and node.next.weight == node.weight:
      lnode = node.head.node
      if lnode is not node.parent:
        self._swap(lnode, node)
      self._swaplist(lnode, node)
    if node.prev and node.prev.weight == node.weight:
      node.head.node = node.prev
    else:
      node.head.node = None
      self._free_cell(node.head)
    node.weight += 1
    if node.next and node.next.weight == node.weight:
      node.head = node.next.head
    else:
      node.head = self._get_cell()
      node.head.node = node
    if node.parent:
      self._increment(node.parent)
      if node.prev is node.parent:
        self._swaplist(node, node.parent)
        if node.head.node is node:
          node.head.node = node.parent

  def add_ref(self, ch):
    if self.loc[ch] is None:
      tnode, tnode2 = _Node(), _Node()
      lhead = self.lhead
      tnode2.symbol = _INTERNAL
      tnode2.weight = 1
      tnode2.next = lhead.next
      if lhead.next:
        lhead.next.prev = tnode2
        if lhead.next.weight == 1:
          tnode2.head = lhead.next.head
        else:
          tnode2.head = self._get_cell()
          tnode2.head.node = tnode2
      else:
        tnode2.head = self._get_cell()
        tnode2.head.node = tnode2
      lhead.next = tnode2
      tnode2.prev = lhead

      tnode.symbol = ch
      tnode.weight = 1
      tnode.next = lhead.next
      if lhead.next:
        lhead.next.prev = tnode
        if lhead.next.weight == 1:
          tnode.head = lhead.next.head
        else:
          tnode.head = self._get_cell()
          tnode.head.node = tnode2
      else:
        tnode.head = self._get_cell()
        tnode.head.node = tnode
      lhead.next = tnode
      tnode.prev = lhead
      tnode.left = tnode.right = None

      if lhead.parent:
        if lhead.parent.left is lhead:
          lhead.parent.left = tnode2
        else:
          lhead.parent.right = tnode2
      else:
        self.tree = tnode2
      tnode2.right = tnode
      tnode2.left = lhead
      tnode2.parent = lhead.parent
      lhead.parent = tnode.parent = tnode2
      self.loc[ch] = tnode
      self._increment(tnode2.parent)
    else:
      self._increment(self.loc[ch])

  def code_for(self, ch):
    bits = []
    node = self.loc[ch]
    while node.parent:
      bits.append(1 if node.parent.right is node else 0)
      node = node.parent
    bits.reverse()
    return bits


def huff_compress(data: bytes) -> bytes:
  """Huff_Compress: 2-byte length, then adaptive-Huffman coded bytes."""
  huff = _AdaptiveHuff()
  out = bytearray(len(data) * 2 + 16)
  bloc = 16
  for ch in data:
    if huff.loc[ch] is None:
      bits = huff.code_for(_NYT) + [(ch >> i) & 1 for i in range(7, -1, -1)]
    else:
      bits = huff.code_for(ch)
    for bit in bits:
      out[bloc >> 3] |= bit << (bloc & 7)
      bloc += 1
    huff.add_ref(ch)
  bloc += 8
  out[0] = (len(data) >> 8) & 0xFF
  out[1] = len(data) & 0xFF
  return bytes(out[: bloc >> 3])


# ----------------------------------------------------------------------------
# Bit streams (msg_t in "bitstream" mode)
# ----------------------------------------------------------------------------
class MsgOverflow(Exception):
  pass


def _to_signed(value, bits):
  if value & (1 << (bits - 1)):
    value -= 1 << bits
  return value


class BitWriter:

  def __init__(self, size=16384):
    self.data = bytearray(size)
    self.bit = 0

  def _put(self, b):
    self.data[self.bit >> 3] |= b << (self.bit & 7)
    self.bit += 1

  def write_bits(self, value, bits):
    value &= (1 << bits) - 1
    nbits = bits & 7
    for _ in range(nbits):
      self._put(value & 1)
      value >>= 1
    for _ in range(0, bits - nbits, 8):
      for b in CODE_BITS[value & 0xFF]:
        self._put(b)
      value >>= 8

  def write_byte(self, v):
    self.write_bits(v, 8)

  def write_long(self, v):
    self.write_bits(v, 32)

  def write_string(self, s: bytes):
    for c in s[:1023]:
      self.write_byte(c)
    self.write_byte(0)

  def getvalue(self) -> bytes:
    return bytes(self.data[: (self.bit >> 3) + 1])


class BitReader:

  def __init__(self, data, bit=0):
    self.data = data
    self.bit = bit
    self.maxbit = len(data) * 8

  def _get(self):
    if self.bit >= self.maxbit:
      raise MsgOverflow()
    b = (self.data[self.bit >> 3] >> (self.bit & 7)) & 1
    self.bit += 1
    return b

  def read_bits(self, bits):
    value = 0
    nbits = bits & 7
    for i in range(nbits):
      value |= self._get() << i
    for i in range(0, bits - nbits, 8):
      node = TRIE
      while isinstance(node, list):
        node = node[self._get()]
        if node is None:
          raise MsgOverflow()
      value |= node << (i + nbits)
    return value

  def read_byte(self):
    return self.read_bits(8)

  def read_short(self):
    return _to_signed(self.read_bits(16), 16)

  def read_long(self):
    return _to_signed(self.read_bits(32), 32)

  def read_string(self, maxlen=1024) -> bytes:
    out = bytearray()
    while True:
      c = self.read_byte()
      if c == 0:
        break
      if c == ord("%"):
        c = ord(".")
      if len(out) < maxlen - 1:
        out.append(c)
    return bytes(out)


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def tokenize(line: str) -> list[str]:
  """Cmd_TokenizeString: whitespace separated, "quoted" args, // comments."""
  args = []
  i, n = 0, len(line)
  while i < n:
    while i < n and line[i] <= " ":
      i += 1
    if i >= n:
      break
    if line.startswith("//", i):
      break
    if line[i] == '"':
      j = line.find('"', i + 1)
      if j < 0:
        args.append(line[i + 1:])
        break
      args.append(line[i + 1:j])
      i = j + 1
      continue
    j = i
    while j < n and line[j] > " ":
      if line.startswith("//", j):
        break
      j += 1
    args.append(line[i:j])
    i = j
  return args


def info_value(info: str, key: str) -> str:
  parts = info.lstrip("\\").split("\\")
  for i in range(0, len(parts) - 1, 2):
    if parts[i].lower() == key.lower():
      return parts[i + 1]
  return ""


# JKA string-edit references the server sends instead of plain text.
STRING_REFS = {
    "PLCONNECT": "connected",
    "PLDISCONNECT": "disconnected",
    "PLENTER": "entered the game",
    "PLRENAME": "renamed to",
    "JOINEDTHEBATTLE": "joined the battle.",
    "JOINEDTHESPECTATORS": "joined the spectators.",
    "JOINEDTHEREDTEAM": "joined the red team.",
    "JOINEDTHEBLUETEAM": "joined the blue team.",
    "WAS_KICKED": "was kicked",
    "PLKICKED": "was kicked",
    "PLTIMEDOUT": "timed out",
    "PLDUELACCEPT": "accepted a duel with",
    "PLDUELCHALLENGE": "challenged you to a duel",
    "PLDUELWINNER": "won the duel",
    "PLDUELTIE": "tied the duel",
    "PLDUELSTOP": "stopped the duel",
    "PLDUELSTOP_PLAYER": "stopped the duel",
    "PLDUELBEGIN": "duel begins",
    "SERVER_ENTERED_THE_GAME": "entered the game",
}


def translate_refs(text: str) -> str:
  def repl(word):
    if word.startswith("@@@"):
      key = word[3:].rstrip(".!")
      return STRING_REFS.get(key.upper(), key.replace("_", " ").lower())
    return word
  return " ".join(repl(w) for w in text.split(" "))


# ----------------------------------------------------------------------------
# Entity baselines (only skipped, to reach our client number in the gamestate)
# ----------------------------------------------------------------------------
GENTITYNUM_BITS = 10
FLOAT_INT_BITS = 13
# Bit sizes of entityStateFields[] in msg.cpp, in order (0 = float).
ENTITY_FIELD_BITS = (
    32, 0, 0, 0, 0, 0, 0, 0, 8, 0, 0, 0, 0, 0, 8, 8, 16, 16, 32, 32, 32, 8, 10, 8,
    0, 0, 24, 2, 10, 8, 8, 0, 10, 0, 32, 8, 8, 10, 8, 10, 10, 8, 8, 8, 0, 0, -16,
    32, 0, 0, 1, 0, 10, 0, 8, 8, 0, 1, 16, 10, 0, 32, 1, 10, 32, 32, 1, 0, 6, 10,
    1, 2, 9, 10, 16, 32, 10, 16, 8, 8, 8, 1, 0, 16, 0, 16, 8, 6, 8, 32, 9, 8, 16,
    10, 16, 32, 10, 1, 1, 6, 10, 6, 9, 8, 8, 8, 32, 6, 6, 6, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
)


def _skip_delta_entity(r: "BitReader"):
  """Reads past one MSG_ReadDeltaEntity record."""
  if r.read_bits(1):  # removed
    return
  if not r.read_bits(1):  # no delta
    return
  count = r.read_byte()
  if count > len(ENTITY_FIELD_BITS):
    raise MsgOverflow()
  for bits in ENTITY_FIELD_BITS[:count]:
    if not r.read_bits(1):  # unchanged
      continue
    if bits == 0:  # float: zero, small integer or full 32 bits
      if r.read_bits(1):
        r.read_bits(32 if r.read_bits(1) else FLOAT_INT_BITS)
    elif r.read_bits(1):  # non-zero integer
      r.read_bits(abs(bits))


# ----------------------------------------------------------------------------
# The client
# ----------------------------------------------------------------------------
PROTOCOL = 26
MAX_RELIABLE = 128
MAX_CLIENTS = 32
CS_PLAYERS = 1131  # configstring of client 0: "n\\name\\t\\team..."
FRAGMENT_BIT = 1 << 31
FRAGMENT_SIZE = 1300

SVC_NOP, SVC_GAMESTATE, SVC_CONFIGSTRING, SVC_BASELINE = 1, 2, 3, 4
SVC_SERVERCOMMAND, SVC_DOWNLOAD, SVC_SNAPSHOT, SVC_SETGAME = 5, 6, 7, 8
SVC_MAPCHANGE, SVC_EOF = 9, 10
CLC_MOVENODELTA, CLC_CLIENTCOMMAND, CLC_EOF = 3, 4, 5

PACKET_INTERVAL = 0.05
RESEND_INTERVAL = 3.0
CONNECT_TRIES = 5
TIMEOUT = 30.0
MAX_SAY = 149  # the game's chat line limit
STOP_GRACE = 4.0  # seconds a stopped connection may take to finish joining, to then leave cleanly


class JKAClient(threading.Thread):
  """Runs the connection in a background thread.

  on_event(kind, text) is called from this thread with kind in:
  status, chat, tchat, print, center, map, connected, disconnected, error.
  """

  def __init__(self, host, port, name, on_event, password=""):
    super().__init__(daemon=True)
    self.host, self.port = host, port
    self.name = name
    self.password = password
    self.on_event = on_event
    self._stop = threading.Event()
    self._lock = threading.Lock()
    # seconds between packets once in game; the phone app raises it while minimized
    self.send_interval = PACKET_INTERVAL
    self._pending_cmds: list[str] = []

  # ----- public API (any thread) -----
  def say(self, text: str, team: bool = False):
    text = text.replace('"', "'").replace("\n", " ").replace("\r", " ").strip()
    if text:
      # JA+ takes only the first word of a quoted say, so send it bare.
      self.command(f"{'say_team' if team else 'say'} {text[:MAX_SAY]}")

  def tell(self, client_id: int, text: str):
    """Whispers to one player by client number."""
    text = text.replace('"', "'").replace("\n", " ").replace("\r", " ").strip()
    if text:
      self.command(f"tell {int(client_id)} {text[:MAX_SAY]}")

  def rename(self, name: str):
    """Changes our player name while connected (the game's userinfo update)."""
    name = "".join(c for c in name if c not in '\\;"').strip()[:31]
    if name:
      self.name = name
      self.command(f'userinfo "{self._userinfo(connect=False)}"')

  def players(self) -> dict[int, dict]:
    """Players on the server by client number: {"name", "team"} (from configstrings)."""
    out = {}
    for idx, value in list(self.configstrings.items()):
      cid = idx - CS_PLAYERS
      if 0 <= cid < MAX_CLIENTS and value:
        name = info_value(value, "n")
        if name:
          out[cid] = {"name": name, "team": info_value(value, "t")}
    return out

  def command(self, cmd: str):
    with self._lock:
      self._pending_cmds.append(cmd)

  def stop(self):
    self._stop.set()

  # ----- internals -----
  def _emit(self, kind, text=""):
    try:
      self.on_event(kind, text)
    except Exception:  # noqa: BLE001
      pass

  def _reset_state(self):
    self.state = "challenging"
    self.challenge = random.randint(1, 0x7FFFFFFF)
    self.qport = random.randint(1, 0xFFFF)
    self.outgoing = 1
    self.incoming = 0
    self.frag_seq = 0
    self.frag_buf = bytearray()
    self.reliable_seq = 0
    self.reliable_ack = 0
    self.reliable_cmds: dict[int, bytes] = {}
    self.server_cmd_seq = 0
    self.server_cmds: dict[int, bytes] = {}
    self.server_msg_seq = 0
    self.server_id = 0
    self.have_gamestate = False
    self.entered = False
    self.snap_time = 0
    self.snap_local = 0.0
    self.fake_time = 0
    self.big_cs: dict[int, str] = {}
    self.configstrings: dict[int, str] = {}
    self.client_num: int | None = None

  def run(self):
    self._reset_state()
    try:
      addr = (socket.gethostbyname(self.host), self.port)
    except OSError:
      self._emit("error", f"Unknown host {self.host}")
      self._emit("disconnected", "")
      return
    self.addr = addr
    self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.sock.settimeout(PACKET_INTERVAL)
    reason = ""
    try:
      reason = self._loop()
    except Exception as e:  # noqa: BLE001
      reason = f"Error: {e}"
    finally:
      if self.state == "connected":
        self._send_disconnect()
      self.sock.close()
    self._emit("disconnected", reason)

  def _loop(self) -> str:
    tries = 0
    last_send = 0.0
    last_recv = time.monotonic()
    self._emit("status", f"Connecting to {self.host}:{self.port}...")
    stop_by = None
    while True:
      now = time.monotonic()
      if self._stop.is_set():
        # Leaving halfway through joining would leave a "phantom" player on the
        # server until it times out: finish joining (a few seconds at most) so
        # run() can send a proper disconnect.
        if self.state == "challenging" or (self.state == "connected" and self.have_gamestate):
          break
        stop_by = stop_by or now + STOP_GRACE
        if now > stop_by:
          break
      if self.state in ("challenging", "connecting"):
        if now - last_send >= RESEND_INTERVAL:
          if tries >= CONNECT_TRIES:
            return "No response from server"
          tries += 1
          last_send = now
          if self.state == "challenging":
            self._send_oob(f"getchallenge {self.challenge}".encode())
          else:
            self._send_connect()
      elif self.state == "connected":
        if now - last_send >= self.send_interval:
          last_send = now
          self._send_packet()
        if now - last_recv > TIMEOUT:
          return "Connection timed out"

      try:
        data, src = self.sock.recvfrom(65535)
      except (socket.timeout, TimeoutError):
        continue
      except ConnectionError:  # Windows: reset, Linux: refused
        continue
      if src != self.addr:
        continue
      last_recv = time.monotonic()
      result = self._handle_packet(data)
      if result is not None:
        return result
    return ""

  # ----- sending -----
  def _send_oob(self, payload: bytes):
    self.sock.sendto(b"\xff\xff\xff\xff" + payload, self.addr)

  def _userinfo(self, connect: bool = True) -> str:
    name = "".join(c for c in self.name if c not in '\\;"') or "Padawan"
    pairs = [
        ("name", name), ("rate", "25000"), ("snaps", "20"),
        ("model", "kyle/default"), ("forcepowers", "7-1-032330000000001333"),
        ("color1", "4"), ("color2", "4"), ("handicap", "100"),
        ("sex", "male"), ("cg_predictItems", "1"), ("saber1", "single_1"),
        ("saber2", "none"), ("char_color_red", "255"),
        ("char_color_green", "255"), ("char_color_blue", "255"),
        ("teamtask", "0"), ("password", self.password),
    ]
    if connect:  # only the connect packet carries these
      pairs += [("protocol", str(PROTOCOL)), ("qport", str(self.qport)),
                ("challenge", str(self.challenge))]
    return "".join(f"\\{k}\\{v}" for k, v in pairs)

  def _send_connect(self):
    text = f'connect "{self._userinfo()}"'.encode("latin-1", "replace")
    # The first 8 bytes ("connect ") stay plain, the rest is Huffman coded.
    self._send_oob(text[:8] + huff_compress(text[8:]))

  def _add_reliable(self, cmd: str):
    if self.reliable_seq - self.reliable_ack >= MAX_RELIABLE - 1:
      return
    self.reliable_seq += 1
    self.reliable_cmds[self.reliable_seq] = cmd.encode("latin-1", "replace")[:1023]

  def _send_packet(self):
    with self._lock:
      cmds, self._pending_cmds = self._pending_cmds, []
    if self.entered:
      for c in cmds:
        self._add_reliable(c)
    elif cmds:
      with self._lock:
        self._pending_cmds[:0] = cmds

    w = BitWriter()
    w.write_long(self.server_id)
    w.write_long(self.server_msg_seq)
    w.write_long(self.server_cmd_seq)
    for i in range(self.reliable_ack + 1, self.reliable_seq + 1):
      w.write_byte(CLC_CLIENTCOMMAND)
      w.write_long(i)
      w.write_string(self.reliable_cmds.get(i, b""))
    if self.have_gamestate:
      if self.snap_time:
        server_time = self.snap_time + int((time.monotonic() - self.snap_local) * 1000)
      else:
        self.fake_time += 50
        server_time = self.fake_time
      w.write_byte(CLC_MOVENODELTA)
      w.write_byte(1)  # one usercmd
      # delta from an all-zero usercmd: full 32-bit serverTime, nothing else changed
      w.write_bits(0, 1)
      w.write_bits(server_time, 32)
      w.write_bits(0, 1)
    w.write_byte(CLC_EOF)
    payload = bytearray(w.getvalue())

    # CL_Netchan_Encode
    if len(payload) > 12:
      key = (self.challenge ^ self.server_id ^ self.server_msg_seq) & 0xFF
      string = self.server_cmds.get(self.server_cmd_seq, b"")
      index = 0
      for i in range(12, len(payload)):
        if index >= len(string):
          index = 0
        c = string[index] if string else 0
        if c == 0x25:  # '%'
          c = 0x2E
        key = (key ^ (c << (i & 1))) & 0xFF
        index += 1
        payload[i] ^= key

    header = struct.pack("<IH", self.outgoing & 0xFFFFFFFF, self.qport)
    self.outgoing += 1
    self.sock.sendto(header + bytes(payload), self.addr)

  def _send_disconnect(self):
    try:
      self._add_reliable("disconnect")
      for _ in range(3):
        self._send_packet()
    except OSError:
      pass

  # ----- receiving -----
  def _handle_packet(self, data: bytes):
    if data[:4] == b"\xff\xff\xff\xff":
      return self._handle_oob(data[4:])
    if self.state != "connected" or len(data) < 4:
      return None

    seq = struct.unpack_from("<I", data, 0)[0]
    fragmented = bool(seq & FRAGMENT_BIT)
    seq &= ~FRAGMENT_BIT
    if seq <= self.incoming:
      return None
    if fragmented:
      if len(data) < 8:
        return None
      start, length = struct.unpack_from("<HH", data, 4)
      if seq != self.frag_seq:
        self.frag_seq = seq
        self.frag_buf = bytearray()
      if start != len(self.frag_buf):
        return None
      self.frag_buf += data[8:8 + length]
      if length == FRAGMENT_SIZE:
        return None
      msg = bytearray(struct.pack("<I", seq)) + self.frag_buf
      self.frag_buf = bytearray()
    else:
      self.incoming = seq
      msg = bytearray(data)

    # CL_Netchan_Decode
    try:
      reliable_ack = BitReader(msg, 32).read_long()
    except MsgOverflow:
      return None
    string = self.reliable_cmds.get(reliable_ack, b"")
    key = (self.challenge ^ seq) & 0xFF
    index = 0
    for i in range(8, len(msg)):
      if index >= len(string):
        index = 0
      c = string[index] if string else 0
      if c == 0x25:
        c = 0x2E
      key = (key ^ (c << (i & 1))) & 0xFF
      index += 1
      msg[i] ^= key

    self.server_msg_seq = seq
    try:
      return self._parse_server_message(BitReader(bytes(msg), 32))
    except MsgOverflow:
      return None

  def _handle_oob(self, payload: bytes):
    text = payload.decode("latin-1", "replace")
    first_line = text.split("\n", 1)[0]
    args = tokenize(first_line)
    if not args:
      return None
    cmd = args[0].lower()
    if cmd == "challengeresponse" and self.state == "challenging":
      self.challenge = int(args[1])
      self.state = "connecting"
      self._emit("status", "Got challenge, joining...")
      self._send_connect()
    elif cmd == "connectresponse" and self.state == "connecting":
      self.state = "connected"
      self._emit("status", "Connected, loading game state...")
    elif cmd == "print":
      msg = text.split("\n", 1)[1] if "\n" in text else ""
      msg = translate_refs(msg.strip())
      if self.state != "connected" and msg:
        return f"Server refused: {msg}"
      if msg:
        self._emit("print", msg)
    elif cmd == "disconnect":
      return "Server dropped the connection"
    return None

  def _parse_server_message(self, r: BitReader):
    ack = r.read_long()
    if ack < self.reliable_seq - MAX_RELIABLE:
      ack = self.reliable_seq
    self.reliable_ack = max(self.reliable_ack, min(ack, self.reliable_seq))
    while True:
      cmd = r.read_byte()
      if cmd == SVC_EOF:
        return None
      if cmd == SVC_NOP:
        continue
      if cmd == SVC_SERVERCOMMAND:
        seq = r.read_long()
        s = r.read_string()
        if seq > self.server_cmd_seq:
          self.server_cmd_seq = seq
          self.server_cmds[seq] = s
          self.server_cmds.pop(seq - MAX_RELIABLE, None)
          result = self._server_command(s.decode("latin-1", "replace"))
          if result is not None:
            return result
      elif cmd == SVC_GAMESTATE:
        self._parse_gamestate(r)
        return None  # everything after the baselines is not needed
      elif cmd == SVC_SNAPSHOT:
        if self.have_gamestate:
          self.snap_time = r.read_long()
          self.snap_local = time.monotonic()
          if not self.entered:
            self._on_entered()
        return None  # snapshot contents are not needed
      elif cmd == SVC_SETGAME:
        while r.read_byte():
          pass
      elif cmd == SVC_MAPCHANGE:
        continue
      else:
        return None  # download or unknown: skip the rest of this message

  def _parse_gamestate(self, r: BitReader):
    self.server_cmd_seq = r.read_long()
    self.configstrings = {}
    try:
      while True:
        cmd = r.read_byte()
        if cmd == SVC_CONFIGSTRING:
          idx = r.read_short()
          self.configstrings[idx] = r.read_string(8192).decode("latin-1", "replace")
        elif cmd == SVC_BASELINE:
          r.read_bits(GENTITYNUM_BITS)
          _skip_delta_entity(r)
        elif cmd == SVC_EOF:
          client_num = r.read_long()
          if 0 <= client_num < MAX_CLIENTS:
            self.client_num = client_num
          break
        else:
          break
    except MsgOverflow:
      pass  # without our own client number we still work, just can't mark "you"
    finally:
      self._apply_systeminfo()
      self.have_gamestate = True
      self.snap_time = 0
      mapname = info_value(self.configstrings.get(0, ""), "mapname")
      if mapname:
        self._emit("map", mapname)
      self._emit("players")

  def _apply_systeminfo(self):
    sysinfo = self.configstrings.get(1, "")
    sid = info_value(sysinfo, "sv_serverid")
    if sid:
      self.server_id = int(sid)

  def _on_entered(self):
    self.entered = True
    self._emit("connected", "")
    if not getattr(self, "_sent_spectator", False):
      self._sent_spectator = True
      self._add_reliable("team spectator")

  def _server_command(self, s: str):
    args = tokenize(s)
    if not args:
      return None
    cmd = args[0]
    arg1 = args[1] if len(args) > 1 else ""
    if cmd in ("chat", "tchat"):
      kind, msg = parse_chat(arg1, team=(cmd == "tchat"))
      self._emit(kind, msg)
    elif cmd == "print":
      text = translate_refs(arg1.rstrip("\n"))
      if text.strip():
        self._emit("print", text)
    elif cmd == "cp":
      text = arg1.strip()
      if text:
        self._emit("center", translate_refs(text.replace("\n", " ")))
    elif cmd == "disconnect":
      return translate_refs(arg1) or "Disconnected by server"
    elif cmd == "cs" and len(args) >= 3:
      self._set_configstring(int(args[1]), args[2])
    elif cmd in ("bcs0", "bcs1", "bcs2") and len(args) >= 3:
      idx = int(args[1])
      if cmd == "bcs0":
        self.big_cs[idx] = args[2]
      else:
        self.big_cs[idx] = self.big_cs.get(idx, "") + args[2]
      if cmd == "bcs2":
        self._set_configstring(idx, self.big_cs.pop(idx))
    return None

  def _set_configstring(self, idx: int, value: str):
    self.configstrings[idx] = value
    if idx == 1:
      self._apply_systeminfo()
    elif idx == 0:
      mapname = info_value(value, "mapname")
      if mapname:
        self._emit("map", mapname)
    elif CS_PLAYERS <= idx < CS_PLAYERS + MAX_CLIENTS:
      self._emit("players")


def parse_chat(raw: str, team: bool = False) -> tuple[str, dict]:
  """Splits a chat/tchat server command into sender and message.

  JKA formats them (\\x19 = an invisible marker byte) as
    public:  Name^7\\x19: ^2message
    team:    \\x19(Name^7\\x19)\\x19: ^5message
    whisper: \\x19[Name^7\\x19]\\x19: ^6message
  Returns ("whisper" | "chat" | "tchat", {"name": raw name or None, "text": ...}).
  """
  def clean_name(name):
    return name[:-2] if name.endswith("^7") else name

  if raw.startswith("\x19[") and "\x19]\x19: " in raw:
    name, _, text = raw[2:].partition("\x19]\x19: ")
    return "whisper", {"name": clean_name(name), "text": text}
  if raw.startswith("\x19(") and "\x19)\x19: " in raw:
    name, _, text = raw[2:].partition("\x19)\x19: ")
    return "tchat", {"name": clean_name(name), "text": text}
  if "\x19: " in raw:
    name, _, text = raw.partition("\x19: ")
    return ("tchat" if team else "chat"), {"name": clean_name(name), "text": text}
  return ("tchat" if team else "chat"), {
      "name": None, "text": translate_refs(raw.replace("\x19", ""))}


# ============================================================================
# Chat window
# ============================================================================
import json
import os
import queue
import re
from datetime import datetime

try:  # update check for the PC apps (not shipped in the Android app)
  import jka_update
except ImportError:
  jka_update = None

try:
  import tkinter as tk
  from tkinter import messagebox, ttk
except ImportError:  # e.g. Android: only the protocol and helpers are used there
  tk = ttk = messagebox = None

# Windows fonts, with common Linux fallbacks.
MONO_FONT = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"
UI_FONT = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"

APP_NAME = "JKA Chat"
DEFAULT_PORT = 29070
CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    or os.path.expanduser("~/.config"), "JKATracker"
)
SERVERS_FILE = os.path.join(CONFIG_DIR, "servers.json")  # shared with the tracker
CHAT_FILE = os.path.join(CONFIG_DIR, "chat.json")
LOCK_DIR = os.path.join(CONFIG_DIR, "locks")
PLAYER_REFRESH_MS = 10000
RECONNECT_DELAY_MS = 15000
MAX_CHAT_LINES = 3000

DEFAULT_SERVERS = [{"name": "New Sith Empire", "host": "57.129.4.132", "port": 30070}]

DARK_BG = "#1E1E1E"
Q3_COLORS = {
    "0": "#666666", "1": "#FF3333", "2": "#33FF33", "3": "#FFFF33",
    "4": "#4D88FF", "5": "#33FFFF", "6": "#FF33FF", "7": "#FFFFFF",
    "8": "#FF9900", "9": "#999999",
}

# Things worth retrying after; a kick or ban is not.
RETRY_REASONS = ("timed out", "No response", "Error")


def parse_q3_segments(text: str, default: str = "7") -> list[tuple[str, str]]:
  parts = re.split(r"(\^[0-9a-zA-Z])", text)
  current = default
  out = []
  for part in parts:
    if len(part) == 2 and part.startswith("^"):
      current = part[1] if part[1] in Q3_COLORS else "7"
    elif part:
      out.append((part, current))
  return out


def strip_colors(text: str) -> str:
  return re.sub(r"\^[0-9a-zA-Z]", "", text)


def parse_address(text: str) -> tuple[str, int]:
  text = text.strip()
  m = re.search(r"([A-Za-z0-9.\-]+)(?::(\d+))?\s*$", text)
  if not m:
    raise ValueError("Invalid address")
  host = m.group(1)
  port = int(m.group(2)) if m.group(2) else DEFAULT_PORT
  if not 0 < port < 65536:
    raise ValueError("Invalid port")
  return host, port


def query_status(host: str, port: int, timeout: float = 3.0) -> dict:
  sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  sock.settimeout(timeout)
  try:
    sock.sendto(b"\xff\xff\xff\xffgetstatus\n", (host, port))
    data, _ = sock.recvfrom(65535)
  finally:
    sock.close()
  lines = data.decode("latin-1", "replace").splitlines()
  if len(lines) < 2 or not lines[0].endswith("statusResponse"):
    raise ValueError("Invalid response")
  raw = lines[1].lstrip("\\").split("\\")
  info = {raw[i].lower(): raw[i + 1] for i in range(0, len(raw) - 1, 2)}
  players = []
  for line in lines[2:]:
    m = re.match(r'^(-?\d+)\s+(\d+)\s+"(.*)"$', line.strip())
    if m:
      players.append((int(m.group(1)), int(m.group(2)), m.group(3)))
  players.sort(key=lambda p: p[0], reverse=True)
  return {"info": info, "players": players}


def load_json(path, default):
  try:
    with open(path, "r", encoding="utf-8") as f:
      return json.load(f)
  except (OSError, ValueError):
    return default


def save_json(path, data):
  try:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
      json.dump(data, f, indent=2)
  except OSError:
    pass


class WhisperTab:
  """One private conversation, shown as a tab next to the player list."""

  def __init__(self, key: str, name: str, client_id: int | None):
    self.key = key            # plain lower-case name, identifies the person
    self.name = name          # name with color codes, as the server sends it
    self.client_id = client_id
    self.unread = 0
    self.frame: ttk.Frame | None = None
    self.text: tk.Text | None = None
    self.lbl_header: ttk.Label | None = None


def plain_name(name: str) -> str:
  return strip_colors(name).strip()


class ServerLock:
  """Held while connected to a server, so a second chat window or program on
  this PC can't join the same server. The OS frees it if the program dies."""

  def __init__(self, host: str, port: int):
    self.key = f"{host}:{port}"
    safe = "".join(c if c.isalnum() or c in ".-" else "_" for c in self.key)
    self.path = os.path.join(LOCK_DIR, f"{safe}.lock")
    self.file = None

  def acquire(self) -> bool:
    try:
      os.makedirs(LOCK_DIR, exist_ok=True)
      f = open(self.path, "a+b")
    except OSError:
      return True  # can't check: don't block connecting
    try:
      if sys.platform == "win32":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
      else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
      f.close()
      return False
    self.file = f
    return True

  def release(self):
    f, self.file = self.file, None
    if not f:
      return
    try:
      if sys.platform == "win32":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
      pass
    f.close()


class ChatApp:
  connected_windows: dict[str, "ChatApp"] = {}  # server -> window, in this program

  def __init__(self, root, server: str | None = None, autoconnect: bool = False,
               on_closed=None):
    """root is a Tk (standalone) or a Toplevel (opened from the browser).

    server preselects "Name — host:port" or "host:port"; autoconnect joins
    it right away; on_closed(app) is called after the window closes.
    """
    self.root = root
    root.title(f"{APP_NAME} — {server}" if server else APP_NAME)
    root.geometry("1120x660")
    root.minsize(820, 460)

    self.settings = load_json(CHAT_FILE, {})
    self.client: JKAClient | None = None
    self.events: queue.Queue = queue.Queue()
    self.user_stopped = False
    self.reconnect_job = None
    self.players_job = None
    self.pump_job = None
    self.closed = False
    self.on_closed = on_closed
    self.history: list[str] = []
    self.history_pos = 0
    self.status_info: dict = {}
    self.status_players: list[tuple[int, int, str]] = []
    self.whispers: dict[str, WhisperTab] = {}
    self.server_lock: ServerLock | None = None

    self._build_ui()
    self._load_servers()
    if server:
      self.var_server.set(server)
    root.protocol("WM_DELETE_WINDOW", self._on_close)
    root.bind("<F5>", lambda _e: self.refresh())
    self.pump_job = root.after(100, self._pump_events)
    if autoconnect:
      root.after(150, self.connect)
    if jka_update and isinstance(root, tk.Tk):  # standalone, not inside the browser
      jka_update.attach_update_button(root, self.top_bar, "chat", self._on_close)

  # ---------- UI ----------
  def _build_ui(self):
    top = self.top_bar = ttk.Frame(self.root, padding=(10, 8, 10, 4))
    top.pack(fill="x")

    ttk.Label(top, text="Server:").pack(side="left")
    self.var_server = tk.StringVar(value=self.settings.get("server", ""))
    self.cmb_server = ttk.Combobox(top, textvariable=self.var_server, width=38)
    self.cmb_server.pack(side="left", padx=(4, 12))

    ttk.Label(top, text="Name:").pack(side="left")
    self.var_name = tk.StringVar(value=self.settings.get("name", "Padawan"))
    ent_name = ttk.Entry(top, textvariable=self.var_name, width=20)
    ent_name.pack(side="left", padx=(4, 4))
    ent_name.bind("<Return>", lambda _e: self.rename() if self.client else None)
    self.btn_rename = ttk.Button(top, text="Rename", command=self.rename,
                                 state="disabled")
    self.btn_rename.pack(side="left", padx=(0, 12))

    self.btn_connect = ttk.Button(top, text="Connect", command=self.toggle_connect)
    self.btn_connect.pack(side="left")
    ttk.Button(top, text="Refresh", command=self.refresh).pack(side="left", padx=6)

    self.var_reconnect = tk.BooleanVar(value=self.settings.get("reconnect", True))
    ttk.Checkbutton(top, text="Auto-reconnect", variable=self.var_reconnect).pack(
        side="left", padx=(6, 0)
    )
    self.var_server_msgs = tk.BooleanVar(value=self.settings.get("server_msgs", True))
    ttk.Checkbutton(
        top, text="Server messages", variable=self.var_server_msgs
    ).pack(side="left", padx=(8, 0))
    ttk.Button(top, text="Style...", command=self.edit_style).pack(side="left", padx=(8, 0))

    status_bar = tk.Frame(self.root, bg=DARK_BG, padx=10, pady=4)
    status_bar.pack(fill="x", padx=10)
    self.lbl_status = tk.Label(
        status_bar, text="Not connected", bg=DARK_BG, fg="#AAAAAA",
        font=(UI_FONT, 9), anchor="w",
    )
    self.lbl_status.pack(side="left", fill="x", expand=True)
    self.lbl_map = tk.Label(
        status_bar, text="", bg=DARK_BG, fg="#AAAAAA", font=(UI_FONT, 9)
    )
    self.lbl_map.pack(side="right")

    paned = ttk.PanedWindow(self.root, orient="horizontal")
    paned.pack(fill="both", expand=True, padx=10, pady=6)

    # Left: public chat
    self.txt_chat = self._dark_text(paned, wrap="word")
    paned.add(self.txt_chat.master, weight=3)

    # Right: Players tab + one tab per whisper conversation
    self.nb_right = ttk.Notebook(paned)
    paned.add(self.nb_right, weight=2)
    self.nb_right.bind("<<NotebookTabChanged>>", lambda _e: self._on_tab_changed())

    players_tab = ttk.Frame(self.nb_right, padding=(0, 4, 0, 0))
    self.nb_right.add(players_tab, text="Players")
    self.lbl_players = ttk.Label(players_tab, text="Players",
                                 font=(UI_FONT, 9, "bold"))
    self.lbl_players.pack(anchor="w")
    self.txt_players = self._dark_text(players_tab, wrap="none")
    self.txt_players.master.pack(fill="both", expand=True)

    id_row = ttk.Frame(players_tab, padding=(0, 6, 0, 0))
    id_row.pack(fill="x")
    ttk.Label(id_row, text="Whisper client ID:").pack(side="left")
    self.var_whisper_id = tk.StringVar()
    ent_id = ttk.Entry(id_row, textvariable=self.var_whisper_id, width=5)
    ent_id.pack(side="left", padx=4)
    ent_id.bind("<Return>", lambda _e: self.whisper_by_id())
    ttk.Button(id_row, text="Open", command=self.whisper_by_id).pack(side="left")
    ttk.Label(id_row, text="Click a name to whisper or mention",
              foreground="gray").pack(side="right")

    bottom = ttk.Frame(self.root, padding=(10, 0, 10, 10))
    bottom.pack(fill="x")
    self.var_team = tk.BooleanVar(value=False)
    self.chk_team = ttk.Checkbutton(bottom, text="Team", variable=self.var_team,
                                    command=self._update_target)
    self.chk_team.pack(side="left")
    self.lbl_target = tk.Label(bottom, text="To: everyone", width=24, anchor="w",
                               font=(UI_FONT, 9, "bold"), fg="#2E7D32")
    self.lbl_target.pack(side="left", padx=(8, 0))
    self.var_msg = tk.StringVar()
    self.ent_msg = ttk.Entry(bottom, textvariable=self.var_msg)
    self.ent_msg.pack(side="left", fill="x", expand=True, padx=8)
    self.ent_msg.bind("<Return>", lambda _e: self.send())
    self.ent_msg.bind("<Up>", lambda _e: self._history_move(-1))
    self.ent_msg.bind("<Down>", lambda _e: self._history_move(1))
    self.btn_send = ttk.Button(bottom, text="Send", command=self.send, state="disabled")
    self.btn_send.pack(side="left")
    self.lbl_count = ttk.Label(bottom, text="0/149", foreground="gray", width=7)
    self.lbl_count.pack(side="left", padx=(8, 0))
    self.var_msg.trace_add("write", lambda *_: self._update_count())

    self.name_menu = tk.Menu(self.root, tearoff=0)
    self._menu_name = ""

  def _dark_text(self, parent, wrap) -> tk.Text:
    frame = tk.Frame(parent, bg=DARK_BG, bd=1, relief="sunken")
    text = tk.Text(
        frame, bg=DARK_BG, fg="#FFFFFF", bd=0, padx=8, pady=6,
        font=(MONO_FONT, 10), wrap=wrap, state="disabled", cursor="arrow",
        insertbackground="#FFFFFF",
    )
    scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    text.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    for code, color in Q3_COLORS.items():
      text.tag_configure(f"c_{code}", foreground=color)
    text.tag_configure("time", foreground="#777777")
    text.tag_configure("dim", foreground="#888888")
    text.tag_configure("sys", foreground="#9AA5B1", font=(MONO_FONT, 10, "italic"))
    text.tag_configure("team", foreground="#55CCFF")
    text.tag_configure("me", foreground="#7CFC7C")
    # Clickable player names: whisper / mention
    text.tag_configure("clickname")
    text.tag_bind("clickname", "<Enter>", lambda _e: text.config(cursor="hand2"))
    text.tag_bind("clickname", "<Leave>", lambda _e: text.config(cursor="arrow"))
    text.tag_bind("clickname", "<Button-1>",
                  lambda e, t=text: self._on_name_click(t, e))
    # allow selecting and copying text even though it is read-only
    text.bind("<1>", lambda _e: text.focus_set(), add="+")
    return text

  def _load_servers(self):
    servers = load_json(SERVERS_FILE, DEFAULT_SERVERS)
    values = []
    for s in servers:
      try:
        addr = f"{s['host']}:{s['port']}"
      except (KeyError, TypeError):
        continue
      values.append(f"{s.get('name') or addr} — {addr}" if s.get("name") else addr)
    self.cmb_server["values"] = values
    if not self.var_server.get() and values:
      self.var_server.set(values[0])

  def _update_count(self):
    n = len(self.var_msg.get())
    room = self._room(bool(self._current_whisper()))
    self.lbl_count.config(text=f"{n}/{room}", foreground="red" if n > room else "gray")

  # ---------- your message style: prefix / suffix ----------
  def _affix(self, whisper: bool) -> tuple[str, str]:
    if whisper and not self.settings.get("affix_whispers", True):
      return "", ""
    return self.settings.get("msg_prefix", ""), self.settings.get("msg_suffix", "")

  def _room(self, whisper: bool) -> int:
    pre, suf = self._affix(whisper)
    return max(1, MAX_SAY - len(pre) - len(suf))

  def styled(self, text: str, whisper: bool) -> str:
    """Your message with your prefix/suffix, within the game's limit."""
    pre, suf = self._affix(whisper)
    return f"{pre}{text[:self._room(whisper)]}{suf}"

  def edit_style(self):
    """Prefix / suffix added to every message you send (e.g. a color code)."""
    win = tk.Toplevel(self.root)
    win.title("Your message style")
    win.transient(self.root)
    win.resizable(False, False)
    body = ttk.Frame(win, padding=12)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="Added before / after every message you send, e.g. a color "
              "code like ^5.\nLeave empty for none.").grid(row=0, column=0, columnspan=2,
                                                          sticky="w", pady=(0, 8))
    var_pre = tk.StringVar(value=self.settings.get("msg_prefix", ""))
    var_suf = tk.StringVar(value=self.settings.get("msg_suffix", ""))
    var_wh = tk.BooleanVar(value=self.settings.get("affix_whispers", True))
    for row, (label, var) in enumerate((("Prefix", var_pre), ("Suffix", var_suf)), 1):
      ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8))
      ttk.Entry(body, textvariable=var, width=30).grid(row=row, column=1, sticky="we",
                                                      pady=2)
    ttk.Checkbutton(body, text="Also in whispers", variable=var_wh).grid(
        row=3, column=1, sticky="w", pady=(4, 4))
    preview = tk.Text(body, height=1, width=40, bg=DARK_BG, fg="#FFFFFF", bd=0,
                      font=(MONO_FONT, 10), padx=6, pady=4)
    for code, color in Q3_COLORS.items():
      preview.tag_configure(f"c_{code}", foreground=color)
    preview.grid(row=4, column=0, columnspan=2, sticky="we", pady=(4, 8))

    def show(*_):
      preview.config(state="normal")
      preview.delete("1.0", "end")
      for seg, tags in self._colored(var_pre.get() + "hello there" + var_suf.get()):
        preview.insert("end", seg, tags)
      preview.config(state="disabled")
    var_pre.trace_add("write", show)
    var_suf.trace_add("write", show)
    show()

    def save():
      self.settings.update({"msg_prefix": var_pre.get()[:40],
                            "msg_suffix": var_suf.get()[:40],
                            "affix_whispers": var_wh.get()})
      self._save_settings()
      self._update_count()
      win.destroy()
    buttons = ttk.Frame(body)
    buttons.grid(row=5, column=0, columnspan=2, sticky="e")
    ttk.Button(buttons, text="Save", command=save).pack(side="left", padx=4)
    ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
    self.style_window = win

  def _history_move(self, step):
    if not self.history:
      return "break"
    self.history_pos = max(0, min(len(self.history), self.history_pos + step))
    self.var_msg.set(self.history[self.history_pos]
                     if self.history_pos < len(self.history) else "")
    self.ent_msg.icursor("end")
    return "break"

  # ---------- writing to logs ----------
  def _write(self, widget: tk.Text, parts: list[tuple[str, str | tuple]]):
    """Appends one line: parts are (text, tag-or-tags); a timestamp goes first."""
    at_bottom = widget.yview()[1] >= 0.999
    widget.config(state="normal")
    widget.insert("end", datetime.now().strftime("[%H:%M] "), "time")
    for text, tags in parts:
      widget.insert("end", text, tags)
    widget.insert("end", "\n")
    lines = int(widget.index("end-1c").split(".")[0])
    if lines > MAX_CHAT_LINES:
      widget.delete("1.0", f"{lines - MAX_CHAT_LINES}.0")
    widget.config(state="disabled")
    if at_bottom:
      widget.see("end")

  @staticmethod
  def _colored(raw: str, extra: tuple = ()) -> list:
    return [(seg, (f"c_{code}",) + extra) for seg, code in parse_q3_segments(raw)]

  def _append(self, raw: str, prefix: str = "", style: str | None = None,
              widget: tk.Text | None = None):
    widget = widget or self.txt_chat
    parts = [(prefix, "team")] if prefix else []
    if style == "sys":
      parts.append((strip_colors(raw), "sys"))
    else:
      parts += self._colored(raw)
    self._write(widget, parts)

  def _append_chat(self, name: str | None, text: str, prefix: str = "",
                   widget: tk.Text | None = None):
    """A chat line whose sender name can be clicked."""
    widget = widget or self.txt_chat
    parts = [(prefix, "team")] if prefix else []
    if name:
      parts += self._colored(name, ("clickname",))
      parts.append((": ", "c_7"))
    parts += self._colored(text)
    self._write(widget, parts)

  def _set_status(self, text, color="#AAAAAA"):
    self.lbl_status.config(text=text, fg=color)

  # ---------- connection ----------
  def toggle_connect(self):
    if self.client:
      self.user_stopped = True
      self.client.stop()
      self.btn_connect.config(state="disabled")
      return
    self.connect()

  def connect(self, check_name: bool = True):
    if self.reconnect_job:
      self.root.after_cancel(self.reconnect_job)
      self.reconnect_job = None
    try:
      host, port = parse_address(self.var_server.get())
    except ValueError:
      self._set_status("Enter a server like 1.2.3.4:29070", "#FF5555")
      return
    if not self._take_server(host, port):
      return
    name = self.var_name.get().strip() or "Padawan"
    self._save_settings()
    if not check_name:
      self._start_client(host, port, name)
      return
    # A player with our name already there is probably us on another device
    # (the phone app): joining would make the server rename one of us.
    self.btn_connect.config(state="disabled")
    self._set_status(f"Checking {host}:{port}...")

    def work():
      try:
        players = query_status(host, port)["players"]
      except Exception:  # noqa: BLE001
        players = []
      taken = any(plain_name(n).lower() == plain_name(name).lower()
                  for _s, _p, n in players)
      self.events.put(("_namecheck", (host, port, name, taken)))
    threading.Thread(target=work, daemon=True).start()

  def _after_namecheck(self, host, port, name, taken):
    self.btn_connect.config(state="normal")
    if taken and not messagebox.askyesno(
        APP_NAME, f"A player named {plain_name(name)} is already on {host}:{port}, "
        "maybe you on another device.\n\nConnect anyway? The server will give you "
        "a different name, like \"" + plain_name(name) + " (2)\".", parent=self.root):
      self._release_server()
      self._set_status("Not connected: that name is already on the server")
      return
    self._start_client(host, port, name)

  def _start_client(self, host, port, name):
    self.user_stopped = False
    self.target = (host, port)
    self.client = JKAClient(host, port, name, None)
    # each event carries its connection, so a late one from an old connection
    # can't be taken for the current one's
    self.client.on_event = lambda k, t, c=self.client: self.events.put((k, t, c))
    self.client.start()
    self.btn_connect.config(text="Disconnect")
    self._append(f"Connecting to {host}:{port} as {name}...", style="sys")
    self._schedule_status_refresh(now=True)

  def _take_server(self, host, port) -> bool:
    """One connection per server on this PC: in this program and others."""
    key = f"{host}:{port}"
    if self.server_lock and self.server_lock.key == key:
      return True
    self._release_server()
    other = ChatApp.connected_windows.get(key)
    if other is not None and other is not self and not other.closed:
      messagebox.showinfo(APP_NAME, f"You're already connected to {key} in another "
                          "chat window. Bringing it to the front.", parent=self.root)
      other.focus()
      return False
    lock = ServerLock(host, port)
    if not lock.acquire():
      messagebox.showwarning(APP_NAME, f"You're already connected to {key} from "
                             "another JKA Chat or Server Browser on this PC.\n\n"
                             "Close that chat first.", parent=self.root)
      return False
    self.server_lock = lock
    ChatApp.connected_windows[key] = self
    return True

  def _release_server(self):
    if self.server_lock:
      if ChatApp.connected_windows.get(self.server_lock.key) is self:
        del ChatApp.connected_windows[self.server_lock.key]
      self.server_lock.release()
      self.server_lock = None

  def rename(self):
    """Changes your name on the server without reconnecting."""
    name = self.var_name.get().strip()
    if not self.client or not name:
      return
    self.client.rename(name)
    self._save_settings()
    self._append(f"Renaming to {name}...", style="sys")

  def refresh(self):
    """Reloads the server list and re-queries the connected server now."""
    self._load_servers()
    if self.client:
      self._schedule_status_refresh(now=True)
      self._set_status("Refreshing...", "#AAAAAA")
      self.root.after(1500, self._restore_status)
    else:
      self._set_status("Server list reloaded (not connected)")

  def _restore_status(self):
    if self.client and self.client.entered:
      host, port = self.target
      self._set_status(f"Connected to {host}:{port} (spectating)", "#55FF55")

  def send(self):
    text = self.var_msg.get().strip()
    if not text or not self.client:
      return
    tab = self._current_whisper()
    if tab:
      cid = self._resolve_id(tab)
      if cid is None:
        self._append(f"{plain_name(tab.name)} is not on the server right now.",
                     style="sys", widget=tab.text)
        return
      sent = self.styled(text, True)
      self.client.tell(cid, sent)
      self._write(tab.text, [("You", "me"), (": ", "c_7")] + self._colored(sent))
    else:
      self.client.say(self.styled(text, False), team=self.var_team.get())
    self.history.append(text)
    self.history = self.history[-50:]
    self.history_pos = len(self.history)
    self.var_msg.set("")

  def _pump_events(self):
    try:
      while True:
        item = self.events.get_nowait()
        kind, payload = item[0], item[1]
        if len(item) > 2:  # from a connection
          if item[2] is not self.client:
            continue  # an old connection winding down
          if self.user_stopped and kind != "disconnected":
            continue  # you left: it's only finishing its goodbye
        self._handle_event(kind, payload)
    except queue.Empty:
      pass
    if not self.closed:
      self.pump_job = self.root.after(100, self._pump_events)

  def _handle_event(self, kind, payload):
    if kind == "_namecheck":
      self._after_namecheck(*payload)
    elif kind == "_status":
      self._on_status(payload)
    elif kind == "status":
      self._set_status(payload)
    elif kind == "connected":
      self._restore_status()
      self._append("Connected. You are spectating; chat away.", style="sys")
      self.btn_send.config(state="normal")
      self.btn_rename.config(state="normal")
      self.ent_msg.focus_set()
      self._render_players()
    elif kind == "map":
      self.lbl_map.config(text=f"Map: {payload}")
    elif kind == "players":
      self._render_players()
    elif kind == "chat":
      self._append_chat(payload["name"], payload["text"])
    elif kind == "tchat":
      self._append_chat(payload["name"], payload["text"], prefix="(team) ")
    elif kind == "whisper":
      self._on_whisper(payload["name"], payload["text"])
    elif kind in ("print", "center"):
      if self.var_server_msgs.get() and not self._is_noise(payload):
        self._append(payload, prefix="* " if kind == "center" else "")
    elif kind == "error":
      self._append(payload, style="sys")
    elif kind == "disconnected":
      self._on_disconnected(payload)

  @staticmethod
  def _is_noise(text: str) -> bool:
    plain = strip_colors(text).strip()
    return (not plain or set(plain) <= set("-=_ ")
            or "plugin version" in plain or "client plugin" in plain)

  def _on_disconnected(self, reason):
    self.client = None
    self.btn_connect.config(text="Connect", state="normal")
    self.btn_send.config(state="disabled")
    self.btn_rename.config(state="disabled")
    if self.players_job:
      self.root.after_cancel(self.players_job)
      self.players_job = None
    if self.user_stopped:
      self._release_server()
      self._set_status("Disconnected")
      self._append("Disconnected.", style="sys")
      return
    self._set_status(f"Disconnected: {reason or 'unknown reason'}", "#FF5555")
    self._append(f"Disconnected: {reason or 'unknown reason'}", style="sys")
    if self.var_reconnect.get() and any(r in reason for r in RETRY_REASONS):
      self._append(f"Reconnecting in {RECONNECT_DELAY_MS // 1000}s...", style="sys")
      self.reconnect_job = self.root.after(  # keeps the server lock meanwhile
          RECONNECT_DELAY_MS, lambda: self.connect(check_name=False))
    else:
      self._release_server()

  # ---------- players ----------
  def _schedule_status_refresh(self, now=False):
    """Queries scores/pings (getstatus); the IDs come from the game connection."""
    if self.players_job:
      self.root.after_cancel(self.players_job)
      self.players_job = None
    if not self.client:
      return
    host, port = self.target

    def work():
      try:
        result = query_status(host, port)
      except Exception:  # noqa: BLE001
        result = None
      self.events.put(("_status", result))

    if now:
      threading.Thread(target=work, daemon=True).start()
    self.players_job = self.root.after(
        PLAYER_REFRESH_MS,
        lambda: (threading.Thread(target=work, daemon=True).start(),
                 self._schedule_status_refresh()))

  def _on_status(self, result):
    if result:
      self.status_info = result["info"]
      self.status_players = result["players"]
      mapname = result["info"].get("mapname")
      if mapname:
        self.lbl_map.config(text=f"Map: {mapname}")
    self._render_players()

  def _my_id(self) -> int | None:
    return self.client.client_num if self.client else None

  def _render_players(self):
    t = self.txt_players
    t.config(state="normal")
    t.delete("1.0", "end")
    stats = {}
    for score, ping, name in self.status_players:
      stats.setdefault(name, (score, ping))
      stats.setdefault(plain_name(name).lower(), (score, ping))
    players = self.client.players() if self.client else {}
    maxc = self.status_info.get("sv_maxclients", "?")
    if players:
      self.lbl_players.config(text=f"Players {len(players)}/{maxc}")
      t.insert("end", f"{'ID':>2}  {'NAME':<22} {'SCORE':>5} {'PING':>6}\n", "dim")
      me = self._my_id()
      for cid in sorted(players):
        name = players[cid]["name"]
        t.insert("end", f"{cid:>2}  ", "dim")
        for seg, code in parse_q3_segments(name):
          t.insert("end", seg, (f"c_{code}", "clickname"))
        pad = max(1, 22 - len(plain_name(name)))
        extra = ""
        if cid == me:
          extra = " (you)"
        elif players[cid]["team"] == "3":
          extra = " (spec)"
        score, ping = self._stats_for(name, stats)
        ping_txt = "BOT" if ping == 0 else (f"{ping}ms" if ping != "" else "")
        t.insert("end", extra, "dim")
        t.insert("end", " " * max(1, pad - len(extra)) +
                 f"{score!s:>5} {ping_txt:>6}\n", "dim")
    elif self.status_players:
      self.lbl_players.config(text=f"Players {len(self.status_players)}/{maxc}")
      for score, ping, name in self.status_players:
        t.insert("end", f"{score:>4} ", "dim")
        for seg, code in parse_q3_segments(name):
          t.insert("end", seg, (f"c_{code}", "clickname"))
        t.insert("end", "  BOT\n" if ping == 0 else f"  {ping}ms\n", "dim")
    else:
      t.insert("end", "Connect to see the players", "dim")
    t.config(state="disabled")

  def _stats_for(self, name: str, stats: dict) -> tuple:
    """Score and ping from getstatus. Its names are cut to 31 characters."""
    found = stats.get(name) or stats.get(plain_name(name).lower())
    if found:
      return found
    for score, ping, short in self.status_players:
      if len(short) >= 10 and name.startswith(short):
        return score, ping
    return "", ""

  def _find_id(self, name: str) -> int | None:
    """Client ID for a name (exact first, then ignoring colors and case)."""
    if not self.client:
      return None
    players = self.client.players()
    for cid, p in players.items():
      if p["name"] == name:
        return cid
    key = plain_name(name).lower()
    for cid, p in players.items():
      if plain_name(p["name"]).lower() == key:
        return cid
    return None

  # ---------- clickable names ----------
  def _on_name_click(self, widget: tk.Text, event):
    index = widget.index(f"@{event.x},{event.y}")
    rng = widget.tag_prevrange("clickname", f"{index}+1c")
    if not rng:
      return
    name = widget.get(*rng).strip()
    if not name:
      return
    cid = self._find_id(name)
    self.name_menu.delete(0, "end")
    label = f"{name}  (ID {cid})" if cid is not None else name
    self.name_menu.add_command(label=label, state="disabled")
    self.name_menu.add_separator()
    self.name_menu.add_command(label="Whisper", command=lambda: self.open_whisper(name))
    self.name_menu.add_command(label="Mention", command=lambda: self.mention(name))
    self.name_menu.tk_popup(event.x_root, event.y_root)

  def mention(self, name: str):
    """Starts a public message with @name."""
    self.nb_right.select(0)  # mentions go to public chat
    self._on_tab_changed()
    prefix = f"@{plain_name(name)} "
    current = self.var_msg.get()
    if not current.startswith(prefix):
      self.var_msg.set(prefix + current)
    self.ent_msg.focus_set()
    self.ent_msg.icursor("end")

  # ---------- whispers ----------
  def whisper_by_id(self):
    raw = self.var_whisper_id.get().strip()
    if not raw.isdigit():
      self._set_status("Type a client ID (the number in the ID column)", "#FF5555")
      return
    cid = int(raw)
    players = self.client.players() if self.client else {}
    if cid not in players:
      self._set_status(f"No player with ID {cid}", "#FF5555")
      return
    self.var_whisper_id.set("")
    self.open_whisper(players[cid]["name"], cid)

  def open_whisper(self, name: str, cid: int | None = None) -> WhisperTab:
    tab = self._whisper_tab(name, cid)
    self.nb_right.select(tab.frame)
    self._on_tab_changed()
    self.ent_msg.focus_set()
    return tab

  def _whisper_tab(self, name: str, cid: int | None = None) -> WhisperTab:
    """Finds or creates the tab for a person."""
    key = plain_name(name).lower()
    tab = self.whispers.get(key)
    if cid is None:
      cid = self._find_id(name)
    if tab:
      if cid is not None:
        tab.client_id = cid
      if "^" in name:  # keep the colored version once we know it
        tab.name = name
      self._update_whisper_header(tab)
      return tab
    tab = WhisperTab(key, name, cid)
    tab.frame = ttk.Frame(self.nb_right, padding=(0, 4, 0, 0))
    header = ttk.Frame(tab.frame)
    header.pack(fill="x")
    tab.lbl_header = ttk.Label(header, font=(UI_FONT, 9, "bold"))
    tab.lbl_header.pack(side="left")
    ttk.Button(header, text="Close",
               command=lambda: self.close_whisper(key)).pack(side="right")
    tab.text = self._dark_text(tab.frame, wrap="word")
    tab.text.master.pack(fill="both", expand=True, pady=(4, 0))
    self.whispers[key] = tab
    self.nb_right.add(tab.frame, text=self._tab_title(tab))
    self._update_whisper_header(tab)
    return tab

  def _update_whisper_header(self, tab: WhisperTab):
    who = plain_name(tab.name)
    where = f"ID {tab.client_id}" if tab.client_id is not None else "not on server"
    tab.lbl_header.config(text=f"Whisper with {who}  ·  {where}")

  @staticmethod
  def _tab_title(tab: WhisperTab) -> str:
    title = plain_name(tab.name)[:16] or "?"
    return f"● {title} ({tab.unread})" if tab.unread else title

  def close_whisper(self, key: str):
    tab = self.whispers.pop(key, None)
    if tab:
      self.nb_right.forget(tab.frame)
      tab.frame.destroy()
      self._update_target()

  def _current_whisper(self) -> WhisperTab | None:
    try:
      selected = self.nb_right.select()
    except tk.TclError:
      return None
    for tab in self.whispers.values():
      if str(tab.frame) == selected:
        return tab
    return None

  def _resolve_id(self, tab: WhisperTab) -> int | None:
    """Re-checks the ID before sending: IDs get reused when people leave."""
    players = self.client.players() if self.client else {}
    if tab.client_id in players and plain_name(
        players[tab.client_id]["name"]).lower() == tab.key:
      return tab.client_id
    tab.client_id = self._find_id(tab.name)
    self._update_whisper_header(tab)
    return tab.client_id

  def _is_me(self, name: str) -> bool:
    me = self._my_id()
    players = self.client.players() if self.client else {}
    if me is not None and me in players:
      return players[me]["name"] == name
    return plain_name(name).lower() == plain_name(self.var_name.get()).lower()

  def _on_whisper(self, name: str, text: str):
    if self._is_me(name):
      return  # the server's copy of a whisper we sent; it is already shown
    tab = self._whisper_tab(name)
    self._append_chat(name, text, widget=tab.text)
    if self._current_whisper() is not tab:
      tab.unread += 1
      self.nb_right.tab(tab.frame, text=self._tab_title(tab))
      self._append(f"Whisper from {plain_name(name)} (see its tab on the right)",
                   style="sys")
      self.root.bell()

  def _on_tab_changed(self):
    tab = self._current_whisper()
    if tab and tab.unread:
      tab.unread = 0
      self.nb_right.tab(tab.frame, text=self._tab_title(tab))
    self._update_target()

  def _update_target(self):
    if hasattr(self, "lbl_count"):
      self._update_count()  # whispers may have a different limit (no prefix/suffix)
    tab = self._current_whisper()
    if tab:
      self.chk_team.config(state="disabled")
      self.lbl_target.config(text=f"To: {plain_name(tab.name)[:14]} (whisper)",
                             fg="#AD1457")
    else:
      self.chk_team.config(state="normal")
      if self.var_team.get():
        self.lbl_target.config(text="To: your team", fg="#1565C0")
      else:
        self.lbl_target.config(text="To: everyone", fg="#2E7D32")

  # ---------- misc ----------
  def _save_settings(self):
    self.settings.update({
        "server": self.var_server.get(),
        "name": self.var_name.get().strip(),
        "reconnect": self.var_reconnect.get(),
        "server_msgs": self.var_server_msgs.get(),
    })
    save_json(CHAT_FILE, self.settings)

  def _on_close(self):
    if self.closed:
      return
    self.closed = True
    self._save_settings()
    for job in (self.pump_job, self.reconnect_job, self.players_job):
      if job:
        try:
          self.root.after_cancel(job)
        except tk.TclError:
          pass
    if self.client:
      self.user_stopped = True
      self.client.stop()
      self.client.join(STOP_GRACE + 0.5)  # long enough to leave the server cleanly
      self.client = None
    self._release_server()
    self.root.destroy()
    if self.on_closed:
      self.on_closed(self)

  def close(self):
    """Closes the window and disconnects (used by the server browser)."""
    self._on_close()

  def focus(self):
    self.root.deiconify()
    self.root.lift()
    self.root.focus_force()

  @property
  def server_text(self) -> str:
    return self.var_server.get()


if __name__ == "__main__":
  root = tk.Tk()
  ChatApp(root)
  root.mainloop()
