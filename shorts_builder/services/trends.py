"""Who the public is searching for right now, from Google Trends.

`trending_people()` returns names of people (streamers, YouTubers, actors,
politicians, artists...) who are trending today. The daily autopilot turns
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


PROMPT = (
    "These are today's Google Trends searches with related headlines. Return a JSON "
    "array of the trending PEOPLE whose clips would make popular YouTube Shorts: "
    "streamers, YouTubers, influencers, athletes, actors, comedians, musicians, "
    "politicians and other public figures. Use each person's common full name. "
    "Skip teams, games, products, places and events. At most {n} names, most "
    "searched first. Reply with only the JSON array.")


def pick_people(items, max_people=4, *, key=None, model=None, request_fn=None, watchlist=()):
    """Names of trending people, best first. Watchlist names that trend come first."""
    from . import ai_text
    names = []
    key = ai_text.api_key(key)
    if key and items:
        lines = "\n".join(f"- {i['term']} ({i['traffic']}+ searches): "
                          + " | ".join(i["news"][:2]) for i in items[:25])
        payload = {"temperature": 0.2, "max_tokens": 2000,
                   "reasoning": {"effort": "low", "exclude": True},
                   "messages": [{"role": "system", "content": PROMPT.format(n=max_people)},
                                {"role": "user", "content": lines}]}
        candidates = [model] if model else []
        candidates += [m for m in ai_text.free_models(request_fn)[:3] if m not in candidates]
        for name in candidates:
            try:
                answer = ai_text._post({**payload, "model": name}, key, request_fn=request_fn)
                content = answer["choices"][0]["message"].get("content") or ""
                match = re.search(r"\[.*\]", content, re.S)
                parsed = json.loads(match.group(0)) if match else []
                names = [str(n).strip() for n in parsed if str(n).strip()]
                if names:
                    break
            except Exception:
                continue
    if not names:
        names = [i["term"].title() for i in items if looks_like_person(i["term"])]
    lowered = {i["term"].lower() for i in items} | {n.lower() for n in names}
    hot_watch = [w for w in watchlist if w.lower() in lowered
                 or any(w.lower() in " ".join(i["news"]).lower() for i in items)]
    ordered = []
    for name in list(hot_watch) + names:
        if name.lower() not in {o.lower() for o in ordered}:
            ordered.append(name)
    return ordered[:max_people]


def trending_people(geo="US", max_people=4, **kwargs):
    fetch = kwargs.pop("fetch", None)
    return pick_people(fetch_trends(geo, fetch=fetch), max_people, **kwargs)
