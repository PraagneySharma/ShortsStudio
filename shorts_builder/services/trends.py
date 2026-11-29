"""Who and what the public is searching for right now, from Google Trends.

`trending_topics()` returns people (streamers, YouTubers, actors, politicians,
artists...) and games/events (e.g. GTA 6) trending today, each with an angle
(FUNNIEST, RAGE, CRAZIEST...). The daily autopilot turns
each into a search for clips of that person, so the channel rides whatever
the internet is talking about.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from urllib.request import Request, urlopen

RSS = "https://trends.google.com/trending/rss?geo={geo}"
NS = {"ht": "https://trends.google.com/trending/rss"}

# Words that mark a trend as a game, event or thing rather than a person.
NOT_PEOPLE = {
    "vs", "v", "game", "score", "scores", "weather", "nfl", "nba", "mlb", "nhl", "ufc",
    "fc", "united", "city", "news", "today", "tonight", "live", "stock", "stocks",
    "election", "results", "update", "season", "episode", "trailer", "release",
    "day", "week", "black", "friday", "cyber", "monday", "sale", "deals", "forecast",
    "earthquake", "storm", "hurricane", "lottery", "powerball", "mega", "millions",
    "time", "draft", "playoffs", "bowl", "cup", "open", "championship", "tickets",
}


def fetch_trends(geo="US", fetch=None, timeout=20):
    """[{term, traffic, news}] from the Google Trends daily RSS, most searched first."""
    url = RSS.format(geo=geo)
    if fetch:
        text = fetch(url)
    else:
        request = Request(url, headers={"User-Agent": "Mozilla/5.0 ShortsStudio"})
        with urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8", "replace")
    root = ET.fromstring(text)
    items = []
    for item in root.iter("item"):
        term = (item.findtext("title") or "").strip()
        if not term:
            continue
        traffic = item.findtext("ht:approx_traffic", default="", namespaces=NS)
        news = [n.findtext("ht:news_item_title", default="", namespaces=NS)
                for n in item.findall("ht:news_item", NS)]
        items.append({"term": term, "traffic": _traffic(traffic), "news": [n for n in news if n]})
    items.sort(key=lambda i: -i["traffic"])
    return items


def _traffic(text):
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else 0


def looks_like_person(term):
    """Cheap guess used when no AI model is available."""
    words = re.findall(r"[A-Za-z][A-Za-z'.-]*", term)
    if not 1 < len(words) <= 3 or len(words) != len(term.split()):
        return False
    return not any(w.lower().strip(".") in NOT_PEOPLE for w in words)


ANGLES = ("FUNNIEST", "CRAZIEST", "RAGE", "WILDEST", "BEST", "SCARIEST", "CRINGIEST",
          "SMARTEST", "CLUTCH", "INSANE")

# Trends about a death, illness or tragedy don't make a fun Top 5, so skip them.
SAD_NEWS = re.compile(
    r"\b(die[sd]?|dying|death|dead|passe[sd] away|killed|obituary|funeral|mourn\w*|"
    r"tragic|tragedy|sad|cancer|diagnos\w*|hospitali[sz]ed|illness|stroke|"
    r"suicide|overdose|murder\w*|shooting|fatal|accident|injur\w*|rip)\b", re.I)


def is_sad(item):
    """True when the trend or its headlines are about a death, illness or tragedy."""
    return bool(SAD_NEWS.search(" ".join([item.get("term", "")] + list(item.get("news") or []))))
DEFAULT_ANGLE = "FUNNIEST"

PROMPT = (
    "These are today's Google Trends searches with related headlines. Pick what "
    "would make the most-viewed 'Top 5 <name> <ANGLE> Moments' YouTube Short built "
    "from clips already on YouTube: trending PEOPLE (streamers, YouTubers, athletes, "
    "actors, comedians, musicians, politicians, public figures) and trending GAMES, "
    "shows or events that have lots of clip videos (e.g. a new game launch). Skip "
    "sports scores, weather, products and places, and skip anyone trending because "
    "of a death, illness, accident or other tragedy. For each, choose the ANGLE that "
    "would get the most views, one word from: " + ", ".join(ANGLES) + ". Use the "
    "common name (e.g. 'Kai Cenat', 'GTA 6'). At most {n}, best first. Reply with "
    'only JSON: [{{"name": "...", "angle": "FUNNIEST"}}]')


def _angle(value):
    value = re.sub(r"[^A-Za-z]", "", str(value or "")).upper()
    return value if value in ANGLES else DEFAULT_ANGLE


def pick_topics(items, max_topics=4, *, key=None, model=None, request_fn=None, watchlist=()):
    """[{name, angle}] of trending people/games/events, best first.

    Watchlist names that are in today's trends or headlines come first.
    """
    from . import ai_text
    topics = []
    items = [i for i in items if not is_sad(i)]
    key = ai_text.api_key(key)
    if key and items:
        lines = "\n".join(f"- {i['term']} ({i['traffic']}+ searches): "
                          + " | ".join(i["news"][:2]) for i in items[:25])
        payload = {"temperature": 0.2, "max_tokens": 2000,
                   "reasoning": {"effort": "low", "exclude": True},
                   "messages": [{"role": "system", "content": PROMPT.format(n=max_topics)},
                                {"role": "user", "content": lines}]}
        candidates = [model] if model else []
        candidates += [m for m in ai_text.free_models(request_fn)[:3] if m not in candidates]
        for name in candidates:
            try:
                answer = ai_text._post({**payload, "model": name}, key, request_fn=request_fn)
                content = answer["choices"][0]["message"].get("content") or ""
                match = re.search(r"\[.*\]", content, re.S)
                parsed = json.loads(match.group(0)) if match else []
                for entry in parsed:
                    if isinstance(entry, dict) and str(entry.get("name", "")).strip():
                        topics.append({"name": str(entry["name"]).strip(),
                                       "angle": _angle(entry.get("angle"))})
                    elif isinstance(entry, str) and entry.strip():
                        topics.append({"name": entry.strip(), "angle": DEFAULT_ANGLE})
                if topics:
                    break
            except Exception:
                continue
    if not topics:
        topics = [{"name": i["term"].title(), "angle": DEFAULT_ANGLE}
                  for i in items if looks_like_person(i["term"])]
    text = " ".join([i["term"] for i in items] + [n for i in items for n in i["news"]]).lower()
    hot_watch = [{"name": w, "angle": DEFAULT_ANGLE} for w in watchlist if w.lower() in text]
    ordered, seen = [], set()
    for topic in hot_watch + topics:
        if topic["name"].lower() not in seen:
            seen.add(topic["name"].lower())
            ordered.append(topic)
    return ordered[:max_topics]


def pick_people(items, max_people=4, **kwargs):
    """Names only (kept for callers that don't need the angle)."""
    return [t["name"] for t in pick_topics(items, max_people, **kwargs)]


def trending_topics(geo="US", max_topics=4, **kwargs):
    fetch = kwargs.pop("fetch", None)
    return pick_topics(fetch_trends(geo, fetch=fetch), max_topics, **kwargs)
