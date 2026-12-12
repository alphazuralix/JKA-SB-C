# SPDX-License-Identifier: GPL-2.0-only
"""JKA Server Browser & Chat for Android (Kivy).

Uses the same network code as the desktop apps (jka_chat.py: JKAClient and
helpers). On the phone that file sits next to this one; when run from the
repo on a PC, it is picked up from the parent folder.
"""
from __future__ import annotations

__version__ = "1.5.0"  # read by buildozer for the APK version

import json
import os
import queue
import re
import ssl
import sys
import threading
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if not os.path.exists(os.path.join(HERE, "jka_chat.py")):
  sys.path.insert(0, os.path.dirname(HERE))

from jka_chat import (  # noqa: E402
    DEFAULT_SERVERS, Q3_COLORS, STOP_GRACE,
    parse_address, parse_q3_segments, query_status, strip_colors,
)

from kivy.app import App  # noqa: E402
from kivy.clock import Clock  # noqa: E402
from kivy.core.clipboard import Clipboard  # noqa: E402
from kivy.core.window import Window  # noqa: E402
from kivy.metrics import dp, sp  # noqa: E402
from kivy.uix.boxlayout import BoxLayout  # noqa: E402
from kivy.uix.button import Button  # noqa: E402
from kivy.uix.label import Label  # noqa: E402
from kivy.uix.popup import Popup  # noqa: E402
from kivy.uix.screenmanager import NoTransition, Screen, ScreenManager  # noqa: E402
from kivy.uix.scrollview import ScrollView  # noqa: E402
from kivy.uix.switch import Switch  # noqa: E402
from kivy.uix.widget import Widget  # noqa: E402
from kivy.uix.textinput import TextInput  # noqa: E402
from kivy.uix.togglebutton import ToggleButton  # noqa: E402
from kivy.utils import escape_markup, platform  # noqa: E402

from hub import DEFAULT_SETTINGS, sound_for  # noqa: E402
from link import LocalLink, RemoteLink  # noqa: E402

MAX_LINES = 400
STATUS_REFRESH_S = 10
MONO = "data/fonts/RobotoMono-Regular.ttf"  # ships with Kivy
GAMETYPES_SHORT = {"0": "FFA", "1": "Holocron", "2": "Jedi Master", "3": "Duel",
                   "4": "Power Duel", "6": "Team FFA", "7": "Siege", "8": "CTF"}

BG = (0.10, 0.10, 0.11, 1)
BAR = (0.16, 0.16, 0.18, 1)
GREEN, RED, GREY = "#55FF55", "#FF5555", "#AAAAAA"

# Update check: the newest GitHub release, read once per start (no account needed).
RELEASES_API = "https://api.github.com/repos/alphazuralix/JKA-SB-C/releases/latest"
RELEASES_PAGE = "https://github.com/alphazuralix/JKA-SB-C/releases/latest"
UPDATE_CHECK_DELAY_S = 3

# Screens at least this wide (in dp) get every button in the top bars; narrower
# ones (e.g. the Galaxy Z Fold cover screen) get a "Menu" button instead.
WIDE_DP = 600
PACKAGE = "io.github.alphazuralix.jkachat"
SERVICE_CLASS = PACKAGE + ".ServiceChat"  # buildozer.spec: services = Chat:...
SERVICE_WAIT_S = 15
SOUND_PICK_REQUEST = 4711
MAX_SAY = 149              # the game's chat line limit
APP_DEFAULTS = {           # app-only settings (the Hub's are in hub.DEFAULT_SETTINGS)
    "msg_prefix": "",      # added before every message you send (e.g. a color code)
    "msg_suffix": "",      # added after it
    "affix_whispers": True,  # also add them to whispers
}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def plain(name: str) -> str:
  return strip_colors(name).strip()


def colored(raw: str) -> str:
  """Quake 3 ^colors -> Kivy markup."""
  return "".join(f"[color={Q3_COLORS[code]}]{escape_markup(seg)}[/color]"
                 for seg, code in parse_q3_segments(raw))


def tinted(text: str, color: str) -> str:
  return f"[color={color}]{escape_markup(text)}[/color]"


def stamp() -> str:
  return tinted(datetime.now().strftime("%H:%M "), "#777777")


def load_json(path, default):
  try:
    with open(path, "r", encoding="utf-8") as f:
      return json.load(f)
  except (OSError, ValueError):
    return default


def save_json(path, data):
  try:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
      json.dump(data, f, indent=2)
  except OSError:
    pass


def key_of(server: dict) -> str:
  return f"{server['host']}:{server['port']}"


# ---------------------------------------------------------------------------
# widgets
# ---------------------------------------------------------------------------
class WrapLabel(Label):
  """A label that wraps to its width and grows to fit its text."""

  def __init__(self, **kw):
    kw.setdefault("markup", True)
    kw.setdefault("size_hint_y", None)
    kw.setdefault("halign", "left")
    kw.setdefault("valign", "top")
    kw.setdefault("font_size", sp(15))
    super().__init__(**kw)
    self.bind(width=lambda *_: setattr(self, "text_size", (self.width, None)))
    self.bind(texture_size=lambda *_: setattr(self, "height", self.texture_size[1]))


class LeftButton(Button):
  """Button with left-aligned, wrapping markup text."""

  def __init__(self, **kw):
    kw.setdefault("markup", True)
    kw.setdefault("halign", "left")
    kw.setdefault("valign", "middle")
    kw.setdefault("padding", (dp(12), dp(6)))
    super().__init__(**kw)
    self.bind(size=lambda *_: setattr(
        self, "text_size", (self.width - dp(24), self.height)))


class Log(ScrollView):
  """Scrolling list of markup lines; [ref=...] parts call on_ref."""

  def __init__(self, on_ref=None, font_name=None, stick_bottom=True, **kw):
    super().__init__(do_scroll_x=False, bar_width=dp(5), **kw)
    self.on_ref = on_ref
    self.stick_bottom = stick_bottom  # chat sticks to the newest line; lists to the top
    self.font_name = font_name
    self.box = BoxLayout(orientation="vertical", size_hint_y=None,
                         spacing=dp(3), padding=(dp(8), dp(6)))
    self.box.bind(minimum_height=self.box.setter("height"))
    self.add_widget(self.box)

  def add(self, markup: str):
    at_bottom = self.scroll_y <= 0.02 or self.box.height <= self.height
    kw = {"font_name": self.font_name} if self.font_name else {}
    lbl = WrapLabel(text=markup, **kw)
    if self.on_ref:
      lbl.bind(on_ref_press=lambda _l, ref: self.on_ref(ref))
    self.box.add_widget(lbl)
    if len(self.box.children) > MAX_LINES:
      self.box.remove_widget(self.box.children[-1])  # oldest line
    if self.stick_bottom and at_bottom:
      Clock.schedule_once(lambda _dt: setattr(self, "scroll_y", 0), 0.05)

  def clear(self):
    self.box.clear_widgets()


def bar(**kw) -> BoxLayout:
  kw.setdefault("size_hint_y", None)
  kw.setdefault("height", dp(50))
  kw.setdefault("spacing", dp(6))
  kw.setdefault("padding", (dp(6), dp(5)))
  return BoxLayout(**kw)


def small_button(text, on_press, width=dp(90), **kw):
  b = Button(text=text, size_hint_x=None, width=width, **kw)
  b.bind(on_press=lambda *_: on_press())
  return b


