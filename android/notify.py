# SPDX-License-Identifier: GPL-2.0-only
"""Android notifications for whispers and chat (used by the background service).

Android 8+ fixes a notification's sound on its *channel*, so there is one
channel per kind and sound: "whisper-<hash>" / "chat-<hash>". The phone's own
notification settings list them ("Whispers", "Chat", plus "(custom sound)"
ones), so people can fine-tune them there too.
"""
from __future__ import annotations

import hashlib
import zlib

DEFAULT, SILENT = "default", "silent"


class AndroidNotifier:

  def __init__(self, context):
    from jnius import autoclass
    self.ctx = context
    self.Build = autoclass("android.os.Build$VERSION")
    self.Builder = autoclass("android.app.Notification$Builder")
    self.BigText = autoclass("android.app.Notification$BigTextStyle")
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

  def _post(self, nid: int, kind: str, sound: str, title: str, text: str, sub: str):
    from jnius import cast
    if self.sdk >= 26:
      b = self.Builder(self.ctx, self._channel(kind, sound))
    else:
      b = self.Builder(self.ctx)
      uri = self._sound_uri(sound)
      if uri is not None:
        b.setSound(uri)
      b.setPriority(1 if kind == "whisper" else 0)
    b.setSmallIcon(self.icon)
    b.setContentTitle(cast("java.lang.CharSequence", self._s(title)))
    b.setContentText(cast("java.lang.CharSequence", self._s(text)))
    if sub:
      b.setSubText(cast("java.lang.CharSequence", self._s(sub)))
    b.setStyle(self.BigText().bigText(cast("java.lang.CharSequence", self._s(text))))
    b.setAutoCancel(True)
    b.setContentIntent(self._open_app_intent())
    self.manager.notify(nid, b.build())

  @staticmethod
  def _s(text: str):
    from jnius import autoclass
    return autoclass("java.lang.String")(text or "")

  @staticmethod
  def _id(*parts) -> int:
    return 1000 + zlib.crc32("|".join(parts).encode()) % 1_000_000

  def whisper(self, server, server_title, sender, text, sound):
    key = f"{server['host']}:{server['port']}" if server else ""
    self._post(self._id("w", key, sender), "whisper", sound,
               f"Whisper from {sender}", text, server_title)

  def chat(self, server, server_title, line, unseen, sound):
    key = f"{server['host']}:{server['port']}" if server else ""
    more = f"  (+{unseen - 1} more)" if unseen > 1 else ""
    self._post(self._id("c", key), "chat", sound, server_title, line + more, "Chat")

  def clear(self):
    self.manager.cancelAll()


class PrintNotifier:
  """PC stand-in: shows what would be notified (for testing)."""

  def __init__(self, sink=print):
    self.sink = sink

  def whisper(self, server, server_title, sender, text, sound):
    self.sink(f"[notify whisper/{sound}] {server_title}: {sender}: {text}")

  def chat(self, server, server_title, line, unseen, sound):
    self.sink(f"[notify chat/{sound}] {server_title}: {line} (unseen {unseen})")

  def clear(self):
    self.sink("[notify clear]")
