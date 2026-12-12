# SPDX-License-Identifier: GPL-2.0-only
"""Background service (Android): keeps the chat connection while the app is
minimized and posts whisper/chat notifications.

python-for-android starts this file in its own process, as a foreground
service: Android shows a small permanent "JKA Chat" notification while it
runs. The app talks to it through link.LinkServer. The service ends by itself
a few seconds after you leave the server; the app starts it again on Connect.
"""
from __future__ import annotations

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from hub import Hub  # noqa: E402
from jka_chat import STOP_GRACE  # noqa: E402
from link import LinkServer  # noqa: E402

IDLE_EXIT_S = 5      # leave this long after the last disconnect
START_GRACE_S = 20   # wait at least this long for the app's first command


def main():
  from jnius import autoclass
  service = autoclass("org.kivy.android.PythonService").mService
  folder = os.environ.get("ANDROID_PRIVATE") or service.getFilesDir().getAbsolutePath()

  from notify import AndroidNotifier
  try:
    notifier = AndroidNotifier(service)
  except Exception:  # noqa: BLE001  (no notifications rather than no chat)
    notifier = None

  # keep the CPU awake while connected (screen off), else the connection stalls
  Context = autoclass("android.content.Context")
  power = service.getSystemService(Context.POWER_SERVICE)
  wakelock = power.newWakeLock(1, "jkachat:connection")  # PARTIAL_WAKE_LOCK
  wakelock.setReferenceCounted(False)

  server = LinkServer(lambda emit: Hub(emit, notifier), folder)
  hub = server.hub
  started = time.monotonic()
  idle_since = None
  try:
    while True:
      time.sleep(1)
      if hub.active:
        idle_since = None
        if not wakelock.isHeld():
          wakelock.acquire()
        continue
      if wakelock.isHeld():
        wakelock.release()
      if time.monotonic() - started < START_GRACE_S:
        continue
      idle_since = idle_since or time.monotonic()
      if time.monotonic() - idle_since > IDLE_EXIT_S:
        break
  finally:
    hub.disconnect_all(wait=STOP_GRACE + 1)
    if wakelock.isHeld():
      wakelock.release()
    server.close()


if __name__ == "__main__":
  main()