def version_tuple(text: str) -> tuple[int, ...]:
  """'v1.10.2' -> (1, 10, 2); anything unparsable -> ()."""
  m = re.match(r"v?(\d+(?:\.\d+)*)", (text or "").strip())
  return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def fetch_latest_release(timeout: float = 10) -> dict | None:
  """{'version', 'url'} of the newest release, or None on any error."""
  try:
    try:
      import certifi
      ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
      ctx = ssl.create_default_context()
    req = urllib.request.Request(RELEASES_API, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "JKA-Chat-Android"})
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
      data = json.load(r)
  except Exception:  # noqa: BLE001  (offline, rate limit, ...: just skip)
    return None
  tag = data.get("tag_name", "")
  if not version_tuple(tag) or data.get("draft") or data.get("prerelease"):
    return None
  url = next((a.get("browser_download_url") for a in data.get("assets", [])
              if a.get("name", "").lower().endswith(".apk")), None)
  return {"version": tag.lstrip("v"), "url": url or data.get("html_url") or RELEASES_PAGE}


def open_url(url: str):
  """Open a link in the phone's browser (Android) or the default browser (PC)."""
  if platform == "android":
    try:
      from jnius import autoclass, cast
      Intent = autoclass("android.content.Intent")
      Uri = autoclass("android.net.Uri")
      activity = autoclass("org.kivy.android.PythonActivity").mActivity
      intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
      cast("android.app.Activity", activity).startActivity(intent)
      return
    except Exception:  # noqa: BLE001
      pass
  try:
    import webbrowser
    webbrowser.open(url)
  except Exception:  # noqa: BLE001
    Clipboard.copy(url)


def is_wide() -> bool:
  return Window.width >= dp(WIDE_DP)


# ----- Android helpers (all no-ops or fallbacks on a PC) -----
def android_activity():
  from jnius import autoclass
  return autoclass("org.kivy.android.PythonActivity").mActivity


def use_adjust_resize():
  """Let Android shrink the app above the keyboard (instead of sliding the
  whole screen up), so the message box and the latest lines stay visible."""
  if platform != "android":
    return
  try:
    from android.runnable import run_on_ui_thread
    from jnius import autoclass
    params = autoclass("android.view.WindowManager$LayoutParams")

    @run_on_ui_thread
    def apply():
      android_activity().getWindow().setSoftInputMode(params.SOFT_INPUT_ADJUST_RESIZE)
    apply()
  except Exception:  # noqa: BLE001
    pass


def keyboard_overlap() -> int:
  """Pixels of the app hidden by the on-screen keyboard (0 on a PC).

  Kivy's window on Android doesn't shrink for the keyboard, so measure it: the
  part of the app's area below the visible frame is under the keyboard."""
  if platform != "android":
    return 0
  try:
    from jnius import autoclass
    Rect = autoclass("android.graphics.Rect")
    window = android_activity().getWindow()
    visible = Rect()
    window.getDecorView().getWindowVisibleDisplayFrame(visible)
    content = Rect()
    window.findViewById(0x01020002).getGlobalVisibleRect(content)  # android.R.id.content
    app_bottom = content.top + int(Window.height)
    overlap = app_bottom - visible.bottom
    return overlap if overlap > dp(80) else 0  # ignore small differences (bars)
  except Exception:  # noqa: BLE001
    return 0


def service_folder() -> str:
  return os.environ.get("ANDROID_PRIVATE") or App.get_running_app().user_data_dir


def start_service(text: str) -> bool:
  try:
    from jnius import autoclass
    autoclass(SERVICE_CLASS).start(android_activity(), "", "JKA Chat", text, "")
    return True
  except Exception:  # noqa: BLE001
    return False


def request_notification_permission():
  """Android 13+ asks once before an app may show notifications."""
  try:
    from jnius import autoclass
    if autoclass("android.os.Build$VERSION").SDK_INT < 33:
      return
    from android.permissions import check_permission, request_permissions
    perm = "android.permission.POST_NOTIFICATIONS"
    if not check_permission(perm):
      request_permissions([perm])
  except Exception:  # noqa: BLE001
    pass


def sound_title(value: str | None) -> str:
  if not value or value == "default":
    return "Phone default"
  if value == "silent":
    return "Silent"
  if platform == "android":
    try:
      from jnius import autoclass
      rm = autoclass("android.media.RingtoneManager")
      uri = autoclass("android.net.Uri").parse(value)
      ctx = android_activity()
      ring = rm.getRingtone(ctx, uri)
      if ring:
        return ring.getTitle(ctx)
    except Exception:  # noqa: BLE001
      pass
  return "Custom sound"


def pick_sound(current: str | None, on_pick):
  """Opens the phone's own sound picker; on_pick(value) gets "default",
  "silent" or the chosen sound's URI. Returns False where there is none."""
  if platform != "android":
    return False
  try:
    from android import activity
    from jnius import autoclass, cast
    rm = autoclass("android.media.RingtoneManager")
    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")
    default_uri = autoclass("android.provider.Settings$System").DEFAULT_NOTIFICATION_URI
    intent = Intent(rm.ACTION_RINGTONE_PICKER)
    intent.putExtra(rm.EXTRA_RINGTONE_TYPE, rm.TYPE_NOTIFICATION)
    intent.putExtra(rm.EXTRA_RINGTONE_SHOW_DEFAULT, True)
    intent.putExtra(rm.EXTRA_RINGTONE_SHOW_SILENT, True)
    if current and current not in ("default", "silent"):
      existing = Uri.parse(current)
    elif current == "silent":
      existing = None
    else:
      existing = default_uri
    if existing is not None:
      intent.putExtra(rm.EXTRA_RINGTONE_EXISTING_URI,
                      cast("android.os.Parcelable", existing))

    def on_result(request, result, data):
      if request != SOUND_PICK_REQUEST:
        return
      activity.unbind(on_activity_result=on_result)
      if result != -1 or data is None:  # -1 = RESULT_OK
        return
      uri = data.getParcelableExtra(rm.EXTRA_RINGTONE_PICKED_URI)
      if uri is None:
        value = "silent"
      else:
        uri = cast("android.net.Uri", uri)
        value = "default" if uri.equals(default_uri) else uri.toString()
      Clock.schedule_once(lambda _dt: on_pick(value))

    activity.bind(on_activity_result=on_result)
    android_activity().startActivityForResult(intent, SOUND_PICK_REQUEST)
    return True
  except Exception:  # noqa: BLE001
    return False


def open_notification_settings():
  try:
    from jnius import autoclass
    Settings = autoclass("android.provider.Settings")
    Intent = autoclass("android.content.Intent")
    intent = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
    intent.putExtra(Settings.EXTRA_APP_PACKAGE, PACKAGE)
    android_activity().startActivity(intent)
    return True
  except Exception:  # noqa: BLE001
    return False


def text_popup(title: str, text: str, on_ok, hint: str = ""):
  """A popup with one text field and OK / Cancel."""
  box = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(8))
  inp = TextInput(text=text, hint_text=hint, multiline=False, size_hint_y=None,
                  height=dp(46), font_size=sp(16))
  buttons = BoxLayout(size_hint_y=None, height=dp(50), spacing=dp(8))
  popup = Popup(title=title, content=box, size_hint=(0.9, None), height=dp(200),
                title_size=sp(16))

  def ok(*_):
    value = inp.text.strip()
    popup.dismiss()
    if value:
      on_ok(value)
  inp.bind(on_text_validate=ok)
  for label, action in (("OK", ok), ("Cancel", lambda *_: popup.dismiss())):
    b = Button(text=label)
    b.bind(on_press=action)
    buttons.add_widget(b)
  box.add_widget(inp)
  box.add_widget(buttons)
  popup.open()


