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
fullscreen = 0

android.permissions = INTERNET, ACCESS_NETWORK_STATE, VIBRATE
android.api = 34
android.minapi = 24
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
android.allow_backup = False

[buildozer]
log_level = 2
warn_on_root = 0
