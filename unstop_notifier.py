#!/usr/bin/env python3
"""
Unstop MBA / Marketing Case-Competition Notifier
------------------------------------------------
Runs on a schedule (via GitHub Actions). Each run it:
  1. Fetches the latest OPEN competitions from Unstop's public listing endpoint.
  2. Skips anything it has already seen (state kept in seen.json).
  3. Runs new listings through a lightweight keyword pre-filter to save AI quota.
  4. Asks Google Gemini (free API) to judge relevance + write a short summary.
  5. Sends the relevant ones to you on Telegram via your own bot.

No paid services required. Gemini free tier + Telegram Bot API + GitHub Actions = $0.

Secrets are read from environment variables (set as GitHub Actions Secrets):
  GEMINI_API_KEY       -> from https://aistudio.google.com/apikey
  TELEGRAM_BOT_TOKEN   -> from @BotFather when you create your bot
  TELEGRAM_CHAT_ID     -> your numeric Telegram chat id (see README)
"""

import json
import os
import sys
import time
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# CONFIG  -- edit these to change what gets tracked
# ---------------------------------------------------------------------------

# Unstop public listing endpoint. You can copy a more specific URL from your
# browser (F12 -> Network -> Fetch/XHR -> the "search-result" request) if you
# want to pre-filter by category on Unstop's side. This default pulls the most
# recently opened competitions.
UNSTOP_API_URL = (
    "https://unstop.com/api/public/opportunity/search-result"
    "?opportunity=competitions&per_page=30&oppstatus=open&page=1"
)

# How many listings to inspect per run (kept small so the job stays fast).
# The endpoint returns newest-first, so 30 is plenty for a once-a-day check.

# Set to False to send EVERY new competition to Gemini (uses more free quota).
# Set to True to only send listings that look MBA/marketing/management related.
USE_KEYWORD_PREFILTER = True

# Words that make a listing worth sending to Gemini. Matched (case-insensitive)
# against the title, eligibility filters and subtype. Add/remove freely.
PREFILTER_KEYWORDS = [
    "mba", "pgdm", "b-school", "business school", "management", "marketing",
    "brand", "strategy", "consulting", "case study", "case competition",
    "business", "product", "operations", "analytics", "entrepreneur",
    "sustainability", "esg", "b-plan", "business plan", "commerce",
]

# ---------------------------------------------------------------------------
# YOUR "MIDDLE PROMPT" -- your relevance filter. The {{double-brace}}
# placeholders are filled in at runtime (see ask_gemini). The model must return
# JSON: {"is_relevant": bool, "domain": "...", "reason": "..."}. Edit freely --
# this text is kept identical to the copy saved on your Desktop.
# ---------------------------------------------------------------------------
RELEVANCE_PROMPT = """You are a relevance filter for case competition listings on Unstop.
The user is an MBA student focused on consulting, marketing, strategy, product, and general management. Finance is explicitly out of scope.
Given the competition details below, decide whether it is relevant.
A competition is RELEVANT only if ALL of these hold:
1. Eligibility includes MBA / PGDM / postgraduate management students (either explicitly, or via broad "any student / working professional" eligibility that doesn't exclude MBAs).
2. It is hosted by, or targeted at students of, an MBA-oriented institution or a corporate recruiter of MBA talent. Strong positive signals: IIMs, IITs (their DoMS/SJMSOM/VGSoM/etc.), ISB, XLRI, FMS, MDI, SPJIMR, NMIMS, top B-schools, or major companies (consulting firms, FMCG, tech, D2C brands) running flagship case comps.
3. The domain is one of: consulting, marketing, brand, strategy, product management, business/general management, operations, sustainability/ESG-strategy, HR/people, entrepreneurship, or analytics applied to business problems.
A competition is NOT RELEVANT if ANY of these hold:
- Domain is primarily finance: investment banking, equity research, trading, quant, FP&A, valuation, wealth management, fintech-lending, stock-pitch, M&A modeling, CFA-style challenges.
- Eligibility is restricted to school students, undergrads only, or a specific engineering branch with no management track.
- It is a pure coding hackathon, DSA contest, engineering design challenge, or research paper submission with no business case component.
- It is a PhD / academic research competition.
Return ONLY a compact JSON object, no prose, no code fences:
{
  "is_relevant": true | false,
  "domain": "consulting" | "marketing" | "strategy" | "product" | "general_management" | "operations" | "analytics" | "finance" | "other",
  "reason": "one short sentence, max 20 words"
}
Competition details:
Title: {{title}}
Organizer: {{organizer}}
Eligibility: {{eligibility}}
Categories/Tags: {{categories}}
Description: {{description}}"""