def info_popup(title: str, text: str):
  box = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(8))
  box.add_widget(WrapLabel(text=text, markup=True))
  close = Button(text="OK", size_hint_y=None, height=dp(48))
  box.add_widget(close)
  popup = Popup(title=title, content=box, size_hint=(0.9, None), height=dp(260),
                title_size=sp(16))
  close.bind(on_press=lambda *_: popup.dismiss())
  popup.open()


def choice_popup(title: str, options: list[tuple[str, callable]]):
  """A popup with one button per option (plus Cancel)."""
  box = BoxLayout(orientation="vertical", spacing=dp(6), padding=dp(6))
  popup = Popup(title=title, content=box, size_hint=(0.85, None),
                height=dp(60) + dp(56) * (len(options) + 1), title_size=sp(16))
  for label, action in options + [("Cancel", None)]:
    b = Button(text=label, size_hint_y=None, height=dp(50))

    def run(*_a, action=action):
      popup.dismiss()
      if action:
        action()
    b.bind(on_press=run)
    box.add_widget(b)
  popup.open()


# ---------------------------------------------------------------------------
# Servers screen
# ---------------------------------------------------------------------------
class ServersScreen(Screen):

  def __init__(self, app: "JKAApp", **kw):
    super().__init__(name="servers", **kw)
    self.app = app
    self.results: dict[str, dict] = {}
    root = BoxLayout(orientation="vertical")

    self.topbar = bar()
    root.add_widget(self.topbar)
    self.layout_top()
    Window.bind(width=lambda *_: self.layout_top())

    name_row = bar(height=dp(48))
    name_row.add_widget(Label(text="Name:", size_hint_x=None, width=dp(60)))
    self.inp_name = TextInput(text=app.settings.get("name", "Padawan"),
                              multiline=False, font_size=sp(16))
    self.inp_name.bind(text=lambda _i, v: app.set_setting("name", v.strip()))
    name_row.add_widget(self.inp_name)
    root.add_widget(name_row)

    self.btn_resume = Button(text="", size_hint_y=None, height=0, opacity=0,
                             markup=True, background_color=(0.2, 0.55, 0.25, 1))
    self.btn_resume.bind(on_press=lambda *_: app.open_connected())
    root.add_widget(self.btn_resume)

    self.btn_update = Button(text="", size_hint_y=None, height=0, opacity=0,
                             disabled=True, markup=True,
                             background_color=(0.2, 0.4, 0.75, 1))
    self.btn_update.bind(on_press=lambda *_: app.update_menu())
    root.add_widget(self.btn_update)

    self.list = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4),
                          padding=(dp(6), dp(4)))
    self.list.bind(minimum_height=self.list.setter("height"))
    scroll = ScrollView(do_scroll_x=False)
    scroll.add_widget(self.list)
    root.add_widget(scroll)
    root.add_widget(Label(text="Tap a server to chat · green = connected · ... for details",
                          size_hint_y=None, height=dp(28), color=(0.6, 0.6, 0.6, 1),
                          font_size=sp(13)))
    self.add_widget(root)
    self.render()

  def layout_top(self):
    """All buttons on wide screens; Add + Menu on narrow ones."""
    top = self.topbar
    top.clear_widgets()
    title = Label(text="[b]JKA Servers[/b]", markup=True, font_size=sp(19),
                  halign="left", valign="middle", shorten=True)
    title.bind(size=lambda l, s: setattr(l, "text_size", s))
    top.add_widget(title)
    top.add_widget(small_button("Add", self.add_server, width=dp(72)))
    if is_wide():
      top.add_widget(small_button("Refresh", self.refresh))
      top.add_widget(small_button("Settings", self.app.show_settings))
    else:
      top.add_widget(small_button("Menu", lambda: choice_popup("JKA Servers", [
          ("Refresh", self.refresh),
          ("Settings", self.app.show_settings),
      ]), width=dp(76)))

  def on_pre_enter(self, *_):
    self.update_resume()
    self.refresh()

  def show_update(self, version: str | None):
    """Show (or hide, with None) the blue 'update available' bar."""
    if version:
      self.btn_update.text = (f"[b]Update available: v{escape_markup(version)}[/b]"
                              f" · you have v{__version__} · tap")
      self.btn_update.height, self.btn_update.opacity = dp(46), 1
      self.btn_update.disabled = False
    else:
      self.btn_update.height, self.btn_update.opacity = 0, 0
      self.btn_update.disabled = True

  def update_resume(self):
    live = self.app.connected_chats()
    if len(live) == 1:
      self.btn_resume.text = f"Connected to {escape_markup(live[0].title)} · open chat"
    elif live:
      self.btn_resume.text = f"Connected to {len(live)} servers · open a chat"
    if live:
      self.btn_resume.height, self.btn_resume.opacity = dp(46), 1
    else:
      self.btn_resume.height, self.btn_resume.opacity = 0, 0
    keys = sorted(c.key for c in live)
    if keys != getattr(self, "shown_live", None):
      self.shown_live = keys
      self.render()

  def render(self):
    self.list.clear_widgets()
    for server in self.app.servers:
      key = key_of(server)
      res = self.results.get(key)
      name = server.get("name") or key
      if res is None:
        line2 = tinted("checking...", GREY)
      elif res.get("error"):
        line2 = tinted("offline", RED)
      else:
        info = res["data"]["info"]
        if not server.get("name"):
          name = info.get("sv_hostname", key)
        gt = GAMETYPES_SHORT.get(info.get("g_gametype", ""), "")
        line2 = tinted(f"{info.get('mapname', '?')}  {gt}  "
                       f"{len(res['data']['players'])}/{info.get('sv_maxclients', '?')}"
                       f"  {res['ping']}ms", GREY)
      row = BoxLayout(size_hint_y=None, height=dp(64), spacing=dp(4))
      main = LeftButton(text=f"{colored(name)}\n{line2}", font_size=sp(16))
      if self.app.is_connected(key):  # green rows: servers you're on
        main.background_color = (0.45, 1.6, 0.55, 1)
      main.bind(on_press=lambda *_a, s=server: self.app.open_chat(s))
      row.add_widget(main)
      row.add_widget(small_button("...", lambda s=server: self.server_menu(s),
                                  width=dp(54)))
      self.list.add_widget(row)

  def refresh(self):
    for server in list(self.app.servers):
      threading.Thread(target=self._query, args=(server,), daemon=True).start()

  def _query(self, server):
    import time
    start = time.perf_counter()
    try:
      data = query_status(server["host"], server["port"])
      res = {"data": data, "ping": int((time.perf_counter() - start) * 1000)}
    except Exception as e:  # noqa: BLE001
      res = {"error": str(e)}
    Clock.schedule_once(lambda _dt: self._store(server, res))

  def _store(self, server, res):
    self.results[key_of(server)] = res
    self.render()

  # ----- add / remove / details -----
  def add_server(self):
    box = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(8))
    addr = TextInput(hint_text="ip:port  (e.g. 1.2.3.4:29070)", multiline=False,
                     size_hint_y=None, height=dp(46), font_size=sp(16))
    name = TextInput(hint_text="Name (optional)", multiline=False,
                     size_hint_y=None, height=dp(46), font_size=sp(16))
    msg = Label(text="", size_hint_y=None, height=dp(24), color=(1, 0.4, 0.4, 1))
    buttons = BoxLayout(size_hint_y=None, height=dp(50), spacing=dp(8))
    popup = Popup(title="Add server", content=box, size_hint=(0.9, None),
                  height=dp(300))

    def do_add(*_):
      try:
        host, port = parse_address(addr.text)
      except ValueError:
        msg.text = "Enter an address like 1.2.3.4:29070"
        return
      server = {"name": name.text.strip(), "host": host, "port": port}
      if any(key_of(s) == key_of(server) for s in self.app.servers):
        msg.text = "That server is already in the list"
        return
      self.app.servers.append(server)
      self.app.save_servers()
      popup.dismiss()
      self.render()
      threading.Thread(target=self._query, args=(server,), daemon=True).start()

    add_btn = Button(text="Add")
    add_btn.bind(on_press=do_add)
    cancel = Button(text="Cancel")
    cancel.bind(on_press=lambda *_: popup.dismiss())
    buttons.add_widget(add_btn)
    buttons.add_widget(cancel)
    for w in (addr, name, msg, buttons):
      box.add_widget(w)
    popup.open()

  def server_menu(self, server):
    key = key_of(server)
    choice_popup(server.get("name") or key, [
        ("Chat", lambda: self.app.open_chat(server)),
        ("Details", lambda: self.details(server)),
        (f"Copy  connect {key}", lambda: Clipboard.copy(f"connect {key}")),
        ("Remove from list", lambda: self.remove(server)),
    ])

  def remove(self, server):
    self.app.servers = [s for s in self.app.servers if key_of(s) != key_of(server)]
    self.app.save_servers()
    self.render()

  def details(self, server):
    res = self.results.get(key_of(server))
    log = Log(font_name=MONO, stick_bottom=False)
    if not res or res.get("error"):
      log.add(tinted("No answer from the server.", RED))
    else:
      info = res["data"]["info"]
      log.add(colored(info.get("sv_hostname", key_of(server))))
      log.add(tinted(f"{key_of(server)}  ·  {res['ping']}ms", GREY))
      gt = GAMETYPES_SHORT.get(info.get("g_gametype", ""), info.get("g_gametype", ""))
      log.add(f"Map: {escape_markup(info.get('mapname', '?'))}   Type: {gt}")
      log.add(f"Mod: {escape_markup(info.get('gamename', 'basejka'))}")
      log.add(f"Players: {len(res['data']['players'])}/{info.get('sv_maxclients', '?')}")
      log.add("")
      for score, ping, name in res["data"]["players"]:
        p = "BOT" if ping == 0 else f"{ping}ms"
        log.add(tinted(f"{score:>4} {p:>6}  ", GREY) + colored(name))
    box = BoxLayout(orientation="vertical", spacing=dp(6))
    box.add_widget(log)
    close = Button(text="Close", size_hint_y=None, height=dp(48))
    box.add_widget(close)
    popup = Popup(title=server.get("name") or key_of(server), content=box,
                  size_hint=(0.95, 0.85))
    close.bind(on_press=lambda *_: popup.dismiss())
    popup.open()


