# SPDX-License-Identifier: GPL-2.0-only
"""Android notifications for whispers and chat (used by the background service).

Expanded (the arrow), a notification shows the last few lines: the whisper
conversation, the unread chat, or for the permanent "Connected" one, the latest
public chat of the servers you're on.

Android 8+ fixes a notification's sound on its *channel*, so there is one
channel per kind and sound: "whisper-<hash>" / "chat-<hash>". The phone's own
notification settings list them ("Whispers", "Chat", plus "(custom sound)"
ones), so people can fine-tune them there too.
"""
from __future__ import annotations

import hashlib
import zlib

DEFAULT, SILENT = "default", "silent"
SERVICE_NOTIFICATION_ID = 1  # python-for-android's id for the first service


class AndroidNotifier:

  def __init__(self, context):
    from jnius import autoclass
    self.ctx = context
    self.Build = autoclass("android.os.Build$VERSION")
    self.Builder = autoclass("android.app.Notification$Builder")
    self.Inbox = autoclass("android.app.Notification$InboxStyle")
    self.Channel = autoclass("android.app.NotificationChannel") if self.sdk >= 26 else None
    self.AudioAttrs = autoclass("android.media.AudioAttributes")
    self.AudioAttrsBuilder = autoclass("android.media.AudioAttributes$Builder")
    self.Uri = autoclass("android.net.Uri")
    self.SettingsSystem = autoclass("android.provider.Settings$System")
    self.Intent = autoclass("android.content.Intent")
    self.PendingIntent = autoclass("android.app.PendingIntent")
    self.Activity = autoclass("org.kivy.android.PythonActivity")
    Context = autoclass("android.content.Context")
    self.manager = context.getSystemService(Context.NOTIFICATION_SERVICE)
    self.icon = context.getApplicationInfo().icon
    self.channels: set[str] = set()

  @property
  def sdk(self) -> int:
    return self.Build.SDK_INT

  # ----- channels / sounds -----
  def _sound_uri(self, sound: str):
    if sound == SILENT:
      return None
    if not sound or sound == DEFAULT:
      return self.SettingsSystem.DEFAULT_NOTIFICATION_URI
    return self.Uri.parse(sound)

  def _channel(self, kind: str, sound: str) -> str:
    sound = sound or DEFAULT
    cid = f"{kind}-{hashlib.sha1(sound.encode()).hexdigest()[:10]}"
    if self.sdk < 26 or cid in self.channels:
      return cid
    base = "Whispers" if kind == "whisper" else "Chat"
    name = base if sound == DEFAULT else f"{base} ({'silent' if sound == SILENT else 'custom sound'})"
    importance = 4 if kind == "whisper" else 3  # HIGH (heads-up) / DEFAULT
    ch = self.Channel(cid, name, importance)
    uri = self._sound_uri(sound)
    if uri is None:
      ch.setSound(None, None)
    else:
      attrs = (self.AudioAttrsBuilder()
               .setUsage(self.AudioAttrs.USAGE_NOTIFICATION)
               .setContentType(self.AudioAttrs.CONTENT_TYPE_SONIFICATION).build())
      ch.setSound(uri, attrs)
    ch.enableVibration(sound != SILENT)
    self.manager.createNotificationChannel(ch)
    self.channels.add(cid)
    return cid

  # ----- posting -----
  def _open_app_intent(self):
    intent = self.Intent(self.ctx, self.Activity)
    intent.setFlags(0x10000000 | 0x20000000)  # NEW_TASK | SINGLE_TOP
    flags = 0x04000000 | 0x08000000  # IMMUTABLE | UPDATE_CURRENT
    return self.PendingIntent.getActivity(self.ctx, 0, intent, flags)

  def _builder(self, channel: str, kind: str, sound: str):
    if self.sdk >= 26:
      return self.Builder(self.ctx, channel)
    b = self.Builder(self.ctx)
    uri = self._sound_uri(sound)
    if uri is not None:
      b.setSound(uri)
    b.setPriority({"whisper": 1, "chat": 0}.get(kind, -1))
    return b

  def _fill(self, b, title: str, text: str, lines: list[str], big_title: str, sub: str):
    b.setSmallIcon(self.icon)
    b.setContentTitle(self._cs(title))
    b.setContentText(self._cs(text))
    if sub:
      b.setSubText(self._cs(sub))
    style = self.Inbox()
    style.setBigContentTitle(self._cs(big_title))
    for line in lines[-7:]:
      style.addLine(self._cs(line))
    b.setStyle(style)
    b.setContentIntent(self._open_app_intent())

  def _post(self, nid: int, kind: str, sound: str, title: str, text: str,
            lines: list[str], big_title: str, sub: str):
    b = self._builder(self._channel(kind, sound) if self.sdk >= 26 else "", kind, sound)
    self._fill(b, title, text, lines or [text], big_title, sub)
    b.setAutoCancel(True)
    self.manager.notify(nid, b.build())

  def _cs(self, text: str):
    from jnius import autoclass, cast
    return cast("java.lang.CharSequence", autoclass("java.lang.String")(text or ""))

  @staticmethod
  def _id(*parts) -> int:
    return 1000 + zlib.crc32("|".join(parts).encode()) % 1_000_000

  def whisper(self, server, server_title, sender, text, lines, sound):
    key = f"{server['host']}:{server['port']}" if server else ""
    self._post(self._id("w", key, sender), "whisper", sound,
               f"Whisper from {sender}", text, lines,
               f"Whispers with {sender}", server_title)

  def chat(self, server, server_title, lines, sound):
    key = f"{server['host']}:{server['port']}" if server else ""
    more = f"  (+{len(lines) - 1} more)" if len(lines) > 1 else ""
    self._post(self._id("c", key), "chat", sound, server_title,
               (lines[-1] if lines else "") + more, lines, server_title, "Chat")

  # ----- the permanent "Connected" notification of the background service -----
  def _status_channel(self) -> str:
    cid = "status"
    if self.sdk >= 26 and cid not in self.channels:
      ch = self.Channel(cid, "Connected (latest chat)", 2)  # LOW: silent, no popup
      ch.setSound(None, None)
      ch.enableVibration(False)
      ch.setShowBadge(False)
      self.manager.createNotificationChannel(ch)
      self.channels.add(cid)
    return cid

  def status(self, title, lines, summary):
    """Replaces the service's notification (same id) with the latest chat."""
    b = self._builder(self._status_channel(), "status", SILENT)
    self._fill(b, title, lines[-1] if lines else "", lines, title, "")
    if summary:
      b.setSubText(self._cs(summary[:60]))
    b.setOngoing(True)
    b.setOnlyAlertOnce(True)
    b.setShowWhen(False)
    self.manager.notify(SERVICE_NOTIFICATION_ID, b.build())

  def clear(self):
    """Removes whisper/chat notifications (the service's own one stays)."""
    self.manager.cancelAll()


class PrintNotifier:
  """PC stand-in: shows what would be notified (for testing)."""

  def __init__(self, sink=print):
    self.sink = sink

  def whisper(self, server, server_title, sender, text, lines, sound):
    self.sink(f"[notify whisper/{sound}] {server_title}: {sender}: {text} | {lines}")

  def chat(self, server, server_title, lines, sound):
    self.sink(f"[notify chat/{sound}] {server_title}: {lines}")

  def status(self, title, lines, summary):
    self.sink(f"[notify status] {title} ({summary}): {lines}")

  def clear(self):
    self.sink("[notify clear]")
