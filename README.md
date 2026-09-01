# Unstop MBA / Marketing Case-Competition Notifier

Get a **Telegram message** whenever a **new MBA / marketing case competition** shows up
on [Unstop](https://unstop.com). A small script checks Unstop once a day, uses Google
Gemini (free) to summarise each new competition and judge whether it's relevant to you,
and pings you on Telegram. Runs on GitHub Actions.

**Cost: ₹0.** Gemini free tier + Telegram Bot API (free) + GitHub Actions (free) = nothing to pay.

---

## How it works

```
GitHub Actions (daily 9 AM IST)
        │
        ▼
  unstop_notifier.py
   1. Fetch open competitions from Unstop's public listing endpoint
   2. Drop ones already seen (state stored in seen.json, committed back each run)
   3. Keyword pre-filter (MBA / marketing / management …) to save AI quota
   4. Gemini judges relevance + writes a 2-line summary
   5. Relevant ones → Telegram message via your bot
```

The first run just records everything currently open as a baseline (no messages),
so you only get pinged about competitions posted **after** you set it up.

---

## Setup (about 10 minutes)

### 1. Create the repo
Create a new **private** repository on GitHub and add these files to it
(drag-and-drop the whole folder in the GitHub web UI, or `git push`):

```
unstop_notifier.py
requirements.txt
README.md
.gitignore
.github/workflows/unstop.yml
```

### 2. Get your free Gemini API key
1. Go to <https://aistudio.google.com/apikey> and sign in with a Google account.
2. Click **Create API key** → copy it.

### 3. Create your free Telegram bot and get your chat id
1. In Telegram, search for **@BotFather**, start it, and send **`/newbot`**. Follow the
   prompts (give it any name and a username ending in `bot`). BotFather replies with a
   **bot token** that looks like `123456789:AAE...` — copy it.
2. Now open the bot you just created and send it **any message** (e.g. "hi"). This is
   required so the bot is allowed to message you back.
3. Get your **chat id**: in Telegram search **@userinfobot**, start it, and it replies
   with your numeric **Id** — that's your `TELEGRAM_CHAT_ID`.
   *(Alternative: open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser
   after messaging your bot, and read the `"chat":{"id": ...}` value.)*

### 4. Add your three secrets to GitHub
In your repo: **Settings → Secrets and variables → Actions → New repository secret**.
Add each of these (names must match exactly):

| Secret name          | Value                                          |
|----------------------|------------------------------------------------|
| `GEMINI_API_KEY`     | the key from step 2                            |
| `TELEGRAM_BOT_TOKEN` | the bot token from BotFather (step 3.1)        |
| `TELEGRAM_CHAT_ID`   | your numeric chat id (step 3.3)                |

> Secrets are encrypted by GitHub and are never printed in logs. Keep them out of the code.

### 5. Turn it on and test
1. Go to the **Actions** tab → enable workflows if prompted.
2. Open **Unstop Case Competition Notifier** → **Run workflow** (the `workflow_dispatch` button).
3. The **first** manual run creates the baseline (no Telegram message — that's expected).
4. Run it a **second** time to confirm it completes cleanly. From then on it runs
   automatically every day at 9 AM IST and messages you about genuinely new, relevant comps.

> **Test the Telegram pipe on demand:** when you click **Run workflow**, tick the
> **"Send a test Telegram message"** box. Instead of checking Unstop, it sends one sample
> message straight to your Telegram — if it arrives, your bot token + chat id are correct.

---

## Customising it

Everything you'd want to tweak is at the top of **`unstop_notifier.py`**:

- **What counts as relevant** — edit `RELEVANCE_PROMPT`. This is *your* prompt: name
  specific colleges (IIMs etc.), require a minimum prize, restrict to national events,
  or widen it to all management comps. Just rewrite the wording.
- **Pre-filter keywords** — `PREFILTER_KEYWORDS`. Add terms so more (or fewer) listings
  reach Gemini. Set `USE_KEYWORD_PREFILTER = False` to send every new competition to Gemini.
- **The Unstop query** — `UNSTOP_API_URL`. To filter on Unstop's side, open unstop.com,
  apply your filters, then **F12 → Network → Fetch/XHR → refresh → the `search-result`
  request → Copy as cURL**, and paste that URL here.
- **Schedule** — edit the `cron` line in `.github/workflows/unstop.yml`. It's in **UTC**
  (`30 3 * * *` = 9 AM IST). For twice a day use e.g. `30 3,15 * * *`.

## Notes & limits
- Unstop's listing endpoint is unofficial (the same one their website uses). It works well
  for a personal tool but could change; if fetches start failing, re-copy the URL from
  your browser as above.
- Telegram Bot API is free and unlimited for this kind of personal alert, and far more
  reliable than the WhatsApp bot services.
- Gemini's free tier is far more than enough for a handful of competitions per day.
- If a run fails transiently (network/Gemini), those listings stay "unseen" and are retried
  on the next run, so nothing is silently lost.

## Test locally (optional)
```bash
pip install -r requirements.txt
python unstop_notifier.py --dry-run   # fetches + filters, no AI calls, no WhatsApp
```
