# JKA Server Browser & Chat

A small server browser for **Star Wars Jedi Knight: Jedi Academy** (multiplayer,
protocol 26), with a built-in chat client so you can talk on a server **without
starting the game**.

Everything is plain Python in two readable files, so you can check exactly what it does
before running it:

| File | What it is |
|---|---|
| [`jka_server_browser.py`](jka_server_browser.py) | The server browser (map, players, ping, server variables) |
| [`jka_chat.py`](jka_chat.py) | The chat client: a minimal JKA network client plus the chat window |

## Run it

### Linux (one command)

```sh
git clone https://github.com/alphazuralix/JKA-SB-C.git && cd JKA-SB-C && ./run_browser.sh
```

Needs Python 3.8+ with Tk. If it is missing, the script tells you what to install:

| Distro | Command |
|---|---|
| Debian / Ubuntu / Mint | `sudo apt install python3 python3-tk` |
| Fedora | `sudo dnf install python3 python3-tkinter` |
| Arch / Manjaro | `sudo pacman -S python tk` |

`./run_chat.sh` starts the chat on its own, and `./install_menu.sh` adds both apps to
your application menu.

### Windows

**From source** (needs [Python 3.8+](https://www.python.org/downloads/)):

```powershell
git clone https://github.com/alphazuralix/JKA-SB-C.git; cd JKA-SB-C; .\run_browser.bat
```

**Ready-made .exe:** download `JKA-Server-Browser.exe` from the
[Releases](https://github.com/alphazuralix/JKA-SB-C/releases) page. Release files are
built by GitHub Actions from this exact source (see
[`.github/workflows/release.yml`](.github/workflows/release.yml)), and `SHA256SUMS.txt`
lists their checksums. Windows SmartScreen may warn the first time because the .exe is
not code-signed.

Linux binaries that need no Python are on the Releases page too
(`jka-tools-linux-x86_64.tar.gz`).

### Android

Download `JKA-Chat-Android.apk` from the
[Releases](https://github.com/alphazuralix/JKA-SB-C/releases) page on your phone and
open it. Android asks once to allow installing apps from your browser or file manager.

The phone app has the same server list, chat, whisper tabs, client IDs and clickable
names as the PC version, and connects to the game server directly (no PC needed). Its
code is in [`android/`](android/) and it uses the same network code (`jka_chat.py`).

- **Several servers at once:** each server has its own chat screen. Connected servers
  show green in the list; the green bar (or **Switch server** in a chat's Menu) jumps
  between them. **Leave** leaves only that server.
- **Stays connected when minimized:** the connections run in a background service.
  Android shows a "Connected" notification while it runs: expand it to read the latest
  chat. It goes away when you leave the last server. While minimized the app sends one
  packet a second instead of twenty, so other players see a high ping.
- **Notifications** for whispers (on by default) and for public/team chat (off by
  default); expand one to see the conversation or the recent lines. They use the
  phone's default sound or any of the phone's own sounds, also per server. **Settings**
  has the switches, the sounds and a link to Android's own notification settings for
  the app. Android 13+ asks once to allow notifications.
- **Your messages:** an optional prefix and suffix (Settings) added to everything you
  send, for example a color code such as `^5`; on or off for whispers.
- **Change name** (in the chat's Menu) renames you on the server without reconnecting.
- The message box stays above the on-screen keyboard.
- Fits narrow screens such as the Galaxy Z Fold cover screen: there, the extra buttons
  move into a **Menu** button.

To try the phone layout on a PC: `pip install kivy`, then `python android/main.py`.

From v1.3.0 on, every APK is signed with the same project key, so a new version installs
over the old one. Its certificate's SHA-256 fingerprint is:

```
6B:F0:97:1A:BD:91:CE:1F:33:AA:EC:6D:24:9C:60:5C:44:04:BC:E0:26:CA:6D:7E:2B:8C:54:9A:48:5C:0A:EA
```

You can check it with `apksigner verify --print-certs JKA-Chat-Android.apk`. v1.2.0 was
signed with a throwaway key: uninstall it once before installing v1.3.0 or later.

From v1.3.0 the app checks this repository's latest release when it starts. If there is a
newer version, a blue "Update available" bar appears on the server list: tap it to download
the new APK, then open it to install (Android asks you to confirm). The check sends one
request to `api.github.com` and nothing else. You can also follow new releases with
[Obtainium](https://github.com/ImranR98/Obtainium) by adding this repository's URL.

## Features

**Server browser**
- Your own list of servers with map, gametype, players and ping, refreshed every 10 s
- Click a server for details: colored hostname, player list with scores and pings, all
  server variables
- Add / remove / refresh, import / export the list (`.json`, or `.txt` with one
  `ip:port name` per line)
- Right-click or `Ctrl+C` copies `connect ip:port` for the game console
- **Chat** button (or double-click a server) opens the chat for that server

**Chat**
- Joins the server as a **spectator** under the name you choose
- Shows everyone's chat (with in-game colors), team chat, and server messages
- Send to everyone or to your team, with message history (up/down arrows)
- **Whispers:** each conversation gets its own tab next to the player list; while a
  whisper tab is open, what you type goes to that person. Incoming whispers open a tab
  with an unread marker.
- **Player list with client IDs** (plus score, ping, spectators and "you"); start a
  whisper by typing a client ID
- **Click any name** in chat or the player list to *Whisper* them or *Mention* them
  (starts your message with `@name`)
- **Refresh** button (or F5) re-queries the server and reloads the server list;
  auto-reconnect if the connection drops
- **Rename** while connected (the button next to your name, or Enter in the name box)
- **Style...:** an optional prefix and suffix added to everything you send, for example a
  color code such as `^5`; on or off for whispers
- **One connection per server** on a PC: a second chat window or program can't join a
  server you're already on, and it warns you when your name is already on the server
  (e.g. you on your phone), since the server would then rename one of you

**Updates**
- When a newer release is out, a blue **Update to vX** button appears in the toolbar
  (browser, and the chat when opened on its own).
- In the `.exe` / Linux programs, **Update now** downloads the new version from this
  repository's release, checks it against the release's `SHA256SUMS.txt`, replaces the
  program and restarts it. If anything doesn't match, nothing is changed.
- Run from the Python scripts, it links to the release page instead: `git pull` updates
  them. **Skip this version** hides the button until the next release.

## What it does on your computer and network

- It talks to the game servers you add, over UDP. The only other connection is the
  update check: when the app starts, one request to `api.github.com` for this
  repository's latest release (and, if you choose **Update now**, the download from
  GitHub). No telemetry, no accounts.
- The browser sends the standard `getstatus` query, the same one in-game server lists
  use.
- The chat connects like a normal game client and **shows up as a player** in spectator
  mode, so it uses one player slot and others see your name. Some servers kick idle
  spectators, and admins can tell it is not a real game client. Ask a server's admins
  if you are unsure.
- Settings are stored in `%APPDATA%\JKATracker\` on Windows and
  `~/.config/JKATracker/` on Linux (`servers.json`, `chat.json`, `update.json`).

## Build the executables yourself

```sh
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name JKA-Server-Browser jka_server_browser.py
python -m PyInstaller --onefile --windowed --name JKA-Chat jka_chat.py
```

The results are in `dist/`.

To publish a new version: set the same number in `APP_VERSION` (`jka_update.py`) and
`__version__` (`android/main.py`), push, and publish a release with the tag `vX.Y.Z`.
The build stops if the tag and those two numbers don't match.

## Credits and license

The chat client's network code (packet compression, encoding and connection handshake)
is a Python port of parts of [OpenJK](https://github.com/JACoders/OpenJK), which is
licensed under the GNU GPL version 2. This project is therefore also released under the
**GNU General Public License v2.0** (see [LICENSE](LICENSE)).

Not affiliated with Raven Software, Activision, Lucasfilm or Disney. Star Wars and Jedi
Academy are trademarks of their respective owners.