# ---------------------------------------------------------------------------
# Chat screen
# ---------------------------------------------------------------------------
class WhisperTab:

  def __init__(self, key, name, client_id, log, button):
    self.key, self.name, self.client_id = key, name, client_id
    self.log, self.button = log, button
    self.unread = 0
    self.view: BoxLayout | None = None
    self.header: Label | None = None


class ChatScreen(Screen):

  def __init__(self, app: "JKAApp", server: dict, **kw):
    self.key = key_of(server)
    super().__init__(name="chat:" + self.key, **kw)
    self.app = app
    self.server: dict = dict(server)
    self.title = server.get("name") or self.key
    self.events: queue.Queue = queue.Queue()
    self.status_ev = None
    self.btn_connect: Button | None = None
    self.connect_text = "Connect"
    self.status_players: list = []
    self.status_info: dict = {}
    self.whispers: dict[str, WhisperTab] = {}
    self.current = "chat"
    self.refs: dict[str, str] = {}

    root = BoxLayout(orientation="vertical")
    self.topbar = bar()
    self.lbl_title = Label(text="", markup=True, shorten=True, halign="left",
                           valign="middle", shorten_from="right", font_size=sp(16))
    self.lbl_title.bind(size=lambda l, s: setattr(l, "text_size", s))
    root.add_widget(self.topbar)

    self.lbl_status = Label(text="", markup=True, size_hint_y=None, height=dp(24),
                            font_size=sp(13), halign="left", valign="middle")
    self.lbl_status.bind(size=lambda l, s: setattr(l, "text_size", (s[0] - dp(12), s[1])))
    root.add_widget(self.lbl_status)

    # tab strip: Chat, Players, then one tab per whisper
    self.tabs = BoxLayout(size_hint_x=None, spacing=dp(4), padding=(dp(4), 0))
    self.tabs.bind(minimum_width=self.tabs.setter("width"))
    tab_scroll = ScrollView(do_scroll_y=False, size_hint_y=None, height=dp(44),
                            bar_width=dp(2))
    tab_scroll.add_widget(self.tabs)
    root.add_widget(tab_scroll)
    self.btn_tab_chat = self._tab_button("Chat", "chat")
    self.btn_tab_players = self._tab_button("Players", "players")

    self.content = BoxLayout()
    root.add_widget(self.content)

    self.log_chat = Log(on_ref=self.on_ref)
    self.players_view = BoxLayout(orientation="vertical")
    self.lbl_players = Label(text="Players", size_hint_y=None, height=dp(26),
                             bold=True, halign="left", valign="middle")
    self.lbl_players.bind(size=lambda l, s: setattr(l, "text_size", (s[0] - dp(12), s[1])))
    self.log_players = Log(on_ref=self.on_ref, font_name=MONO, stick_bottom=False)
    id_row = bar(height=dp(50))
    self.lbl_id = Label(text="Whisper ID:", size_hint_x=None, width=dp(100))
    id_row.add_widget(self.lbl_id)
    self.inp_id = TextInput(multiline=False, input_filter="int", font_size=sp(16),
                            size_hint_x=None, width=dp(70))
    self.inp_id.bind(on_text_validate=lambda *_: self.whisper_by_id())
    id_row.add_widget(self.inp_id)
    id_row.add_widget(small_button("Open", self.whisper_by_id, width=dp(80)))
    self.lbl_id_hint = Label(text="tap a name", color=(0.6, 0.6, 0.6, 1),
                             font_size=sp(13))
    id_row.add_widget(self.lbl_id_hint)
    for w in (self.lbl_players, self.log_players, id_row):
      self.players_view.add_widget(w)

    self.lbl_target = Label(text="", markup=True, size_hint_y=None, height=dp(22),
                            font_size=sp(13), halign="left", valign="middle")
    self.lbl_target.bind(size=lambda l, s: setattr(l, "text_size", (s[0] - dp(12), s[1])))
    root.add_widget(self.lbl_target)
    send_row = bar(height=dp(54))
    self.btn_team = ToggleButton(text="Team", size_hint_x=None, width=dp(70))
    self.btn_team.bind(state=lambda *_: self.update_target())
    send_row.add_widget(self.btn_team)
    self.inp_msg = TextInput(multiline=False, font_size=sp(16),
                             hint_text="Message", write_tab=False)
    self.inp_msg.text_validate_unfocus = False
    self.inp_msg.bind(on_text_validate=lambda *_: self.send())
    send_row.add_widget(self.inp_msg)
    send_row.add_widget(small_button("Send", self.send, width=dp(76)))
    root.add_widget(send_row)
    self.add_widget(root)

    self.lbl_title.text = escape_markup(self.title)
    self.select_tab("chat")
    self.layout_top()
    Window.bind(width=lambda *_: self.layout_top())
    Clock.schedule_interval(self.pump, 0.1)

  @property
  def client(self):
    """This server's connection while connected/connecting (None otherwise); it
    offers the same say / tell / players() / client_num / entered as a JKAClient."""
    link = self.app.link
    return link.view(self.key) if link is not None and link.active(self.key) else None

  # ----- top bar: all buttons when wide, a menu when narrow -----
  def layout_top(self):
    top = self.topbar
    top.clear_widgets()
    if self.lbl_title.parent:
      self.lbl_title.parent.remove_widget(self.lbl_title)
    wide = is_wide()
    top.add_widget(small_button("< Servers" if wide else "<", self.app.show_servers,
                                width=dp(100) if wide else dp(48)))
    top.add_widget(self.lbl_title)
    if wide:
      self.btn_connect = small_button(self.connect_text, self.toggle_connect)
      top.add_widget(self.btn_connect)
      top.add_widget(small_button("Refresh", self.refresh, width=dp(84)))
      top.add_widget(small_button("Menu", self.menu, width=dp(76)))
    else:
      self.btn_connect = None
      top.add_widget(small_button("Menu", self.menu, width=dp(76)))
    self.lbl_id.text = "Whisper ID:" if wide else "ID:"
    self.lbl_id.width = dp(100) if wide else dp(40)
    self.lbl_id_hint.opacity = 1 if wide else 0

  def set_connect_text(self, text):
    self.connect_text = text
    if self.btn_connect:
      self.btn_connect.text = text

  def menu(self):
    options = []
    if not is_wide():
      options += [(self.connect_text, self.toggle_connect), ("Refresh", self.refresh)]
    others = [c for c in self.app.connected_chats() if c is not self]
    if others:
      options.append(("Switch server", self.app.open_connected))
    options += [("Change name", self.ask_rename), ("Settings", self.app.show_settings)]
    choice_popup(self.title or "Chat", options)

  def ask_rename(self):
    current = self.app.settings.get("name") or "Padawan"
    text_popup("Your name", current, self.rename, "Name")

  def rename(self, name):
    self.app.set_setting("name", name)
    self.app.servers_screen.inp_name.text = name
    if self.client:
      self.client.rename(name)
      self.sys(f"Renaming to {name}...")

  # ----- tabs -----
  def _tab_button(self, text, key) -> ToggleButton:
    b = ToggleButton(text=text, group="tabs", size_hint_x=None, width=dp(110),
                     allow_no_selection=False, markup=True, shorten=True)
    b.bind(on_press=lambda *_: self.select_tab(key))
    self.tabs.add_widget(b)
    return b

  def select_tab(self, key):
    self.current = key
    self.content.clear_widgets()
    if key == "chat":
      self.content.add_widget(self.log_chat)
      selected = self.btn_tab_chat
    elif key == "players":
      self.content.add_widget(self.players_view)
      selected = self.btn_tab_players
    else:
      tab = self.whispers[key]
      tab.unread = 0
      tab.button.text = self._tab_text(tab)
      self.content.add_widget(tab.view)
      selected = tab.button
    for b in self.tabs.children:  # setting state in code doesn't release the group
      b.state = "down" if b is selected else "normal"
    self.update_target()
    view = self.content.children[0] if self.content.children else None
    log = view if isinstance(view, Log) else getattr(self.whispers.get(key), "log", None)
    if log is not None and log.stick_bottom:  # show the newest lines, not the top
      Clock.schedule_once(lambda _dt: setattr(log, "scroll_y", 0), 0.05)

  def update_target(self):
    tab = self.whispers.get(self.current)
    if tab:
      self.btn_team.disabled = True
      self.lbl_target.text = tinted(f"To: {plain(tab.name)} (whisper)", "#FF77BB")
    else:
      self.btn_team.disabled = False
      if self.btn_team.state == "down":
        self.lbl_target.text = tinted("To: your team", "#66AAFF")
      else:
        self.lbl_target.text = tinted("To: everyone", "#66DD66")

  @staticmethod
  def _tab_text(tab) -> str:
    name = plain(tab.name)[:12] or "?"
    return f"* {name} ({tab.unread})" if tab.unread else name

  # ----- connection (through the Hub: the service on the phone) -----

  def clear_logs(self):
    self.log_chat.clear()
    for key in list(self.whispers):
      self.close_whisper(key)

  def connect(self):
    server = self.server
    name = self.app.settings.get("name") or "Padawan"
    self.set_connect_text("Leave")
    self.set_status(f"Connecting to {key_of(server)}...")

    def go():
      self.check_name_free(server, name, lambda: self.app.with_link(
          lambda link: link.connect(server, name), f"Connected to {self.title}"))
    go()
    self.refresh_status()

  def check_name_free(self, server, name, then):
    """Warns when a player with our name is already on the server (you on
    another device?): joining would make the server rename one of you."""
    def work():
      try:
        players = query_status(server["host"], server["port"])["players"]
      except Exception:  # noqa: BLE001
        players = []
      taken = any(plain(n).lower() == plain(name).lower() for _s, _p, n in players)
      Clock.schedule_once(lambda _dt: ask() if taken else then())

    def ask():
      def cancel():
        self.set_connect_text("Connect")
        self.set_status(f"Not connected: {plain(name)} is already on this server")
      choice_popup(f"{plain(name)} is already on this server", [
          ("Connect anyway (you get a (2) name)", then),
          ("Change my name first", lambda: (cancel(), self.ask_rename())),
          ("Don't connect", cancel),
      ])
    threading.Thread(target=work, daemon=True).start()

  def disconnect(self, wait=0):
    if self.app.link:
      self.app.link.disconnect(self.key, wait)

  def toggle_connect(self):
    if self.client:
      self.disconnect()
    else:
      self.connect()

  def refresh(self):
    self.app.load_servers()
    if self.client:
      self.refresh_status()
      self.set_status("Refreshing...")
      Clock.schedule_once(lambda _dt: self.restore_status(), 1.5)

  def restore_status(self):
    if self.client and self.client.entered:
      self.set_status(f"Connected to {key_of(self.server)} (spectating)", GREEN)

  def set_status(self, text, color=GREY):
    self.lbl_status.text = tinted(text, color)

  def refresh_status(self):
    host, port = self.server["host"], self.server["port"]

    def work():
      try:
        res = query_status(host, port)
      except Exception:  # noqa: BLE001
        res = None
      self.events.put(("_status", res))
    threading.Thread(target=work, daemon=True).start()

  # ----- events from the Hub -----
  def pump(self, _dt):
    try:
      while True:
        kind, payload = self.events.get_nowait()
        self.handle(kind, payload)
    except queue.Empty:
      pass

  def handle(self, kind, payload, replay=False):
    if kind == "_status":
      if payload:
        self.status_info, self.status_players = payload["info"], payload["players"]
      self.render_players()
    elif kind == "state":
      self.on_state(payload)
    elif kind == "status":
      self.set_status(payload)
    elif kind == "sys":
      self.sys(payload)
    elif kind == "connected":
      if not replay:
        self.restore_status()
      self.sys("Connected. You are spectating; chat away.")
      self.render_players()
    elif kind == "players":
      self.render_players()
    elif kind == "chat":
      self.chat_line(self.log_chat, payload["name"], payload["text"])
    elif kind == "tchat":
      self.chat_line(self.log_chat, payload["name"], payload["text"], "(team) ")
    elif kind == "whisper":
      self.on_whisper(payload["name"], payload["text"], replay)
    elif kind == "sent":
      tab = self.whisper_tab(payload["name"])
      tab.log.add(stamp() + tinted("You: ", "#7CFC7C") + colored(payload["text"]))
    elif kind in ("print", "center"):
      if not self.app.settings.get("show_server_msgs", True):
        return
      text = strip_colors(payload).strip()
      if text and not set(text) <= set("-=_ ") and "plugin" not in text:
        self.log_chat.add(stamp() + colored(payload))
    elif kind == "error":
      self.sys(payload)
    elif kind == "disconnected":
      info = payload if isinstance(payload, dict) else {"reason": payload, "user": False}
      self.on_disconnected(info.get("reason"), info.get("user"), replay)

  def on_state(self, st):
    active = bool(st.get("active"))
    self.set_connect_text("Leave" if active else "Connect")
    if active and not self.status_ev:
      self.status_ev = Clock.schedule_interval(lambda _dt: self.refresh_status(),
                                               STATUS_REFRESH_S)
    elif not active and self.status_ev:
      self.status_ev.cancel()
      self.status_ev = None
    self.render_players()
    self.app.servers_screen.update_resume()

  def on_snapshot(self, snap):
    """The app (re)attached to a running Hub: rebuild the chat from its history."""
    st = snap.get("state") or {}
    self.clear_logs()
    for kind, payload in snap.get("history", []):
      self.handle(kind, payload, replay=True)
    self.on_state(st)
    if st.get("entered"):
      self.restore_status()
    if st.get("active"):
      self.refresh_status()

  def on_disconnected(self, reason, user, replay=False):
    if user:
      if not replay:
        self.set_status("Disconnected")
      self.sys("Disconnected.")
    else:
      if not replay:
        self.set_status(f"Disconnected: {reason or 'unknown reason'}", RED)
      self.sys(f"Disconnected: {reason or 'unknown reason'}")

  # ----- log lines -----
  def sys(self, text):
    self.log_chat.add(stamp() + f"[i]{tinted(text, '#9AA5B1')}[/i]")

  def ref_for(self, name: str) -> str:
    ref = f"n{len(self.refs)}"
    self.refs[ref] = name
    return ref

  def name_markup(self, name: str) -> str:
    return f"[ref={self.ref_for(name)}]{colored(name)}[/ref]"

  def chat_line(self, log, name, text, prefix=""):
    line = stamp() + (tinted(prefix, "#55CCFF") if prefix else "")
    if name:
      line += self.name_markup(name) + tinted(": ", "#FFFFFF")
    log.add(line + colored(text))

  # ----- players -----
  def players(self) -> dict:
    return self.client.players() if self.client else {}

  def find_id(self, name) -> int | None:
    players = self.players()
    for cid, p in players.items():
      if p["name"] == name:
        return cid
    key = plain(name).lower()
    for cid, p in players.items():
      if plain(p["name"]).lower() == key:
        return cid
    return None

  def stats_for(self, name):
    for score, ping, n in self.status_players:
      if n == name or plain(n).lower() == plain(name).lower():
        return score, ping
    for score, ping, n in self.status_players:
      if len(n) >= 10 and name.startswith(n):
        return score, ping
    return "", ""

  def render_players(self):
    self.log_players.clear()
    players = self.players()
    maxc = self.status_info.get("sv_maxclients", "?")
    me = self.client.client_num if self.client else None
    if not players:
      self.lbl_players.text = "Players"
      self.log_players.add(tinted("Connect to see the players", GREY))
      return
    self.lbl_players.text = f"Players {len(players)}/{maxc}"
    for cid in sorted(players):
      name = players[cid]["name"]
      score, ping = self.stats_for(name)
      extra = " (you)" if cid == me else (" (spec)" if players[cid]["team"] == "3" else "")
      ping_txt = "BOT" if ping == 0 else (f"{ping}ms" if ping != "" else "")
      self.log_players.add(
          tinted(f"{cid:>2} ", GREY) + self.name_markup(name) + tinted(extra, GREY)
          + tinted(f"   {score}  {ping_txt}", GREY))

  # ----- names: whisper / mention -----
  def on_ref(self, ref):
    name = self.refs.get(ref)
    if not name:
      return
    cid = self.find_id(name)
    title = plain(name) + (f"  (ID {cid})" if cid is not None else "")
    choice_popup(title, [("Whisper", lambda: self.open_whisper(name)),
                         ("Mention", lambda: self.mention(name))])

  def mention(self, name):
    self.select_tab("chat")
    prefix = f"@{plain(name)} "
    if not self.inp_msg.text.startswith(prefix):
      self.inp_msg.text = prefix + self.inp_msg.text
    self.focus_input()

  def focus_input(self):
    Clock.schedule_once(lambda _dt: setattr(self.inp_msg, "focus", True), 0.1)

  def whisper_by_id(self):
    raw = self.inp_id.text.strip()
    players = self.players()
    if not raw.isdigit() or int(raw) not in players:
      self.set_status(f"No player with ID {raw or '?'}", RED)
      return
    self.inp_id.text = ""
    cid = int(raw)
    self.open_whisper(players[cid]["name"], cid)

  def whisper_tab(self, name, cid=None) -> WhisperTab:
    key = "w:" + plain(name).lower()
    if cid is None:
      cid = self.find_id(name)
    tab = self.whispers.get(key)
    if tab:
      if cid is not None:
        tab.client_id = cid
      if "^" in name:
        tab.name = name
      self.update_whisper_header(tab)
      return tab
    log = Log(on_ref=self.on_ref)
    button = self._tab_button(plain(name)[:12], key)
    tab = WhisperTab(key, name, cid, log, button)
    tab.view = BoxLayout(orientation="vertical")
    head = bar(height=dp(44))
    tab.header = Label(text="", markup=True, halign="left", valign="middle")
    tab.header.bind(size=lambda l, s: setattr(l, "text_size", s))
    head.add_widget(tab.header)
    head.add_widget(small_button("Close", lambda: self.close_whisper(key), width=dp(80)))
    tab.view.add_widget(head)
    tab.view.add_widget(log)
    self.whispers[key] = tab
    self.update_whisper_header(tab)
    return tab

  def update_whisper_header(self, tab):
    where = f"ID {tab.client_id}" if tab.client_id is not None else "not on server"
    tab.header.text = tinted(f"Whisper with {plain(tab.name)}  ·  {where}", GREY)

  def open_whisper(self, name, cid=None):
    tab = self.whisper_tab(name, cid)
    self.select_tab(tab.key)
    self.focus_input()

  def close_whisper(self, key):
    tab = self.whispers.pop(key, None)
    if tab:
      self.tabs.remove_widget(tab.button)
      if self.current == key:
        self.select_tab("chat")

  def resolve_id(self, tab) -> int | None:
    players = self.players()
    if tab.client_id in players and plain(players[tab.client_id]["name"]).lower() \
        == plain(tab.name).lower():
      return tab.client_id
    tab.client_id = self.find_id(tab.name)
    self.update_whisper_header(tab)
    return tab.client_id

  def is_me(self, name) -> bool:
    players = self.players()
    me = self.client.client_num if self.client else None
    if me is not None and me in players:
      return players[me]["name"] == name
    return plain(name).lower() == plain(self.app.settings.get("name", "")).lower()

  def on_whisper(self, name, text, replay=False):
    if self.is_me(name):
      return  # the server's copy of our own whisper
    tab = self.whisper_tab(name)
    self.chat_line(tab.log, name, text)
    if self.current != tab.key:
      tab.unread += 1
      tab.button.text = self._tab_text(tab)
      self.sys(f"Whisper from {plain(name)} (see its tab)")
      if not replay:
        self.app.vibrate()

  # ----- sending -----
  def styled(self, text: str, whisper: bool) -> str:
    """Your message with your prefix/suffix (Settings), within the game's limit."""
    if whisper and not self.app.setting("affix_whispers"):
      return text
    pre = self.app.setting("msg_prefix") or ""
    suf = self.app.setting("msg_suffix") or ""
    room = max(1, MAX_SAY - len(pre) - len(suf))
    return f"{pre}{text[:room]}{suf}"

  def send(self):
    text = self.inp_msg.text.strip()
    if not text or not self.client:
      return
    tab = self.whispers.get(self.current)
    if tab:
      cid = self.resolve_id(tab)
      if cid is None:
        tab.log.add(tinted(f"{plain(tab.name)} is not on the server right now.", RED))
        return
      self.client.tell(cid, self.styled(text, True))  # the Hub echoes it as "sent"
    else:
      self.client.say(self.styled(text, False), team=(self.btn_team.state == "down"))
    self.inp_msg.text = ""
    self.focus_input()


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
class SettingsScreen(Screen):
  """Server messages, notifications and their sounds (also per server)."""

  def __init__(self, app: "JKAApp", **kw):
    super().__init__(name="settings", **kw)
    self.app = app
    root = BoxLayout(orientation="vertical")
    top = bar()
    top.add_widget(small_button("<", self.app.go_back, width=dp(48)))
    title = Label(text="[b]Settings[/b]", markup=True, font_size=sp(19),
                  halign="left", valign="middle")
    title.bind(size=lambda l, s: setattr(l, "text_size", s))
    top.add_widget(title)
    root.add_widget(top)
    self.box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4),
                         padding=(dp(10), dp(6)))
    self.box.bind(minimum_height=self.box.setter("height"))
    scroll = ScrollView(do_scroll_x=False)
    scroll.add_widget(self.box)
    root.add_widget(scroll)
    self.add_widget(root)

  def on_pre_enter(self, *_):
    self.build()

  # ----- rows -----
  def section(self, text, note=""):
    self.box.add_widget(WrapLabel(
        text=f"[b]{text}[/b]" + (f"\n{tinted(note, GREY)}" if note else ""),
        markup=True, padding=(dp(2), dp(10))))

  def switch_row(self, label, key):
    row = BoxLayout(size_hint_y=None, height=dp(52), spacing=dp(6))
    lbl = Label(text=label, halign="left", valign="middle", font_size=sp(16))
    lbl.bind(size=lambda l, s: setattr(l, "text_size", s))
    sw = Switch(active=bool(self.app.setting(key)), size_hint_x=None, width=dp(90))
    sw.bind(active=lambda _w, v: self.app.change_setting(key, bool(v)))
    row.add_widget(lbl)
    row.add_widget(sw)
    self.box.add_widget(row)

  def sound_row(self, label, value, on_change, inherited=False, resettable=False):
    row = BoxLayout(size_hint_y=None, height=dp(56), spacing=dp(6),
                    padding=(dp(14) if resettable else 0, 0, 0, 0))
    shown = "Same as above" if inherited else sound_title(value)
    lbl = Label(text=f"{label}\n{tinted(escape_markup(shown), GREY)}", markup=True,
                halign="left", valign="middle", font_size=sp(15))
    lbl.bind(size=lambda l, s: setattr(l, "text_size", s))
    row.add_widget(lbl)
    row.add_widget(small_button("Change", lambda: self.pick(value, on_change),
                                width=dp(84)))
    if resettable and not inherited:
      row.add_widget(small_button("Reset", lambda: on_change(None), width=dp(70)))
    self.box.add_widget(row)

  def pick(self, current, on_change):
    if not pick_sound(current, on_change):
      info_popup("Sounds", "Choosing a sound works on the phone: it opens the "
                 "phone's own list of notification sounds.")

  # ----- content -----
  def build(self):
    box, app = self.box, self.app
    box.clear_widgets()
    self.section("Chat")
    self.switch_row("Show server messages", "show_server_msgs")

    self.section("Your messages", "Added before / after every message you send, "
                 "e.g. a color code like ^5. Leave empty for none.")
    preview = WrapLabel(text="", markup=True, padding=(dp(2), dp(4)))

    def show_preview(*_):
      sample = (app.setting("msg_prefix") or "") + "hello there" + \
          (app.setting("msg_suffix") or "")
      preview.text = tinted("Preview: ", GREY) + colored(sample)
    for key, label in (("msg_prefix", "Prefix"), ("msg_suffix", "Suffix")):
      row = BoxLayout(size_hint_y=None, height=dp(50), spacing=dp(6))
      row.add_widget(Label(text=label, size_hint_x=None, width=dp(70),
                           halign="left", valign="middle", font_size=sp(16)))
      inp = TextInput(text=app.setting(key) or "", multiline=False, font_size=sp(16),
                      write_tab=False)
      inp.bind(text=lambda _i, v, key=key: (app.set_setting(key, v[:40]), show_preview()))
      row.add_widget(inp)
      self.box.add_widget(row)
    self.switch_row("Also in whispers", "affix_whispers")
    show_preview()
    self.box.add_widget(preview)

    self.section("Notifications", "While the app is minimized or the screen is off.")
    self.switch_row("Whispers", "notify_whispers")
    self.switch_row("Public & team chat", "notify_chat")
    for kind, label in (("whisper", "Whisper sound"), ("chat", "Chat sound")):
      key = f"sound_{kind}"
      self.sound_row(label, app.setting(key),
                     lambda v, key=key: (app.change_setting(key, v or "default"),
                                         self.build()))

    self.section("Sounds per server", "Leave on \"Same as above\" to use the sounds above.")
    own = app.setting("server_sounds") or {}
    for server in app.servers:
      skey = key_of(server)
      self.box.add_widget(WrapLabel(text=colored(server.get("name") or skey),
                                    markup=True, padding=(dp(2), dp(4))))
      for kind, label in (("whisper", "Whisper"), ("chat", "Chat")):
        value = own.get(skey, {}).get(kind)
        self.sound_row(label, value or sound_for(app.hub_settings(), server, kind),
                       lambda v, skey=skey, kind=kind: self.set_server_sound(skey, kind, v),
                       inherited=not value, resettable=True)

    if platform == "android":
      self.section("More", "Android's own notification settings for this app.")
      b = Button(text="Phone notification settings", size_hint_y=None, height=dp(50))
      b.bind(on_press=lambda *_: open_notification_settings())
      self.box.add_widget(b)

  def set_server_sound(self, skey, kind, value):
    own = dict(self.app.setting("server_sounds") or {})
    entry = dict(own.get(skey, {}))
    if value:
      entry[kind] = value
    else:
      entry.pop(kind, None)
    if entry:
      own[skey] = entry
    else:
      own.pop(skey, None)
    self.app.change_setting("server_sounds", own)
    self.build()


