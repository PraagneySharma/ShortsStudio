"""Weekly review: which Shorts won, which lost, why, and what to change.

    py -3.13 -m shorts_builder daily review

The daily run also does this by itself once a week. It

1. reads each uploaded Short's numbers over its first 7 days (views, viewers
   who stayed instead of swiping away, average view %, likes, subscribers,
   and the retention curve),
2. compares winners and losers by creator, source, title word, hook,
   clip length, Short length and clip choice,
3. writes `reports/weekly_review_YYYY-MM-DD.md` (`..._<Channel>.md` for an
   extra channel), and
4. saves what it learned to `.private/learned.json` (each extra channel has
   its own in `.private/channels/<Name>/`), which the daily run
   reads: better sources get more slots, weaker ones fewer (never zero, so
   they can recover), clip length is tested as an experiment and the winner
   gets most Shorts, and the caption writer is shown the hooks and title
   words that worked and the ones that didn't.

Small samples lie, so nothing is applied until enough Shorts are old enough
to judge, and every estimate is pulled towards the channel average until a
group has several Shorts behind it.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import DATA_ROOT
from . import copyright

LEARNED_FILE = DATA_ROOT / ".private" / "learned.json"
REPORT_DIRECTORY = DATA_ROOT / "reports"
SNAPSHOT_DIRECTORY = DATA_ROOT / ".private" / "analytics"

REVIEW_EVERY_DAYS = 7
LOOKBACK_DAYS = 35           # Shorts uploaded this recently are compared
MIN_AGE_DAYS = 3             # younger Shorts are listed but not judged yet
MIN_JUDGED = 8               # fewer judged Shorts than this: report only, change nothing
SHRINK = 3.0                 # a group needs ~3 Shorts before its own average counts half
MIN_WEIGHT, MAX_WEIGHT = 0.4, 2.5

# Clip length experiment (seconds per clip). A Top 5 Short has four clips and stays under
# 60 seconds, because YouTube blocks longer ones worldwide when they are claimed.
TOP5_CLIPS = 4
CLIP_ARMS = (10, 14)
# One-clip formats test the length of their single clip instead.
CLIP_ARMS_BY_LAYOUT = {"top5": CLIP_ARMS, "speech": (30, 42, 55), "split": (15, 22, 29)}
EXPLOIT_SHARE = 0.6          # once a winner is clear, it gets this share of Shorts
MIN_PER_ARM = 4

PLAY_ORDER = (3, 5, 2, 4, 1)  # same as rendering.fast_render (kept here to avoid PIL)
TITLE = re.compile(r"^Top 5 (?P<creator>.+?) (?P<kind>[A-Z][A-Z ]*[A-Z]) Moments$")


# ------------------------------------------------------------------ learned
def clip_arms(layout="top5"):
    return CLIP_ARMS_BY_LAYOUT.get((layout or "top5").lower(), CLIP_ARMS)


def learned_path(channel=None):
    """learned.json of the main channel (None) or of an extra channel."""
    if not channel:
        return LEARNED_FILE
    from . import channels
    return channels.private_folder(channel) / "learned.json"


def load_learned(path=LEARNED_FILE):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_learned(learned, path=LEARNED_FILE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(learned, indent=2), encoding="utf-8")
    os.replace(temp, path)


def review_due(learned, now=None):
    when = learned.get("reviewed_at")
    if not when:
        return True
    try:
        last = datetime.fromisoformat(when)
    except ValueError:
        return True
    now = now or datetime.now()
    return now - last >= timedelta(days=REVIEW_EVERY_DAYS) - timedelta(hours=2)


def source_label(source):
    """Stable name for a source in automation.json, used to weight it."""
    if source.get("topic"):
        return "trending"
    for key in ("channel", "search", "playlist"):
        if source.get(key):
            return f"{key}:{str(source[key]).strip().lower()}"
    return "unknown"


def source_weight(learned, label):
    return float((learned.get("source_weights") or {}).get(label, 1.0))


def choose_clip_seconds(learned, recent_arms, rng=None, arms=CLIP_ARMS):
    """Clip length for the next Short.

    Until the review has picked a winner, lengths take turns so each gets a
    fair test. After that the winner gets most Shorts and the others keep
    getting a few, in case the audience changes.
    """
    rng = rng or random.Random()
    arms = tuple(arms)
    counts = {arm: 0 for arm in arms}
    for arm in recent_arms:
        if arm in counts:
            counts[arm] += 1
    best = (learned.get("clip_seconds") or {}).get("best")
    least_used = lambda pool: min(pool, key=lambda a: (counts[a], arms.index(a)))
    if best in arms:
        if rng.random() < EXPLOIT_SHARE:
            return best
        return least_used([a for a in arms if a != best])
    return least_used(list(arms))


def caption_guidance(learned):
    """Text for the caption writer about what worked on this channel, or ''."""
    lines = []
    kinds = learned.get("kinds") or {}
    if kinds.get("best"):
        lines.append("Title words that got the most views on this channel: "
                     + ", ".join(kinds["best"]) + ". Prefer one of them when it fits the clips.")
    if kinds.get("worst"):
        lines.append("Title words that got the fewest views: " + ", ".join(kinds["worst"])
                     + ". Avoid them unless nothing else fits.")
    hooks = learned.get("hooks") or {}
    if hooks.get("best"):
        lines.append("Hooks/titles from our best Shorts (match their energy, don't copy them): "
                     + " | ".join(hooks["best"]))
    if hooks.get("worst"):
        lines.append("Hooks/titles from our weakest Shorts (avoid this style): "
                     + " | ".join(hooks["worst"]))
    for note in learned.get("caption_notes") or []:
        lines.append(note)
    return "\n".join(lines)


# ------------------------------------------------------------------ features
def parse_title(title):
    match = TITLE.match(" ".join(str(title or "").split()))
    if not match:
        return None, None
    return match.group("creator"), match.group("kind")


def _squash(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def captions_of(entry):
    if entry.get("captions"):
        return list(entry["captions"])
    found = {}
    for line in str(entry.get("description") or "").splitlines():
        match = re.match(r"#([1-5]) (.+)", line.strip())
        if match:
            found[int(match.group(1))] = match.group(2)
    return [found[r] for r in sorted(found)]


def first_hook(row):
    """The caption on the first clip viewers see (rank 3 plays first).

    One-clip formats have no clip captions: their title is the hook."""
    if row.get("layout", "top5") != "top5":
        return row["title"] or None
    caps = row["captions"]
    if len(caps) < 4:
        return caps[0] if caps else None
    return caps[len(caps) - 3]       # rank 3, whether the captions start at rank 1 or 2


def length_bucket(seconds):
    if not seconds:
        return "unknown"
    if seconds <= 70:
        return "up to 70s"
    if seconds <= 100:
        return "71-100s"
    if seconds <= 130:
        return "101-130s"
    return "over 130s"


def _clip_arm(entry, length, layout="top5"):
    if entry.get("clip_seconds"):
        return int(entry["clip_seconds"])
    if length:
        per = length / 5 if layout == "top5" else length
        return min(clip_arms(layout), key=lambda a: abs(a - per))
    return None


def build_rows(history_videos, stats, layout="top5"):
    """One row per uploaded Short: what we chose, and how it did."""
    rows, names = [], {}
    for source_id, entry in history_videos.items():
        if entry.get("status") != "uploaded":
            continue
        from ..services.analytics import video_id
        vid = video_id(entry.get("youtube_url"))
        info = stats.get(vid)
        if not vid or not info or info.get("missing"):
            continue
        title = entry.get("short_title") or ""
        creator, kind = parse_title(title)
        creator = entry.get("creator") or creator or "(other title)"
        creator = names.setdefault(_squash(creator) or creator, creator)  # "xqc" == "xQc"
        kind = entry.get("kind") or kind or "(other title)"
        channel = entry.get("channel") or ""
        views = info.get("views")
        if views is None:
            views = info.get("public_views", 0)
        views = int(views or 0)
        engaged = info.get("engagedViews")
        stay = (float(engaged) / views) if engaged is not None and views else None
        length = info.get("length_seconds")
        clips = entry.get("clips") or []
        heats = [c.get("heat") for c in clips if c.get("heat") is not None]
        published = info.get("published_at") or info.get("scheduled_for")
        hour = None
        if published:
            try:
                hour = datetime.fromisoformat(published.replace("Z", "+00:00")).astimezone().hour
            except ValueError:
                pass
        rows.append({
            "id": vid, "source_video": source_id, "url": f"https://www.youtube.com/shorts/{vid}",
            "title": title, "creator": creator, "kind": kind,
            "source": entry.get("source") or "unknown",
            "trending": bool(entry.get("topic")),
            "own_channel": bool(creator and _squash(creator) and _squash(creator) in _squash(channel)),
            "source_channel": channel,
            "audio": entry.get("audio"),
            "claim": (entry.get("claim") or {}).get("state"),
            "captions": captions_of(entry),
            "length": length, "length_bucket": length_bucket(length),
            "clip_seconds": _clip_arm(entry, length, layout), "layout": layout,
            "clips": clips, "avg_heat": statistics.mean(heats) if heats else None,
            "hour": hour, "age_days": info.get("age_days"), "privacy": info.get("privacy"),
            "scheduled_for": info.get("scheduled_for"),
            "views": views, "stay": stay,
            "avg_view_pct": info.get("averageViewPercentage"),
            "avg_view_seconds": info.get("averageViewDuration"),
            "likes": int(info.get("likes", info.get("public_likes", 0)) or 0),
            "subs": info.get("subscribersGained"),
            "shares": info.get("shares"),
            "comments": int(info.get("comments", info.get("public_comments", 0)) or 0),
            "retention": info.get("retention") or [],
            "measured_by": "analytics" if info.get("views") is not None else "public count",
        })
    return rows


def score(row):
    """Reach on a log scale: twice the views is always the same step up."""
    return math.log10(1 + row["views"])


def judged(rows):
    return [r for r in rows if (r["age_days"] or 0) >= MIN_AGE_DAYS and r["privacy"] != "private"]


# ------------------------------------------------------------------ analysis
def compare(rows, key, min_n=1):
    """Per value of `key`: count, median views, stayed %, avg view %, lift.

    `lift` is how many times the channel's typical views this group gets,
    pulled towards 1.0 when the group is small.
    """
    if not rows:
        return []
    overall = statistics.mean(score(r) for r in rows)
    groups = {}
    for r in rows:
        value = r[key] if not callable(key) else key(r)
        if value is None:
            continue
        groups.setdefault(value, []).append(r)
    table = []
    for value, members in groups.items():
        if len(members) < min_n:
            continue
        n = len(members)
        diff = statistics.mean(score(m) for m in members) - overall
        shrunk = diff * n / (n + SHRINK)
        stays = [m["stay"] for m in members if m["stay"] is not None]
        avps = [float(m["avg_view_pct"]) for m in members if m["avg_view_pct"] is not None]
        table.append({"value": value, "n": n,
                      "median_views": statistics.median(m["views"] for m in members),
                      "stay": statistics.mean(stays) if stays else None,
                      "avg_view_pct": statistics.mean(avps) if avps else None,
                      "lift": 10 ** shrunk})
    table.sort(key=lambda t: -t["lift"])
    return table


def watch_at(curve, fraction):
    """Share of viewers still watching at `fraction` of the Short (linear between points)."""
    if not curve:
        return None
    points = sorted(curve)
    if fraction <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= fraction <= x1:
            return y0 + (y1 - y0) * ((fraction - x0) / (x1 - x0) if x1 > x0 else 0)
    return points[-1][1]


def clip_edges(row):
    """Fractions of the Short where each clip (in play order) ends.

    One-clip formats are split into fifths instead."""
    if row.get("layout", "top5") != "top5":
        return [0.2, 0.4, 0.6, 0.8, 1.0]
    seconds = {c.get("rank"): c.get("seconds") for c in row["clips"]}
    order = [r for r in PLAY_ORDER if seconds.get(r)]
    if len(order) >= 4:
        lengths = [seconds[r] for r in order]
    else:
        lengths = [1.0] * 5
    total = sum(lengths)
    edges, run = [], 0.0
    for length in lengths:
        run += length
        edges.append(run / total)
    return edges


def retention_by_clip(rows):
    """Average share still watching at the end of each clip, in play order.

    Returns [(position, label, share_still_watching, drop_during_this_part)],
    label being the rank shown ("#3") or, for one-clip formats, "0-20%".
    """
    with_curve = [r for r in rows if r["retention"]]
    if not with_curve:
        return []
    out = []
    for position, rank in enumerate(PLAY_ORDER):
        starts, ends = [], []
        for r in with_curve:
            edges = clip_edges(r)
            if position >= len(edges):
                continue             # four-clip Shorts have no #1
            start = edges[position - 1] if position else 0.0
            starts.append(watch_at(r["retention"], start + 0.005))
            ends.append(watch_at(r["retention"], edges[position] - 0.005))
        if not starts:
            continue
        s, e = statistics.mean(starts), statistics.mean(ends)
        one_clip = with_curve[0].get("layout", "top5") != "top5"
        label = f"{position * 20}-{position * 20 + 20}%" if one_clip else f"#{rank}"
        out.append((position + 1, label, e, s - e))
    return out


def hook_hold(row):
    """Share still watching a quarter of the way into the first clip."""
    if not row["retention"]:
        return None
    return watch_at(row["retention"], clip_edges(row)[0] * 0.25)


def _clear_winner(table, min_n):
    sized = [t for t in table if t["n"] >= min_n]
    if len(sized) < 2:
        return None
    best, second = sized[0], sized[1]
    return best["value"] if best["lift"] >= second["lift"] * 1.15 else None


def learn(rows, previous=None, arms=CLIP_ARMS):
    """What the daily run should change, from the judged Shorts."""
    previous = previous or {}
    learned = {"reviewed_at": datetime.now().isoformat(timespec="seconds"),
               "judged": len(rows)}
    if len(rows) < MIN_JUDGED:
        # Keep whatever earlier reviews decided; only the review date moves.
        return {**previous, **learned, "applied": False}
    weights = {}
    for t in compare(rows, "source"):
        if t["value"] in ("unknown", "trending"):
            continue
        weights[t["value"]] = round(max(MIN_WEIGHT, min(MAX_WEIGHT, t["lift"])), 2)
    learned["source_weights"] = weights
    learned["creator_lift"] = {t["value"]: round(t["lift"], 2) for t in compare(rows, "creator")}
    kinds = [t for t in compare(rows, "kind") if t["value"] != "(other title)"]
    learned["kinds"] = {
        "best": [t["value"] for t in kinds if t["lift"] >= 1.15 and t["n"] >= 2][:3],
        "worst": [t["value"] for t in kinds if t["lift"] <= 0.85 and t["n"] >= 2][-3:],
    }
    ordered = sorted(rows, key=score, reverse=True)
    quarter = max(1, len(ordered) // 4)
    pick = lambda group: [h for h in (first_hook(r) for r in group) if h][:6]
    learned["hooks"] = {"best": pick(ordered[:quarter]), "worst": pick(ordered[-quarter:])}
    tested = compare([r for r in rows if r["clip_seconds"] in arms], "clip_seconds")
    learned["clip_seconds"] = {
        "arms": {str(t["value"]): {"n": t["n"], "lift": round(t["lift"], 2),
                                   "median_views": t["median_views"]} for t in tested},
        "best": _clear_winner(tested, MIN_PER_ARM),
    }
    notes = []
    drops = retention_by_clip(rows)
    if drops:
        worst = max(drops, key=lambda d: d[3])
        if worst[0] == 1 and worst[3] > 0.25:
            notes.append("Most viewers leave in the first part. The opening hook "
                         "must make the payoff feel close: name what is about to happen.")
    learned["caption_notes"] = notes
    learned["applied"] = True
    return learned


# ------------------------------------------------------------------ report
def _pct(value):
    return "-" if value is None else f"{value * 100:.0f}%"


def _num(value):
    if value is None:
        return "-"
    value = float(value)
    return f"{value / 1000:.1f}k" if value >= 10000 else f"{value:.0f}"


def _secs(value):
    return "-" if not value else f"{value:.0f}s"


def _short_table(rows):
    lines = ["| Short | Views | Stayed | Avg viewed | Length | Likes | Subs |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        avp = "-" if r["avg_view_pct"] is None else f"{float(r['avg_view_pct']):.0f}%"
        lines.append(f"| [{r['title'] or r['id']}]({r['url']}) | {_num(r['views'])} | "
                     f"{_pct(r['stay'])} | {avp} | {_secs(r['length'])} | {r['likes']} | "
                     f"{_num(r['subs'])} |")
    return "\n".join(lines)


def _compare_table(title, table):
    if len(table) < 2:
        return ""
    lines = [f"**{title}**", "", "| | Shorts | Median views | Stayed | Avg viewed | vs. typical |",
             "|---|---:|---:|---:|---:|---:|"]
    for t in table:
        avp = "-" if t["avg_view_pct"] is None else f"{t['avg_view_pct']:.0f}%"
        lines.append(f"| {t['value']} | {t['n']} | {_num(t['median_views'])} | "
                     f"{_pct(t['stay'])} | {avp} | {t['lift']:.2f}x |")
    return "\n".join(lines) + "\n"


def findings(rows):
    """Plain sentences about what separates winners from losers."""
    out = []
    checks = [("creator", "Creator"), ("kind", "Title word"), ("clip_seconds", "Clip length"),
              ("length_bucket", "Short length"), ("trending", "Trending pick"),
              ("own_channel", "Clips from the creator's own channel"), ("source", "Source")]
    for key, name in checks:
        table = [t for t in compare(rows, key) if t["n"] >= 2]
        if len(table) < 2:
            continue
        best, worst = table[0], table[-1]
        if best["lift"] / worst["lift"] < 1.3:
            continue
        def label(v):
            if key == "clip_seconds":
                return f"{v}s clips"
            if isinstance(v, bool):
                return "yes" if v else "no"
            return str(v).split(":", 1)[-1] if key == "source" else v
        out.append(f"{name}: **{label(best['value'])}** got {best['lift'] / worst['lift']:.1f}x "
                   f"the views of **{label(worst['value'])}** ({best['n']} vs {worst['n']} Shorts).")
    if len(out) > 1:
        out.append("These overlap (one creator may also have had one clip length), so read "
                   "each line as a lead; the clip length test is what separates them over time.")
    stays = [r for r in rows if r["stay"] is not None]
    if len(stays) >= 4:
        a = sorted(stays, key=lambda r: r["stay"])
        low, high = a[:len(a) // 2], a[len(a) // 2:]
        lv = statistics.median(r["views"] for r in low)
        hv = statistics.median(r["views"] for r in high)
        if hv > lv * 1.3:
            out.append(f"Shorts that fewer people swipe away get more views "
                       f"(median {_num(hv)} vs {_num(lv)}): the first second decides reach.")
    holds = [(hook_hold(r), r) for r in rows if hook_hold(r) is not None]
    if len(holds) >= 4:
        holds.sort(key=lambda x: x[0])
        out.append(f"Hook hold ranges from {_pct(holds[0][0])} to {_pct(holds[-1][0])} of "
                   f"viewers still watching early in the first clip.")
    return out


def ai_read(rows, facts, key=None, request_fn=None):
    """A short 'why' written by a text model, or None without a key or on failure."""
    from ..services import ai_text
    key = ai_text.api_key(key)
    if not key or not rows:
        return None
    lines = []
    for r in sorted(rows, key=score, reverse=True):
        lines.append(f"- {r['title']} | views {r['views']} | stayed {_pct(r['stay'])} | "
                     f"avg viewed {r['avg_view_pct'] or '-'}% | length {_secs(r['length'])} | "
                     f"hooks: {' / '.join(r['captions'])}")
    prompt = ("You review a YouTube Shorts channel that posts 'Top 5 <streamer> <KIND> "
              "Moments' compilations. Below are its Shorts, best first, with their numbers, and "
              "facts already computed. In at most 6 short bullet points, explain why the top "
              "Shorts beat the bottom ones (creator, title word, hooks, length) and give 3 "
              "concrete changes. Be specific, no fluff, don't repeat numbers already given.\n\n"
              + "\n".join(lines) + "\n\nFacts:\n" + "\n".join(facts))
    payload = {"temperature": 0.3, "max_tokens": 3000,
               "reasoning": {"effort": "low", "exclude": True},
               "messages": [{"role": "user", "content": prompt}]}
    for name in ai_text.free_models(request_fn)[:3]:
        try:
            answer = ai_text._post({**payload, "model": name}, key, request_fn=request_fn)
            text = (answer["choices"][0]["message"].get("content") or "").strip()
            if text:
                return text
        except Exception:
            continue
    return None


def write_report(rows, all_rows, learned, warning=None, ai_text_block=None, today=None,
                 layout="top5", channel=None):
    today = today or datetime.now().date()
    arms = clip_arms(layout)
    per = "s per clip" if layout == "top5" else "s clips"
    ordered = sorted(rows, key=score, reverse=True)
    quarter = max(1, len(ordered) // 4) if ordered else 0
    young = [r for r in all_rows if r not in rows]
    total = sum(r["views"] for r in rows)
    parts = [f"# Weekly review{' of ' + channel if channel else ''}, {today:%d %B %Y}", ""]
    if warning:
        parts += [f"> **Limited numbers:** {warning}", ""]
    locked = [r for r in all_rows if r["privacy"] == "private" and not r["scheduled_for"]]
    if locked:
        parts += [f"> **{len(locked)} Short(s) are private on YouTube** although they were "
                  "uploaded as public. YouTube locks uploads from API projects that haven't "
                  "passed the API audit; see docs/AUTOMATION.md.", ""]
    if not rows:
        parts += [f"No Short is {MIN_AGE_DAYS}+ days old yet, so nothing can be judged. "
                  f"{len(all_rows)} Short(s) are still collecting views.", ""]
    else:
        parts += [f"**{len(rows)} Shorts judged** (each over its first 7 days), "
                  f"{_num(total)} views in all, median {_num(statistics.median(r['views'] for r in rows))}.",
                  ""]
        parts += ["## Winners", "", _short_table(ordered[:quarter]), ""]
        if len(ordered) > 1:
            parts += ["## Weakest", "", _short_table(ordered[-quarter:][::-1]), ""]
        facts = findings(rows)
        parts += ["## Why", ""]
        parts += [f"- {f}" for f in facts] or ["- No difference is big enough to trust yet."]
        parts += [""]
        if ai_text_block:
            parts += ["### AI read", "", ai_text_block, ""]
        parts += ["## Where viewers leave", ""]
        drops = retention_by_clip(rows)
        if drops:
            parts += ["| Part (play order) | Shows | Still watching at its end | Lost during it |",
                      "|---:|---:|---:|---:|"]
            parts += [f"| {p} | {label} | {_pct(left)} | {_pct(lost)} |" for p, label, left, lost in drops]
        else:
            parts += ["Retention curves need the analytics permission (see the note above)."]
        parts += ["", "## Hooks", ""]
        quote = lambda group: "; ".join(f"\"{h}\"" for h in (first_hook(r) for r in group) if h) or "-"
        parts += ["Best Shorts open with: " + quote(ordered[:quarter]), "",
                  "Weakest Shorts open with: " + quote(ordered[-quarter:][::-1]), ""]
        parts += ["## Side by side", ""]
        for key, name in (("creator", "By creator"), ("source", "By source"), ("kind", "By title word"),
                          ("clip_seconds", "By clip length (seconds)"),
                          ("length_bucket", "By Short length"), ("trending", "Trending pick"),
                          ("own_channel", "From the creator's own channel"), ("hour", "By publish hour")):
            block = _compare_table(name, compare(rows, key))
            if block:
                parts += [block]
    parts += copyright.report_section(all_rows)
    parts += ["## What changes in the daily run", ""]
    if not learned.get("applied"):
        parts += [f"Nothing yet: changes start once {MIN_JUDGED} Shorts are {MIN_AGE_DAYS}+ days "
                  f"old ({len(rows)} so far). Meanwhile clip lengths take turns "
                  f"({', '.join(str(a) for a in arms)}{per}) so the next review "
                  "can tell which length works.", ""]
    else:
        weights = learned.get("source_weights") or {}
        up = [f"{k.split(':', 1)[-1]} ({v:.1f}x)" for k, v in sorted(weights.items(), key=lambda kv: -kv[1]) if v >= 1.15]
        down = [f"{k.split(':', 1)[-1]} ({v:.1f}x)" for k, v in sorted(weights.items(), key=lambda kv: kv[1]) if v <= 0.85]
        parts += [f"- More Shorts from: {', '.join(up) or 'no change'}",
                  f"- Fewer Shorts from: {', '.join(down) or 'no change'}"]
        best = (learned.get("clip_seconds") or {}).get("best")
        parts += [f"- Clip length: {best}s clips for {EXPLOIT_SHARE:.0%} of Shorts, the rest keep testing"
                  if best else "- Clip length: no clear winner yet, lengths keep taking turns"]
        kinds = learned.get("kinds") or {}
        if kinds.get("best") or kinds.get("worst"):
            parts += [f"- Title words: prefer {', '.join(kinds.get('best') or ['-'])}; "
                      f"avoid {', '.join(kinds.get('worst') or ['-'])}"]
        parts += ["- The caption writer now sees the best and weakest hooks above"]
        parts += [f"- {n}" for n in learned.get("caption_notes") or []]
        parts += [""]
    if young:
        parts += ["## Too new to judge", "", _short_table(sorted(young, key=score, reverse=True)), ""]
    return "\n".join(parts).rstrip() + "\n"


# ------------------------------------------------------------------ run
def run_review(history, *, client=None, log=print, learned_file=None,
               report_dir=REPORT_DIRECTORY, snapshot_dir=None,
               today=None, use_ai=True, channel=None, token_file=None, layout="top5"):
    """Fetch numbers, write the report, update learned.json. Returns the report path.

    `channel` is an extra channel's name (None = the main channel); its own
    sign-in (`token_file`), learned.json and report name are used.
    """
    from ..services import analytics, publishing
    layout = (layout or "top5").lower()
    learned_file = learned_file or learned_path(channel)
    if snapshot_dir is None:
        snapshot_dir = SNAPSHOT_DIRECTORY / channel if channel else SNAPSHOT_DIRECTORY
    today = today or datetime.now(timezone.utc).date()
    cutoff = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).isoformat()
    entries = {}
    for source_id, entry in history.videos.items():
        if entry.get("status") == "uploaded" and str(entry.get("uploaded_at", "")) >= cutoff:
            vid = analytics.video_id(entry.get("youtube_url"))
            if vid:
                entries[vid] = entry
    if client is None:
        extra = {"token_file": token_file} if token_file else {}
        client = analytics.Client(publishing.get_credentials(interactive=False, **extra))
    log(f"Weekly review: reading numbers for {len(entries)} Short(s)")
    stats, warning = analytics.collect(entries, client, today=today, log=log)
    recent = {k: e for k, e in history.videos.items()
              if analytics.video_id(e.get("youtube_url")) in entries}
    for entry in recent.values():
        info = stats.get(analytics.video_id(entry.get("youtube_url"))) or {}
        if info and not info.get("missing"):
            copyright.update_claim(entry, info, today)
    all_rows = build_rows(recent, stats, layout)
    rows = judged(all_rows)
    previous = load_learned(learned_file)
    learned = learn(rows, previous, clip_arms(layout))
    ai_block = ai_read(rows, findings(rows)) if use_ai and len(rows) >= 4 else None
    report = write_report(rows, all_rows, learned, warning, ai_block, today, layout, channel)
    report_dir, snapshot_dir = Path(report_dir), Path(snapshot_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"weekly_review_{today:%Y-%m-%d}{'_' + channel if channel else ''}.md"
    path.write_text(report, encoding="utf-8")
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    (snapshot_dir / f"stats_{today:%Y%m%d}.json").write_text(
        json.dumps(stats, indent=1, default=str), encoding="utf-8")
    learned["report"] = str(path)
    save_learned(learned, learned_file)
    # Keep the latest numbers next to each Short in the history too.
    for source_id, entry in recent.items():
        info = stats.get(analytics.video_id(entry.get("youtube_url"))) or {}
        if info and not info.get("missing"):
            entry["stats"] = {k: v for k, v in info.items() if k != "retention"}
            entry["stats"]["checked"] = today.isoformat()
    history.save()
    log(f"Weekly review written: {path}"
        + (" (daily choices updated)" if learned.get("applied") else " (not enough data to change anything yet)"))
    return path
