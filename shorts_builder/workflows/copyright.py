"""Fewer copyright claims: whose videos to skip, when to swap a clip's sound,
and which uploads were claimed.

YouTube's API has no "this video has a Content ID claim" field. What it does
show is a video that was removed for copyright or is blocked in some or all
countries. Claims that only put ads on a Short are visible in YouTube Studio
alone; `daily claim <link>` records those by hand.
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

DEFAULT_AUDIO = {"mode": "auto", "music_folder": "music"}
AUDIO_MODES = ("auto", "replace", "original")
DEFAULT_BLOCKLIST = {"enabled": True, "skip_claimed_channels": True, "channels": []}

# Leagues, broadcasters, labels and studios whose footage and music is registered
# with Content ID. Matched as whole words, so "NBA" also matches "NBA Highlights".
RIGHTS_HOLDERS = (
    "NBA", "WNBA", "NFL", "MLB", "NHL", "UFC", "WWE", "AEW", "NASCAR", "Formula 1", "MotoGP",
    "UEFA", "Premier League", "LaLiga", "Bundesliga", "Serie A", "Olympics",
    "ESPN", "Sky Sports", "TNT Sports", "beIN Sports", "CBS Sports", "NBC Sports", "FOX Sports",
    "DAZN", "Bleacher Report",
    "Vevo", "Universal Music", "Sony Music", "Warner Music", "Warner Records",
    "Atlantic Records", "Republic Records", "Def Jam", "T-Series",
    "Netflix", "HBO", "Disney", "Marvel Entertainment", "Pixar", "Warner Bros",
    "Universal Pictures", "Paramount", "Sony Pictures", "20th Century Studios", "Lionsgate",
    "A24", "Prime Video", "Hulu", "NBC", "Saturday Night Live", "Comedy Central",
    "Adult Swim", "Cartoon Network", "Nickelodeon", "BBC", "Crunchyroll", "Toei Animation",
)

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".flac"}
QUIET_WORDS_PER_SECOND = 0.5     # fewer words than this: nothing worth keeping is said
MIN_MUSIC_OVERLAP = 1.0          # seconds of captioned music that count as music
BLOCKED_EVERYWHERE = 200         # countries; YouTube lists about 249


# ---------------------------------------------------------------- blocklist
def _words(text):
    return re.sub(r"[^\w]+", " ", str(text or "").lower()).split()


def _contains(words, phrase):
    return any(words[i:i + len(phrase)] == phrase for i in range(len(words) - len(phrase) + 1))


def block_reason(channel, settings=None, claimed=()):
    """Why videos from `channel` are skipped, or None when they may be used."""
    settings = {**DEFAULT_BLOCKLIST, **(settings or {})}
    words = _words(channel)
    if not settings["enabled"] or not words:
        return None
    if settings["skip_claimed_channels"] and words in [_words(c) for c in claimed]:
        return "an earlier Short from this channel was claimed"
    if words[-1].endswith("vevo") or str(channel).strip().endswith(" - Topic"):
        return "music label channel"
    for name in (*RIGHTS_HOLDERS, *settings["channels"]):
        phrase = _words(name)
        if phrase and _contains(words, phrase):
            return f"on the blocklist ({name})"
    return None


def claimed_channels(histories):
    """Source channels of every claimed Short in these {video id: entry} histories."""
    return sorted({e["channel"] for videos in histories for e in videos.values()
                   if e.get("claim") and e.get("channel")})


# -------------------------------------------------------------------- sound
def music_tracks(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXTENSIONS)


def track_credit(track):
    """Attribution line from a text file next to the track (Song.mp3 -> Song.txt)."""
    note = Path(track).with_suffix(".txt")
    return " ".join(note.read_text(encoding="utf-8-sig").split()) if note.is_file() else ""


def should_swap(moment, music_spans, mode="auto"):
    """Replace this clip's sound? In auto: when it has music, or nobody is talking."""
    if mode != "auto":
        return mode == "replace"
    overlap = sum(max(0.0, min(moment.end, b) - max(moment.start, a)) for a, b in music_spans)
    if overlap >= MIN_MUSIC_OVERLAP:
        return True
    return len(moment.local_words()) / max(1.0, moment.duration) < QUIET_WORDS_PER_SECOND