class JKAApp(App):
  title = "JKA Chat"

  def build(self):
    Window.clearcolor = BG
    # Kivy's own keyboard modes don't work on Android (it can't see the keyboard
    # height); Android shrinks the window above the keyboard instead.
    Window.softinput_mode = ""
    use_adjust_resize()
    Window.bind(on_keyboard=self.on_key)
    self.link = None
    self.link_waiters: list = []
    self.chats: dict[str, ChatScreen] = {}
    self.events: queue.Queue = queue.Queue()
    data = self.user_data_dir
    self.servers_file = os.path.join(data, "servers.json")
    self.settings_file = os.path.join(data, "chat.json")
    self.settings = load_json(self.settings_file, {})
    self.load_servers()
    self.sm = ScreenManager(transition=NoTransition())
    self.servers_screen = ServersScreen(self)
    self.settings_screen = SettingsScreen(self)
    self.sm.add_widget(self.servers_screen)
    self.sm.add_widget(self.settings_screen)
    self.sm.current = "servers"
    self.back_to = "servers"
    # the screens sit above a spacer as tall as the on-screen keyboard
    root = BoxLayout(orientation="vertical")
    root.add_widget(self.sm)
    self.kb_spacer = Widget(size_hint_y=None, height=0)
    root.add_widget(self.kb_spacer)
    if platform == "android":
      Clock.schedule_interval(self.watch_keyboard, 0.25)
    Clock.schedule_interval(self.pump, 0.1)
    if platform == "android":
      self.attach_service()  # the service may still be running (app was closed)
    else:
      self.use_local_link()
    self.update = None
    Clock.schedule_once(lambda *_: self.check_update(), UPDATE_CHECK_DELAY_S)
    return root

  def watch_keyboard(self, _dt):
    h = keyboard_overlap()
    if abs(self.kb_spacer.height - h) > 1:
      self.kb_spacer.height = h

  # ----- update notice -----
  def check_update(self):
    def work():
      latest = fetch_latest_release()
      Clock.schedule_once(lambda *_: self._got_update(latest))
    threading.Thread(target=work, daemon=True).start()

  def _got_update(self, latest):
    if not latest or version_tuple(latest["version"]) <= version_tuple(__version__):
      return
    self.update = latest
    if self.settings.get("skip_update") != latest["version"]:
      self.servers_screen.show_update(latest["version"])

  def update_menu(self):
    up = self.update
    if not up:
      return

    def download():
      open_url(up["url"])

    def skip():
      self.set_setting("skip_update", up["version"])
      self.servers_screen.show_update(None)

    choice_popup(f"JKA Chat v{up['version']} is out", [
        ("Download update", download),
        ("Skip this version", skip),
    ])

  # ----- data -----
  def load_servers(self):
    saved = load_json(getattr(self, "servers_file", ""), None)
    self.servers = saved if isinstance(saved, list) else [
        dict(s) for s in DEFAULT_SERVERS]
    if hasattr(self, "servers_screen"):
      self.servers_screen.render()

  def save_servers(self):
    save_json(self.servers_file, self.servers)

  def set_setting(self, key, value):
    self.settings[key] = value
    save_json(self.settings_file, self.settings)

  def setting(self, key):
    return self.settings.get(key, APP_DEFAULTS.get(key, DEFAULT_SETTINGS.get(key)))

  def hub_settings(self) -> dict:
    return {k: self.setting(k) for k in DEFAULT_SETTINGS}

  def change_setting(self, key, value):
    self.set_setting(key, value)
    if self.link:
      self.link.set_settings(self.hub_settings())

  # ----- the Hub: background service on the phone, in-app on a PC -----
  def on_link_event(self, kind, payload, key=None):  # any thread
    self.events.put((kind, payload, key))

  def pump(self, _dt):
    try:
      while True:
        kind, payload, key = self.events.get_nowait()
        self.route(kind, payload, key)
    except queue.Empty:
      pass

  def route(self, kind, payload, key):
    if kind == "link_lost":
      self.on_link_lost()
    elif kind == "snapshot":
      for skey, snap in (payload.get("sessions") or {}).items():
        server = (snap.get("state") or {}).get("server")
        chat = self.chats.get(skey) or (self.chat_for(server) if server else None)
        if chat:
          chat.on_snapshot(snap)
      self.servers_screen.update_resume()
    elif key:
      chat = self.chats.get(key)
      if chat is None and kind == "state" and (payload or {}).get("server"):
        chat = self.chat_for(payload["server"])
      if chat:
        chat.handle(kind, payload)

  # ----- chat screens: one per server -----
  def chat_for(self, server) -> "ChatScreen":
    key = key_of(server)
    chat = self.chats.get(key)
    if chat is None:
      chat = self.chats[key] = ChatScreen(self, server)
      self.sm.add_widget(chat)
    return chat

  def is_connected(self, key) -> bool:
    return bool(self.link is not None and self.link.active(key))

  def connected_chats(self) -> list:
    return [c for k, c in self.chats.items() if self.is_connected(k)]

  def open_connected(self):
    """Opens the chat you're on, or lets you pick when you're on several."""
    live = self.connected_chats()
    if len(live) == 1:
      self.show_chat(live[0])
    elif live:
      choice_popup("Open chat", [(c.title, lambda c=c: self.show_chat(c)) for c in live])

  def use_local_link(self, notifier=None):
    self.link = LocalLink(self.on_link_event, notifier)
    self.link.set_settings(self.hub_settings())
    self.link.sync()

  def attach_service(self) -> bool:
    try:
      link = RemoteLink(service_folder(), self.on_link_event)
    except (OSError, ValueError, KeyError):
      return False
    self.link = link
    link.set_settings(self.hub_settings())
    link.set_visible(True)
    link.sync()
    waiters, self.link_waiters = self.link_waiters, []
    for fn in waiters:
      fn(link)
    return True

  def with_link(self, fn, service_text="Connected"):
    """Runs fn(link) once a link is ready, starting the service if needed."""
    if self.link is not None:
      fn(self.link)
      return
    self.link_waiters.append(fn)
    if len(self.link_waiters) > 1:
      return  # already starting
    request_notification_permission()
    if not start_service(service_text):
      self._fallback_local()
      return
    deadline = Clock.get_time() + SERVICE_WAIT_S

    def poll(_dt):
      if self.link is not None:
        return False
      if self.attach_service():
        return False
      if Clock.get_time() > deadline:
        self._fallback_local()
        return False
      return True
    Clock.schedule_interval(poll, 0.3)

  def _fallback_local(self):
    for chat in self.chats.values():
      chat.sys("Background service unavailable: the chat stays connected only "
               "while the app is open.")
    waiters, self.link_waiters = self.link_waiters, []
    self.use_local_link()
    for fn in waiters:
      fn(self.link)

  def on_link_lost(self):
    """The service ended (you left the server) or died."""
    self.link = None
    for chat in self.chats.values():
      chat.set_connect_text("Connect")
      if chat.status_ev:
        chat.status_ev.cancel()
        chat.status_ev = None
    self.servers_screen.update_resume()

  # ----- navigation -----
  def open_chat(self, server):
    """Opens this server's chat and joins it (other servers stay connected)."""
    chat = self.chat_for(server)
    if not chat.client:
      chat.connect()
    self.show_chat(chat)

  def show_chat(self, chat):
    self.sm.current = chat.name

  def show_servers(self):
    self.sm.current = "servers"

  def show_settings(self):
    self.back_to = self.sm.current
    self.sm.current = "settings"

  def go_back(self):
    self.sm.current = self.back_to if self.back_to != "settings" else "servers"

  def on_key(self, _window, key, *_args):
    if key == 27:  # Android back button
      if self.sm.current == "settings":
        self.go_back()
        return True
      if self.sm.current.startswith("chat:"):
        self.show_servers()
        return True
    return False

  def vibrate(self):
    if platform == "android":
      try:
        from plyer import vibrator
        vibrator.vibrate(0.15)
      except Exception:  # noqa: BLE001
        pass

  # ----- lifecycle: the service keeps the connection while minimized -----
  def on_pause(self):
    if self.link:
      self.link.set_visible(False)
    return True

  def on_resume(self):
    if self.link:
      self.link.set_visible(True)
    elif platform == "android":
      self.attach_service()

  def on_stop(self):
    # On the phone the service stays connected (tap its notification to come
    # back, Leave to end it). In-app (PC) the connection ends with the app.
    if isinstance(self.link, LocalLink):
      self.link.disconnect_all(wait=STOP_GRACE + 0.5)
    elif self.link:
      self.link.set_visible(False)
      self.link.close()


if __name__ == "__main__":
  JKAApp().run()
