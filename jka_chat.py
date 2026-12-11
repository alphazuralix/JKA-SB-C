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
# The client
# ----------------------------------------------------------------------------
PROTOCOL = 26
MAX_RELIABLE = 128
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
    self._pending_cmds: list[str] = []

  # ----- public API (any thread) -----
  def say(self, text: str, team: bool = False):
    text = text.replace('"', "'").replace("\n", " ").replace("\r", " ").strip()
    if text:
      # JA+ takes only the first word of a quoted say, so send it bare.
      self.command(f"{'say_team' if team else 'say'} {text[:149]}")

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
    while not self._stop.is_set():
      now = time.monotonic()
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
        if now - last_send >= PACKET_INTERVAL:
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

  def _userinfo(self) -> str:
    name = "".join(c for c in self.name if c not in '\\;"') or "Padawan"
    pairs = [
        ("name", name), ("rate", "25000"), ("snaps", "20"),
        ("model", "kyle/default"), ("forcepowers", "7-1-032330000000001333"),
        ("color1", "4"), ("color2", "4"), ("handicap", "100"),
        ("sex", "male"), ("cg_predictItems", "1"), ("saber1", "single_1"),
        ("saber2", "none"), ("char_color_red", "255"),
        ("char_color_green", "255"), ("char_color_blue", "255"),
        ("teamtask", "0"), ("password", self.password),
        ("protocol", str(PROTOCOL)), ("qport", str(self.qport)),
        ("challenge", str(self.challenge)),
    ]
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
        else:
          break  # svc_baseline or svc_EOF
    finally:
      self._apply_systeminfo()
      self.have_gamestate = True
      self.snap_time = 0
      mapname = info_value(self.configstrings.get(0, ""), "mapname")
      if mapname:
        self._emit("map", mapname)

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
      self._emit(cmd, translate_refs(arg1.replace("\x19", "")))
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


# ============================================================================
# Chat window
# ============================================================================
import json
import os
import queue
import re
import tkinter as tk
from datetime import datetime
from tkinter import ttk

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