# Gemini model. Google retires old model names periodically. If a run's Gemini
# health check (--diagnose) returns HTTP 404 "no longer available", update this to
# the model name it recommends, or try the rolling alias "gemini-flash-latest".
GEMINI_MODEL = "gemini-3.6-flash"

SEEN_FILE = Path(__file__).parent / "seen.json"

# A browser-like User-Agent so Unstop returns JSON rather than blocking us.
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://unstop.com/competitions",
    "Origin": "https://unstop.com",
    "X-Requested-With": "XMLHttpRequest",
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(msg: str) -> None:
    print(msg, flush=True)


def load_seen() -> set:
    if SEEN_FILE.exists():
        try:
            return set(json.loads(SEEN_FILE.read_text() or "[]"))
        except (json.JSONDecodeError, ValueError):
            log("WARN: seen.json was unreadable; treating as empty.")
    return set()


def save_seen(ids: set) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(ids)))


def _extract_listings(payload: dict) -> list:
    data = payload.get("data", {})
    listings = data.get("data", []) if isinstance(data, dict) else []
    return listings if isinstance(listings, list) else []


def fetch_competitions() -> list:
    """Fetch Unstop listings. Unstop (Cloudflare) blocks datacenter IPs like
    GitHub Actions runners, so we try the API directly first, then fall back to
    free public proxy relays that fetch from a non-blocked IP."""
    from urllib.parse import quote
    q = quote(UNSTOP_API_URL, safe="")
    routes = [
        ("direct", UNSTOP_API_URL),
        ("allorigins", f"https://api.allorigins.win/raw?url={q}"),
        ("corsproxy", f"https://corsproxy.io/?url={q}"),
        ("codetabs", f"https://api.codetabs.com/v1/proxy/?quest={UNSTOP_API_URL}"),
    ]
    errors = []
    for name, url in routes:
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=45)
            if resp.status_code != 200:
                msg = f"{name}: HTTP {resp.status_code} {resp.text[:120]!r}"
                log("  " + msg)
                errors.append(msg)
                continue
            listings = _extract_listings(resp.json())
            if listings:
                log(f"  fetched {len(listings)} listing(s) via {name}")
                return listings
            errors.append(f"{name}: HTTP 200 but no listings in payload")
        except Exception as e:  # noqa: BLE001 - want the reason recorded
            msg = f"{name}: {type(e).__name__}: {e}"
            log("  " + msg)
            errors.append(msg)
    raise RuntimeError("All Unstop fetch routes failed -> " + " | ".join(errors))


def competition_url(comp: dict) -> str:
    for key in ("seo_url", "public_url", "short_url"):
        val = comp.get(key)
        if val:
            return val if str(val).startswith("http") else f"https://unstop.com/{str(val).lstrip('/')}"
    return f"https://unstop.com/competitions/{comp.get('id', '')}"


def filters_text(comp: dict) -> str:
    out = []
    for f in comp.get("filters", []) or []:
        if isinstance(f, dict):
            out.append(str(f.get("name") or f.get("value") or ""))
        else:
            out.append(str(f))
    return ", ".join([x for x in out if x])


def prizes_text(comp: dict) -> str:
    out = []
    for p in comp.get("prizes", []) or []:
        if isinstance(p, dict):
            cash = p.get("cash")
            rank = p.get("rank")
            if cash:
                out.append(f"Rank {rank}: {cash}" if rank else str(cash))
    return "; ".join(out) if out else "Not specified"


def team_text(comp: dict) -> str:
    req = comp.get("regnRequirements") or {}
    lo, hi = req.get("min_team_size"), req.get("max_team_size")
    if lo and hi:
        return f"{lo}-{hi} members" if lo != hi else f"{lo} member(s)"
    return "Not specified"


def passes_prefilter(comp: dict) -> bool:
    if not USE_KEYWORD_PREFILTER:
        return True
    haystack = " ".join([
        str(comp.get("title", "")),
        str(comp.get("subtype", "")),
        filters_text(comp),
    ]).lower()
    return any(kw in haystack for kw in PREFILTER_KEYWORDS)