def choose_audio(project, settings, root, rng=None, log=print):
    """Give clips that need it a royalty-free track. Returns "original", "music" or "mixed".

    One track is used for the whole Short. With no tracks in the music folder
    every clip keeps its own sound, and the log says so.
    """
    settings = {**DEFAULT_AUDIO, **(settings or {})}
    mode = str(settings["mode"]).lower()
    if mode not in AUDIO_MODES:
        raise ValueError(f"Unknown audio mode {mode!r}; use {', '.join(AUDIO_MODES)}.")
    spans = getattr(project, "music_spans", None) or []
    swap = [m for m in project.selected if should_swap(m, spans, mode)]
    if not swap:
        return "original"
    folder = Path(root) / settings["music_folder"]
    tracks = music_tracks(folder)
    if not tracks:
        log(f"{len(swap)} clip(s) should get royalty-free music, but {folder} has no tracks; "
            "keeping the original sound")
        return "original"
    track = (rng or random).choice(tracks)
    for moment in swap:
        moment.music = track
    project.music_credit = track_credit(track)
    log(f"Royalty-free music ({track.name}) on {len(swap)} of {len(project.selected)} clip(s)")
    return "music" if len(swap) == len(project.selected) else "mixed"


# ------------------------------------------------------------------- claims
def restriction(info):
    """What YouTube's API shows about a copyright problem, or None."""
    if info.get("rejection") in ("copyright", "claim"):
        return "removed for copyright"
    allowed, blocked = info.get("allowed_in"), info.get("blocked_in") or []
    if allowed == [] or len(blocked) >= BLOCKED_EVERYWHERE:
        return "blocked worldwide"
    if allowed:
        return f"viewable in only {len(allowed)} countries"
    if blocked:
        return f"blocked in {len(blocked)} countries"
    return None


def update_claim(entry, info, today):
    """Record or clear what the API shows. Claims reported by hand are kept."""
    found = restriction(info)
    if found:
        entry["claim"] = {"state": found, "by": "api", "checked": today.isoformat()}
    elif (entry.get("claim") or {}).get("by") == "api":
        del entry["claim"]


def report_claims(files, links, clear=False):
    """Mark (or clear) our uploads as claimed in these history files. Returns links not found."""
    from ..services.analytics import video_id
    from .daily import History
    wanted = {video_id(link): link for link in links}
    for path in files:
        if not Path(path).is_file():
            continue
        history = History(path)
        hits = [e for e in history.videos.values() if video_id(e.get("youtube_url")) in wanted]
        for entry in hits:
            wanted.pop(video_id(entry["youtube_url"]), None)
            if clear:
                entry.pop("claim", None)
            else:
                entry["claim"] = {"state": "claimed", "by": "you"}
        if hits:
            history.save()
    return list(wanted.values())


def load_histories(files):
    found = []
    for path in files:
        try:
            found.append(json.loads(Path(path).read_text(encoding="utf-8")).get("videos", {}))
        except (OSError, ValueError):
            continue
    return found


def report_section(rows):
    """The weekly review's copyright part, as Markdown lines."""
    claimed = [r for r in rows if r.get("claim")]
    lines = ["## Copyright", ""]
    if claimed:
        lines += [f"**{len(claimed)} of {len(rows)} Shorts have a copyright problem.** Their "
                  "source channels are skipped from now on, unless that is turned off.", "",
                  "| Short | Problem | Clips from | Sound | Length |", "|---|---|---|---|---:|"]
        for r in claimed:
            length = f"{r['length']:.0f}s" if r["length"] else "-"
            lines.append(f"| [{r['title'] or r['id']}]({r['url']}) | {r['claim']} | "
                         f"{r['source_channel'] or '-'} | {r.get('audio') or 'original'} | {length} |")
        lines.append("")
        for name, test in (("With royalty-free music on every clip", lambda r: r.get("audio") == "music"),
                           ("With music on some clips", lambda r: r.get("audio") == "mixed"),
                           ("With original sound", lambda r: r.get("audio") in (None, "original"))):
            group = [r for r in rows if test(r)]
            if group:
                lines.append(f"- {name}: {sum(1 for r in group if r.get('claim'))} of "
                             f"{len(group)} claimed")
        if any((r["length"] or 0) > 60 for r in claimed):
            lines.append("- YouTube blocks any Short over 60 seconds worldwide while it has an "
                         "active claim, so the longer ones lose all their views.")
        lines.append("")
    else:
        lines += ["No Short is removed or blocked for copyright, as far as YouTube's API shows.", ""]
    lines += ["The API can't see claims that only put ads on a Short. Check YouTube Studio > "
              "Content > filter by Copyright, and record them with "
              "`py -3.13 -m shorts_builder daily claim <link>`.", ""]
    return lines