class ChatApp:

  def __init__(self, root, server: str | None = None, autoconnect: bool = False,
               on_closed=None):
    """root is a Tk (standalone) or a Toplevel (opened from the browser).

    server preselects "Name — host:port" or "host:port"; autoconnect joins
    it right away; on_closed(app) is called after the window closes.
    """
    self.root = root
    root.title(f"{APP_NAME} — {server}" if server else APP_NAME)
    root.geometry("980x620")
    root.minsize(700, 420)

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

    self._build_ui()
    self._load_servers()
    if server:
      self.var_server.set(server)
    root.protocol("WM_DELETE_WINDOW", self._on_close)
    self.pump_job = root.after(100, self._pump_events)
    if autoconnect:
      root.after(150, self.connect)

  # ---------- UI ----------
  def _build_ui(self):
    top = ttk.Frame(self.root, padding=(10, 8, 10, 4))
    top.pack(fill="x")

    ttk.Label(top, text="Server:").pack(side="left")
    self.var_server = tk.StringVar(value=self.settings.get("server", ""))
    self.cmb_server = ttk.Combobox(top, textvariable=self.var_server, width=38)
    self.cmb_server.pack(side="left", padx=(4, 12))

    ttk.Label(top, text="Name:").pack(side="left")
    self.var_name = tk.StringVar(value=self.settings.get("name", "Padawan"))
    ttk.Entry(top, textvariable=self.var_name, width=20).pack(
        side="left", padx=(4, 12)
    )

    self.btn_connect = ttk.Button(top, text="Connect", command=self.toggle_connect)
    self.btn_connect.pack(side="left")

    self.var_reconnect = tk.BooleanVar(value=self.settings.get("reconnect", True))
    ttk.Checkbutton(top, text="Auto-reconnect", variable=self.var_reconnect).pack(
        side="left", padx=(12, 0)
    )
    self.var_server_msgs = tk.BooleanVar(value=self.settings.get("server_msgs", True))
    ttk.Checkbutton(
        top, text="Server messages", variable=self.var_server_msgs
    ).pack(side="left", padx=(8, 0))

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

    self.txt_chat = self._dark_text(paned, wrap="word")
    paned.add(self.txt_chat.master, weight=4)
    self.txt_chat.tag_configure("time", foreground="#777777")
    self.txt_chat.tag_configure("sys", foreground="#9AA5B1",
                                font=(MONO_FONT, 10, "italic"))
    self.txt_chat.tag_configure("team", foreground="#55CCFF")

    right = ttk.Frame(paned)
    paned.add(right, weight=1)
    self.lbl_players = ttk.Label(right, text="Players", font=(UI_FONT, 9, "bold"))
    self.lbl_players.pack(anchor="w")
    self.txt_players = self._dark_text(right, wrap="none")
    self.txt_players.master.pack(fill="both", expand=True)
    self.txt_players.tag_configure("dim", foreground="#888888")

    bottom = ttk.Frame(self.root, padding=(10, 0, 10, 10))
    bottom.pack(fill="x")
    self.var_team = tk.BooleanVar(value=False)
    ttk.Checkbutton(bottom, text="Team", variable=self.var_team).pack(side="left")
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
    # allow selecting and copying text even though it is read-only
    text.bind("<1>", lambda _e: text.focus_set())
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
    self.lbl_count.config(text=f"{n}/149", foreground="red" if n > 149 else "gray")

  def _history_move(self, step):
    if not self.history:
      return "break"
    self.history_pos = max(0, min(len(self.history), self.history_pos + step))
    self.var_msg.set(self.history[self.history_pos]
                     if self.history_pos < len(self.history) else "")
    self.ent_msg.icursor("end")
    return "break"

  # ---------- chat log ----------
  def _append(self, raw: str, prefix: str = "", style: str | None = None):
    at_bottom = self.txt_chat.yview()[1] >= 0.999
    self.txt_chat.config(state="normal")
    self.txt_chat.insert("end", datetime.now().strftime("[%H:%M] "), "time")
    if prefix:
      self.txt_chat.insert("end", prefix, "team")
    if style == "sys":
      self.txt_chat.insert("end", strip_colors(raw), "sys")
    else:
      for seg, code in parse_q3_segments(raw):
        self.txt_chat.insert("end", seg, f"c_{code}")
    self.txt_chat.insert("end", "\n")
    lines = int(self.txt_chat.index("end-1c").split(".")[0])
    if lines > MAX_CHAT_LINES:
      self.txt_chat.delete("1.0", f"{lines - MAX_CHAT_LINES}.0")
    self.txt_chat.config(state="disabled")
    if at_bottom:
      self.txt_chat.see("end")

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

  def connect(self):
    if self.reconnect_job:
      self.root.after_cancel(self.reconnect_job)
      self.reconnect_job = None
    try:
      host, port = parse_address(self.var_server.get())
    except ValueError:
      self._set_status("Enter a server like 1.2.3.4:29070", "#FF5555")
      return
    name = self.var_name.get().strip() or "Padawan"
    self._save_settings()
    self.user_stopped = False
    self.target = (host, port)
    self.client = JKAClient(host, port, name,
                            lambda k, t: self.events.put((k, t)))
    self.client.start()
    self.btn_connect.config(text="Disconnect")
    self._append(f"Connecting to {host}:{port} as {name}...", style="sys")
    self._refresh_players()

  def send(self):
    text = self.var_msg.get().strip()
    if not text or not self.client:
      return
    self.client.say(text, team=self.var_team.get())
    self.history.append(text)
    self.history = self.history[-50:]
    self.history_pos = len(self.history)
    self.var_msg.set("")

  def _pump_events(self):
    try:
      while True:
        kind, text = self.events.get_nowait()
        self._handle_event(kind, text)
    except queue.Empty:
      pass
    if not self.closed:
      self.pump_job = self.root.after(100, self._pump_events)

  def _handle_event(self, kind, text):
    if kind == "_players":
      self._show_players(text)
    elif kind == "status":
      self._set_status(text)
    elif kind == "connected":
      host, port = self.target
      self._set_status(f"Connected to {host}:{port} (spectating)", "#55FF55")
      self._append("Connected. You are spectating; chat away.", style="sys")
      self.btn_send.config(state="normal")
      self.ent_msg.focus_set()
    elif kind == "map":
      self.lbl_map.config(text=f"Map: {text}")
    elif kind == "chat":
      self._append(text)
    elif kind == "tchat":
      self._append(text, prefix="(team) ")
    elif kind in ("print", "center"):
      if self.var_server_msgs.get() and not self._is_noise(text):
        self._append(text, prefix="* " if kind == "center" else "")
    elif kind == "error":
      self._append(text, style="sys")
    elif kind == "disconnected":
      self._on_disconnected(text)

  @staticmethod
  def _is_noise(text: str) -> bool:
    plain = strip_colors(text).strip()
    return (not plain or set(plain) <= set("-=_ ")
            or "plugin version" in plain or "client plugin" in plain)

  def _on_disconnected(self, reason):
    self.client = None
    self.btn_connect.config(text="Connect", state="normal")
    self.btn_send.config(state="disabled")
    if self.players_job:
      self.root.after_cancel(self.players_job)
      self.players_job = None
    if self.user_stopped:
      self._set_status("Disconnected")
      self._append("Disconnected.", style="sys")
      return
    self._set_status(f"Disconnected: {reason or 'unknown reason'}", "#FF5555")
    self._append(f"Disconnected: {reason or 'unknown reason'}", style="sys")
    if self.var_reconnect.get() and any(r in reason for r in RETRY_REASONS):
      self._append(f"Reconnecting in {RECONNECT_DELAY_MS // 1000}s...", style="sys")
      self.reconnect_job = self.root.after(RECONNECT_DELAY_MS, self.connect)

  # ---------- players panel ----------
  def _refresh_players(self):
    if not self.client:
      return
    host, port = self.target

    def work():
      try:
        result = query_status(host, port)
      except Exception:  # noqa: BLE001
        result = None
      self.events.put(("_players", result))

    threading.Thread(target=work, daemon=True).start()
    self.players_job = self.root.after(PLAYER_REFRESH_MS, self._refresh_players)

  def _show_players(self, result):
    t = self.txt_players
    t.config(state="normal")
    t.delete("1.0", "end")
    if not result:
      t.insert("end", "Player list unavailable", "dim")
    else:
      players = result["players"]
      maxc = result["info"].get("sv_maxclients", "?")
      self.lbl_players.config(text=f"Players {len(players)}/{maxc}")
      for score, ping, name in players:
        t.insert("end", f"{score:>4} ", "dim")
        for seg, code in parse_q3_segments(name):
          t.insert("end", seg, f"c_{code}")
        t.insert("end", "  BOT\n" if ping == 0 else f"  {ping}ms\n", "dim")
    t.config(state="disabled")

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
      self.client.join(1.5)
      self.client = None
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