def ask_gemini(comp: dict, api_key: str) -> dict | None:
    organizer = (comp.get("organisation") or {}).get("name", "Unknown")
    eligibility = filters_text(comp) or "Not specified"
    categories = " / ".join(
        [str(comp.get("type", "")), str(comp.get("subtype", ""))]
    ).strip(" /") or "Not specified"
    description = (
        f"Region: {comp.get('region', 'N/A')}; Team size: {team_text(comp)}; "
        f"Prizes: {prizes_text(comp)}; Registrations: {comp.get('registerCount', 'N/A')}"
    )
    # Fill the {{placeholders}} via replace() (not .format) so the literal JSON
    # braces in the prompt are preserved.
    prompt = (
        RELEVANCE_PROMPT
        .replace("{{title}}", str(comp.get("title", "")))
        .replace("{{organizer}}", organizer)
        .replace("{{eligibility}}", eligibility)
        .replace("{{categories}}", categories)
        .replace("{{description}}", description)
    )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={api_key}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"response_mime_type": "application/json", "temperature": 0.2},
    }
    # Retry transient overloads (429/500/503) — Gemini's flash models get busy.
    for attempt in range(1, 4):
        try:
            r = requests.post(url, json=body, timeout=60)
            if r.status_code in (429, 500, 503) and attempt < 3:
                log(f"  Gemini {r.status_code} for '{comp.get('title','')}' (attempt {attempt}); retrying...")
                time.sleep(5 * attempt)
                continue
            r.raise_for_status()
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except (requests.RequestException, KeyError, IndexError, json.JSONDecodeError) as e:
            log(f"  ! Gemini attempt {attempt} failed for '{comp.get('title','')}': {e}")
            if attempt < 3:
                time.sleep(5 * attempt)
                continue
            return None
    return None


