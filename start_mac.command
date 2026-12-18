#!/bin/bash
# GREEN HOUSE bot: one-step start on a Mac.
# Run it from Terminal with:  bash start_mac.command
# First run: installs everything (2-3 minutes). Leave the window open; Ctrl+C stops the bot.
cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
  echo "❌ Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/ and run this again."
  exit 1
fi

if [ ! -d .venv ]; then
  echo "📦 First run: installing (2-3 minutes)…"
  python3 -m venv .venv || exit 1
fi
source .venv/bin/activate
pip install -q --upgrade pip >/dev/null
pip install -q -r requirements.txt || { echo "❌ Install failed. Check your internet and run again."; exit 1; }

if [ ! -f .env ]; then
  cp .env.example .env
  echo
  echo "📝 I created the settings file .env and opened it in TextEdit."
  echo "   Paste your bot token after TELEGRAM_BOT_TOKEN=  (from @BotFather), save, close it,"
  echo "   then run this again:  bash start_mac.command"
  open -e .env
  exit 0
fi

if ! grep -qE '^TELEGRAM_BOT_TOKEN=.+' .env; then
  echo "📝 TELEGRAM_BOT_TOKEN is empty in .env. Paste your token from @BotFather, save, and run this again."
  open -e .env
  exit 0
fi

if [ ! -f .telegram_profile_done ]; then
  echo "🎨 Setting up the bot's Telegram profile…"
  python setup_telegram.py && touch .telegram_profile_done
fi

echo
echo "🍔 GREEN HOUSE bot is running. Keep this window open (the Mac won't sleep while it runs)."
echo "   Stop: Ctrl+C"
echo
while true; do
  caffeinate -i python bot.py
  code=$?
  [ $code -eq 130 ] && break          # stopped with Ctrl+C
  echo "⚠️  Bot stopped (code $code). Restarting in 5 seconds… (Ctrl+C to quit)"
  sleep 5 || break
done
