#!/bin/sh
# Adds JKA Server Browser and JKA Chat to your Linux application menu.
# Keep this folder where it is afterwards: the menu entries point here.
cd "$(dirname "$0")" || exit 1
DIR="$(pwd)"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS"
write_entry() {
  cat > "$APPS/$1.desktop" <<ENTRY
[Desktop Entry]
Type=Application
Name=$2
Comment=$3
Exec="$DIR/$4"
Path=$DIR
Terminal=false
Categories=Game;
ENTRY
  chmod +x "$APPS/$1.desktop"
}
write_entry jka-server-browser "JKA Server Browser" "Jedi Academy server browser" run_browser.sh
write_entry jka-chat "JKA Chat" "Chat on a Jedi Academy server without the game" run_chat.sh
echo "Added to the application menu (in $APPS)."
