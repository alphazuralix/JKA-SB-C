# Android build settings for buildozer (https://github.com/kivy/buildozer).
# GitHub Actions copies ../jka_chat.py next to main.py, then runs
# "buildozer android debug" in Kivy's official buildozer Docker image.

[app]
title = JKA Chat
package.name = jkachat
package.domain = io.github.alphazuralix

source.dir = .
source.include_exts = py
source.exclude_dirs = bin, .buildozer

version.regex = __version__ = ['"](.*)['"]
version.filename = %(source.dir)s/main.py

requirements = python3,kivy,plyer

orientation = portrait

# python-for-android release v2026.05.09 (= master) installs pure-Python packages
# without the Android platform tags it resolved them with, so pip rejects Android
# wheels such as charset_normalizer's. The develop branch passes the tags.
p4a.branch = develop
fullscreen = 0

android.permissions = INTERNET, ACCESS_NETWORK_STATE, VIBRATE, WAKE_LOCK, POST_NOTIFICATIONS, FOREGROUND_SERVICE, FOREGROUND_SERVICE_REMOTE_MESSAGING

# The chat connection runs in this background service (its own process) so it
# survives while the app is minimized; Android 14 needs the service type.
services = Chat:chat_service.py:foreground:foregroundServiceType=remoteMessaging
android.api = 34
# buildozer always installs the newest build-tools it sees, even a release
# candidate its old sdkmanager cannot fetch ("Aidl not found"), and has no option
# to pin one. So the workflow prepares the SDK (build-tools 34.0.0, android-34,
# platform-tools) and buildozer is told not to update it.
android.skip_update = True
android.minapi = 24
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
android.allow_backup = False

[buildozer]
log_level = 2
warn_on_root = 0
