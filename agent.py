#!/usr/bin/env python3
"""
bschool-watch: watches IIM / B-school websites and news feeds, and sends
new, relevant updates to Telegram.

Usage:
  python agent.py                # normal run (what the scheduler calls)
  python agent.py check          # test every source, print how many items each yields
  python agent.py test-telegram  # send a test message
"""
import hashlib
import html
import json
import os
import re
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin

import feedparser
import requests
import yaml
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "state.json"
SOURCES_FILE = ROOT / "sources.yaml"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_SEEN_PER_SOURCE = 3000
MAX_ALERTS_PER_RUN = 40
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")

warnings.filterwarnings("ignore", message="Unverified HTTPS request")


# ---------------------------------------------------------------- fetching
def fetch(url: str) -> bytes:
    headers = {"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}
    try:
        r = requests.get(url, headers=headers, timeout=25)
    except requests.exceptions.SSLError:
        # Several Indian institute sites have broken certificates.
        r = requests.get(url, headers=headers, timeout=25, verify=False)
    r.raise_for_status()
    return r.content


def parse_page(url: str, content: bytes) -> list[dict]:
    soup = BeautifulSoup(content, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    items, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        title = " ".join(a.get_text(" ", strip=True).split())
        if not (15 <= len(title) <= 250):  # skips menu labels like "Home"
            continue
        link = urljoin(url, href)
        if link in seen:
            continue
        seen.add(link)
        items.append({"title": title, "link": link})
    return items


def parse_feed(content: bytes) -> list[dict]:
    feed = feedparser.parse(content)
    return [{"title": " ".join(e.get("title", "").split()), "link": e.get("link", "")}
            for e in feed.entries if e.get("link")]


def get_items(src: dict) -> list[dict]:
    content = fetch(src["url"])
    if src.get("type") == "feed":
        return parse_feed(content)
    return parse_page(src["url"], content)


def item_id(item: dict) -> str:
    return hashlib.sha1(item["link"].encode()).hexdigest()[:16]


# ---------------------------------------------------------------- filtering
def build_keyword_regex(words: list[str]):
    parts = []
    for w in words:
        w = re.escape(w.lower())
        # short words must match whole words ("cat", "pi"); longer ones as prefixes
        parts.append(rf"\b{w}\b" if len(w) <= 4 else rf"\b{w}")
    return re.compile("|".join(parts), re.I)


def claude_filter(items: list[dict]) -> list[dict]:
    """Ask Claude which items matter and get a category + one-line summary."""
    if not items or not os.getenv("ANTHROPIC_API_KEY") or os.getenv("USE_CLAUDE") == "0":
        return items
    try:
        import anthropic
        client = anthropic.Anthropic()
        listing = "\n".join(f"{i}. [{it['source']}] {it['title']}" for i, it in enumerate(items))
        prompt = (
            "You filter updates from Indian B-school websites and news for a person who wants: "
            "admissions, CAT/XAT/GMAT-related news, placements, new course/programme launches, "
            "new initiatives/partnerships, and notable campus news.\n"
            "Drop: routine events, generic navigation links, old/irrelevant items, duplicates "
            "(keep one of near-duplicate headlines).\n"
            "Return ONLY a JSON array like "
            '[{"i":0,"category":"Admissions|CAT|Placements|New Course|Initiative|Campus|Other",'
            '"summary":"<=20 words"}] for items worth sending.\n\n' + listing
        )
        msg = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=2000,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in msg.content if b.type == "text")
        arr = json.loads(re.search(r"\[.*\]", text, re.S).group(0))
        out = []
        for row in arr:
            idx = row.get("i")
            if isinstance(idx, int) and 0 <= idx < len(items):
                it = dict(items[idx])
                it["category"] = row.get("category", "Update")
                it["summary"] = row.get("summary", "")
                out.append(it)
        return out
    except Exception as e:  # never lose alerts because the filter failed
        print(f"[warn] Claude filter failed, sending unfiltered: {e}")
        return items


# ---------------------------------------------------------------- telegram
def tg_send(text: str):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[warn] Telegram not configured; printing instead:\n" + text)
        return
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=25,
    )
    if not r.ok:
        print(f"[error] Telegram: {r.status_code} {r.text}")


def format_and_send(items: list[dict]):
    by_source: dict[str, list[dict]] = {}
    for it in items:
        by_source.setdefault(it["source"], []).append(it)
    chunks, cur = [], ""
    for source, rows in by_source.items():
        block = f"<b>{html.escape(source)}</b>\n"
        for it in rows:
            tag = f"[{html.escape(it['category'])}] " if it.get("category") else ""
            line = f"• {tag}<a href=\"{html.escape(it['link'], quote=True)}\">{html.escape(it['title'])}</a>\n"
            if it.get("summary"):
                line += f"   <i>{html.escape(it['summary'])}</i>\n"
            block += line
        block += "\n"
        if len(cur) + len(block) > 3800:
            chunks.append(cur)
            cur = ""
        cur += block
    if cur:
        chunks.append(cur)
    for c in chunks:
        tg_send(c.strip())


# ---------------------------------------------------------------- main loop
def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"seen": {}}


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=0))


def run():
    cfg = yaml.safe_load(SOURCES_FILE.read_text())
    kw = build_keyword_regex(cfg["keywords"])
    state = load_state()
    seen = state["seen"]

    def work(src):
        try:
            return src, get_items(src), None
        except Exception as e:
            return src, [], str(e)[:120]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(work, cfg["sources"]))

    new_items, failures, seeded = [], [], 0
    for src, items, err in results:
        name = src["name"]
        if err:
            failures.append(f"{name}: {err}")
            continue
        key = src["url"]
        if key not in seen:  # first time: remember everything, don't alert
            seen[key] = [item_id(i) for i in items]
            seeded += 1
            continue
        known = set(seen[key])
        fresh = [i for i in items if item_id(i) not in known]
        seen[key] = (seen[key] + [item_id(i) for i in fresh])[-MAX_SEEN_PER_SOURCE:]
        for i in fresh:
            if src.get("skip_filter") or kw.search(i["title"]):
                new_items.append({**i, "source": name})

    print(f"sources={len(results)} seeded={seeded} new_candidates={len(new_items)} failed={len(failures)}")
    for f in failures:
        print("  [fail]", f)

    final = claude_filter(new_items[:80])[:MAX_ALERTS_PER_RUN]
    if final:
        format_and_send(final)
        print(f"sent {len(final)} alerts")
    save_state(state)


def check():
    cfg = yaml.safe_load(SOURCES_FILE.read_text())
    for src in cfg["sources"]:
        try:
            n = len(get_items(src))
            flag = "OK  " if n >= 5 else "LOW "  # LOW = maybe JS-rendered or wrong URL
            print(f"{flag} {n:4d} items  {src['name']}")
        except Exception as e:
            print(f"FAIL        {src['name']}: {str(e)[:100]}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "check":
        check()
    elif cmd == "test-telegram":
        tg_send("✅ bschool-watch is connected.")
    else:
        run()
