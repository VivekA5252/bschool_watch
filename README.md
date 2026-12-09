# bschool-watch

Watches IIM / top B-school sites + Google News RSS and pings you on Telegram.

## Setup (≈10 minutes)

1. **Telegram bot**: open Telegram → search `@BotFather` → `/newbot` → copy the token.
2. **Your chat ID**: send any message to your new bot, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `"chat":{"id": ...}`.
3. **GitHub**: create a new repo (public = unlimited free Actions minutes), upload this folder
   (make sure `.github/workflows/watch.yml` is included).
4. **Secrets**: repo → Settings → Secrets and variables → Actions → add
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `ANTHROPIC_API_KEY` (optional; enables smart filtering + summaries)
5. **Run it**: Actions tab → bschool-watch → Run workflow. The first run only
   "learns" what's already on each site (no alerts). After that you get alerts for new items.

## Test locally first (recommended)

    pip install -r requirements.txt
    export TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=...
    python agent.py test-telegram
    python agent.py check        # shows which sources work / return few items

Sources marked `LOW` or `FAIL` usually have a wrong URL or a JavaScript-rendered page.
Fix the URL (use the school's News/Admissions page) or ask for a Playwright upgrade.

## Tuning
- Too noisy? Add `ANTHROPIC_API_KEY`, or trim `keywords` in `sources.yaml`.
- Missing things? Add the school's specific news/announcements URL as another source.
