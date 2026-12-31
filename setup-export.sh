#!/data/data/com.termux/files/usr/bin/bash
# Adds the automatic QALAM -> JSON export to an existing Termux setup.
set -e
DIR="$HOME/qalam"
RAW="https://raw.githubusercontent.com/missterious1/qalam-notifier/main"
[ -f "$DIR/.env" ] || { echo "Run setup-termux.sh first."; exit 1; }

echo "== Downloading the latest scripts =="
curl -fsSL "$RAW/qalam_notifier.py?v=$RANDOM" -o "$DIR/qalam_notifier.py"
curl -fsSL "$RAW/qalam_export.py?v=$RANDOM" -o "$DIR/qalam_export.py"
curl -fsSL "$RAW/start.sh?v=$RANDOM" -o "$DIR/start.sh"
chmod +x "$DIR/start.sh"

echo
echo "== Gemini API key (from aistudio.google.com/apikey) =="
echo "Leave blank to save raw tables without Gemini."
read -r -s -p "Gemini API key (hidden): " GK < /dev/tty; echo
if [ -n "$GK" ]; then
  grep -v '^export GEMINI_API_KEY=' "$DIR/.env" > "$DIR/.env.tmp" || true
  printf 'export GEMINI_API_KEY=%q\n' "$GK" >> "$DIR/.env.tmp"
  mv "$DIR/.env.tmp" "$DIR/.env"; chmod 600 "$DIR/.env"
fi

echo
echo "== Allow access to Downloads (tap Allow on the popup) =="
[ -d "$HOME/storage/downloads" ] || { termux-setup-storage; sleep 8; }

echo
echo "== Making your first qalam_data.json =="
. "$DIR/.env"
python "$DIR/qalam_export.py" --auto && touch "$DIR/.last_export"

echo
"$DIR/start.sh"
echo "From now on qalam_data.json refreshes on new marks and once a day."