def send_telegram(message: str, bot_token: str, chat_id: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    # Plain text (no parse_mode) so competition titles with special characters
    # can never break Telegram's Markdown/HTML parser.
    payload = {"chat_id": chat_id, "text": message, "disable_web_page_preview": False}
    try:
        r = requests.post(url, json=payload, timeout=30)
        r.raise_for_status()
        return True
    except requests.RequestException as e:
        detail = getattr(e.response, "text", "") if getattr(e, "response", None) else ""
        log(f"  ! Telegram send failed: {e} {detail}")
        return False


def build_message(comp: dict, verdict: dict) -> str:
    college = (comp.get("organisation") or {}).get("name", "Unknown")
    domain = (verdict.get("domain") or "").strip()
    reason = (verdict.get("reason") or "").strip()
    lines = [
        "🎯 New MBA Case Competition",
        "",
        f"{comp.get('title', 'Untitled')}",
        f"🏫 {college}",
    ]
    if domain:
        lines.append(f"🧭 Domain: {domain}")
    if reason:
        lines.append(f"📝 {reason}")
    lines += [
        f"🏆 Prize: {prizes_text(comp)}",
        f"👥 Team: {team_text(comp)}",
        f"📍 {comp.get('region', 'N/A')}",
        f"⏰ Deadline: {comp.get('end_date', 'N/A')}",
        f"🔗 {competition_url(comp)}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    # --diagnose: fetch the live feed and report, per listing, whether it passes
    # the keyword pre-filter and (if so) Gemini's verdict. Writes diagnostics.txt
    # (committed by the workflow) for inspection. Does NOT notify or touch seen.json.
    if "--diagnose" in sys.argv:
        out = []
        try:
            comps = fetch_competitions()
        except Exception as e:  # noqa: BLE001
            (Path(__file__).parent / "diagnostics.txt").write_text(f"FETCH FAILED: {e}")
            log(f"diagnose fetch failed: {e}")
            return 1
        # Gemini health check — reveals WHY calls fail (bad key, wrong model, quota).
        try:
            turl = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{GEMINI_MODEL}:generateContent?key={gemini_key}")
            tr = requests.post(turl, json={"contents": [{"parts": [{"text": "Reply OK"}]}]}, timeout=30)
            out.append(f"GEMINI HEALTH: HTTP {tr.status_code} | key_len={len(gemini_key)} "
                       f"| model={GEMINI_MODEL} | body={tr.text[:250]}")
        except Exception as e:  # noqa: BLE001
            out.append(f"GEMINI HEALTH: exception {type(e).__name__}: {e}")
        out.append(f"Fetched {len(comps)} listings. Decisions for up to 15:")
        for comp in comps[:15]:
            title = str(comp.get("title", ""))[:70]
            org = ((comp.get("organisation") or {}).get("name", ""))[:30]
            pf = passes_prefilter(comp)
            line = (f"- {title} | org={org} | filters={filters_text(comp)[:45]} "
                    f"| prefilter={'PASS' if pf else 'DROP'}")
            if pf and gemini_key:
                v = ask_gemini(comp, gemini_key)
                line += (f" | gemini_relevant={v.get('is_relevant')} "
                         f"({v.get('domain')}: {str(v.get('reason',''))[:50]})") if v else " | gemini=ERROR"
                time.sleep(1)
            out.append(line)
        report = "\n".join(out)
        (Path(__file__).parent / "diagnostics.txt").write_text(report)
        log(report)
        return 0

    # --test-notify: send ONE sample Telegram message and exit. Confirms your
    # bot token + chat id work, without touching Unstop or the seen.json state.
    if "--test-notify" in sys.argv:
        if not all([tg_token, tg_chat_id]):
            log("ERROR: Missing TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID.")
            return 1
        sample = (
            "✅ Test message from your Unstop notifier.\n\n"
            "If you can read this, your Telegram bot token and chat id are set up "
            "correctly. Real alerts will look similar and arrive whenever a new "
            "MBA/marketing case competition is posted on Unstop."
        )
        ok = send_telegram(sample, tg_token, tg_chat_id)
        log("✓ Test message sent." if ok else "✗ Test message FAILED — check the token/chat id (see error above).")
        return 0 if ok else 1

    dry_run = "--dry-run" in sys.argv
    if not dry_run and not all([gemini_key, tg_token, tg_chat_id]):
        present = {
            "GEMINI_API_KEY": bool(gemini_key),
            "TELEGRAM_BOT_TOKEN": bool(tg_token),
            "TELEGRAM_CHAT_ID": bool(tg_chat_id),
        }
        msg = "Missing required secret(s). Present flags (true = set): " + json.dumps(present)
        log("ERROR: " + msg)
        try:
            (Path(__file__).parent / "last_error.txt").write_text(msg)
        except OSError:
            pass
        return 1

    first_run = not SEEN_FILE.exists()
    seen = load_seen()

    err_file = Path(__file__).parent / "last_error.txt"
    log("Fetching Unstop competitions...")
    try:
        comps = fetch_competitions()
    except Exception as e:  # noqa: BLE001
        import traceback
        detail = f"{e}\n\n{traceback.format_exc()}"
        log(f"ERROR: could not fetch Unstop listings: {e}")
        try:
            err_file.write_text(detail)  # committed back so it can be inspected
        except OSError:
            pass
        return 1
    # Fetch worked -> clear any stale error file from a previous failed run.
    if err_file.exists():
        try:
            err_file.unlink()
        except OSError:
            pass
    log(f"Fetched {len(comps)} listing(s).")

    new_comps = [c for c in comps if str(c.get("id")) not in seen]
    log(f"{len(new_comps)} new since last run.")

    # First run: record everything as a baseline and DON'T notify, so you don't
    # get flooded with every currently-open competition on day one.
    if first_run:
        for c in comps:
            seen.add(str(c.get("id")))
        save_seen(seen)
        log("First run: baseline saved, no notifications sent. Future runs alert on new listings only.")
        return 0

    notified = 0
    for comp in new_comps:
        cid = str(comp.get("id"))
        title = comp.get("title", "Untitled")

        if not passes_prefilter(comp):
            log(f"- Skip (prefilter): {title}")
            seen.add(cid)
            continue

        log(f"* Evaluating: {title}")
        if dry_run:
            log(f"  [dry-run] would ask Gemini + notify. URL: {competition_url(comp)}")
            continue

        verdict = ask_gemini(comp, gemini_key)
        if verdict is None:
            # Transient failure: leave it unseen so the next run retries it.
            log("  ! Skipping (will retry next run).")
            continue

        seen.add(cid)  # successfully evaluated -> never re-evaluate
        if verdict.get("is_relevant") in (True, "true", "True", "yes"):
            msg = build_message(comp, verdict)
            if send_telegram(msg, tg_token, tg_chat_id):
                notified += 1
                log(f"  ✓ Telegram sent: {title}")
            time.sleep(1)
        else:
            log("  – Not relevant.")
        time.sleep(1)  # be gentle with the Gemini free tier

    if not dry_run:
        save_seen(seen)
    log(f"Done. {notified} notification(s) sent this run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
