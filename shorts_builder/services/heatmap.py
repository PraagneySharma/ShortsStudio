"""Pick a video's "most replayed" moments from YouTube's heatmap, download only
those sections and get a timed transcript from YouTube's own captions.

Nothing here uploads anything. Only public metadata, caption tracks and the
selected time ranges of the video are fetched.
"""
from __future__ import annotations

import copy
import json
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ..models import Moment, Progress
from ..rendering.profanity import BLEEP
from .discovery import (VideoDownloadError, _DownloadLogger, _error_message,
                        _js_runtime_options, _check_youtube_url)

MAX_CLIP_SECONDS = 29.0      # every clip stays under 30 seconds
TARGET_CLIP_SECONDS = 24.0
MIN_CLIP_SECONDS = 12.0
MIN_SCENE_SECONDS = 8.0      # shortest clip kept after trimming at a scene cut
DOWNLOAD_PADDING = 3.0       # extra seconds either side so cuts can snap to speech
VIDEO_FORMAT = ("bv*[height<=1080][ext=mp4]+ba[ext=m4a]/"
                "b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b")


class NoHeatmapError(VideoDownloadError):
    """YouTube publishes no "most replayed" data for this video."""


# ---------------------------------------------------------------- metadata
def fetch_info(url, progress=None):
    """Return yt-dlp's metadata for a video, including `heatmap` when YouTube has it."""
    import yt_dlp
    _check_youtube_url(url)
    if progress:
        progress(Progress(0.02, "Reading video details and replay heatmap"))
    options = {"quiet": True, "no_warnings": True, "skip_download": True,
               "noplaylist": True, "format": VIDEO_FORMAT, "socket_timeout": 20,
               "logger": _DownloadLogger(progress), **_js_runtime_options()}
    try:
        with yt_dlp.YoutubeDL(options) as dl:
            info = dl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        raise VideoDownloadError(_error_message(exc)) from exc
    if not info:
        raise VideoDownloadError("YouTube returned no video metadata.")
    return info


def heatmap_of(info):
    """Clean (start, end, value) buckets, or [] when the video has no heatmap."""
    buckets = []
    for item in info.get("heatmap") or []:
        try:
            a, b, v = float(item["start_time"]), float(item["end_time"]), float(item["value"])
        except (KeyError, TypeError, ValueError):
            continue
        if b > a and math.isfinite(v):
            buckets.append((a, b, max(0.0, v)))
    return sorted(buckets)


# ---------------------------------------------------------------- picking
def _mean_heat(buckets, start, end):
    total = 0.0
    for a, b, v in buckets:
        overlap = min(b, end) - max(a, start)
        if overlap > 0:
            total += overlap * v
    return total / max(1e-6, end - start)


def pick_moments(buckets, duration, count=5, length=TARGET_CLIP_SECONDS,
                 gap=1.0, skip_intro=None):
    """Greedy non-overlapping windows with the highest average replay heat.

    Returns Moments ordered by heat with rank 1 = most replayed. The first few
    percent of a video is skipped because everyone sees the opening, which
    inflates its heat without it being a replayed moment.
    """
    if not buckets:
        return []
    duration = float(duration or buckets[-1][1])
    if skip_intro is None:
        skip_intro = min(30.0, 0.03 * duration)
    for window in (length, 18.0, MIN_CLIP_SECONDS):
        window = min(window, duration)
        starts, s = [], skip_intro
        while s + window <= duration + 1e-6:
            starts.append(s)
            s += 0.5
        scored = sorted(((_mean_heat(buckets, s, s + window), s) for s in starts),
                        reverse=True)
        chosen = []
        for heat, s in scored:
            e = s + window
            if all(e + gap <= m.start or s >= m.end + gap for m in chosen):
                chosen.append(Moment(round(s, 3), round(e, 3), round(heat, 4)))
                if len(chosen) == count:
                    break
        if len(chosen) >= min(count, 5):
            break
    chosen.sort(key=lambda m: -m.heat)
    for rank, moment in enumerate(chosen, start=1):
        moment.rank = rank
    return chosen


def snap_to_speech(moment, words, duration, max_len=MAX_CLIP_SECONDS,
                   min_len=MIN_CLIP_SECONDS, reach=3.0):
    """Move a moment's edges to pauses or sentence ends so nobody is cut mid-word."""
    if not words:
        moment.end = min(moment.end, moment.start + max_len)
        return moment

    def pauses(lo, hi, strict=True):
        points = []
        for left, right in zip(words, words[1:]):
            gap = right["start"] - left["end"]
            mid = (left["end"] + right["start"]) / 2
            if lo <= mid <= hi:
                ends_sentence = left["text"].rstrip().endswith((".", "!", "?"))
                if not strict or gap >= 0.35 or ends_sentence:
                    points.append((mid, gap + (0.6 if ends_sentence else 0.0)))
        return points

    def inside_word(t):
        return any(w["start"] < t < w["end"] for w in words)

    def best(options, target):
        return max(options, key=lambda p: p[1] - abs(p[0] - target) / reach * 0.5)[0]

    lo, hi = max(0.0, moment.start - reach), moment.start + reach
    options = pauses(lo, hi)
    if not options and inside_word(moment.start):
        # No real pause nearby: at least start between two words, not mid-word.
        options = pauses(lo, hi, strict=False)
    if options:
        # Prefer strong pauses, then closeness to the heat window's start.
        moment.start = best(options, moment.start)
    lo = max(moment.start + min_len, moment.end - reach)
    hi = min(duration, moment.end + reach, moment.start + max_len)
    options = pauses(lo, hi) if hi > lo else []
    if options:
        moment.end = best(options, moment.end)
    moment.end = min(max(moment.end, moment.start + min_len), moment.start + max_len, duration)
    if not options and hi > lo and inside_word(moment.end):
        loose = pauses(lo, hi, strict=False)
        if loose:
            moment.end = best(loose, moment.end)
    moment.start, moment.end = round(moment.start, 3), round(moment.end, 3)
    return moment


def resolve_overlaps(moments):
    """Snapping can push neighbouring clips into each other: share one cut instead.

    The later clip keeps its snapped start (a pause) and the earlier clip ends
    there, or just before the word that crosses it in its own transcript (each
    clip may have its own Whisper timings, which differ slightly).
    """
    ordered = sorted(moments, key=lambda m: m.start)
    for a, b in zip(ordered, ordered[1:]):
        if a.end > b.start:
            a.end = b.start
            crossing = [w for w in a.words if w["start"] < a.end < w["end"]]
            if crossing and crossing[0]["start"] > a.start:
                a.end = round(crossing[0]["start"], 3)
    return moments


def trim_to_scene(moment, cuts, buckets=(), file_end=None, min_len=MIN_SCENE_SECONDS):
    """Keep one continuous scene: the part of the clip between hard cuts.

    `cuts` are scene cuts in original-video seconds (see processing.scene_cuts).
    The piece with the most replay heat wins (its length when there is no
    heatmap). A short piece at the window's edge grows into the rest of its
    scene, up to MIN_CLIP_SECONDS. Edges move off any word the cut splits. Sets `moment.scene` to
    the scene's bounds so later re-snapping can't cross the cut again, and
    returns False when no piece is at least `min_len` long (the moment is
    left unchanged then).
    """
    lo = moment.file_offset if moment.file else 0.0
    hi = file_end if file_end is not None else float("inf")
    inner = sorted(c for c in cuts if moment.start < c < moment.end)
    before = [c for c in cuts if c <= moment.start]
    after = [c for c in cuts if c >= moment.end]
    scene_lo = max([lo] + before)
    scene_hi = min([hi] + after)
    if not inner:
        moment.scene = (scene_lo, scene_hi)
        return True
    edges = [moment.start] + inner + [moment.end]
    pieces = []
    for a, b in zip(edges, edges[1:]):
        # Step off any word the cut runs through: it belongs to the other scene.
        start, end = a, b
        if a in inner:
            start = max([a] + [w["end"] for w in moment.words if w["start"] < a < w["end"]])
        if b in inner:
            end = min([b] + [w["start"] for w in moment.words if w["start"] < b < w["end"]])
        # A short piece at the window's edge may continue past it (the
        # download has padding): take more of the same scene to reach a
        # normal clip length.
        need = MIN_CLIP_SECONDS - (end - start)
        if need > 0 and a == edges[0]:
            start = _word_edge(moment.words, max(scene_lo, start - need), scene_lo, start)
        need = MIN_CLIP_SECONDS - (end - start)
        if need > 0 and b == edges[-1]:
            end = _word_edge(moment.words, min(scene_hi, end + need), end, scene_hi)
        if end - start < min_len:
            continue
        weight = (_mean_heat(buckets, start, end) if buckets else 1.0) * (end - start)
        pieces.append((weight, start, end, a, b))
    if not pieces:
        return False
    _, start, end, a, b = max(pieces)
    moment.start, moment.end = round(start, 3), round(end, 3)
    moment.scene = (scene_lo if a == edges[0] else a, scene_hi if b == edges[-1] else b)
    if buckets:
        moment.heat = round(_mean_heat(buckets, moment.start, moment.end), 4)
    return True


def _word_edge(words, t, lo, hi):
    """`t`, or the nearest word boundary in [lo, hi] when `t` falls inside a word."""
    for w in words:
        if w["start"] < t < w["end"]:
            options = [x for x in (w["start"], w["end"]) if lo <= x <= hi]
            return min(options, key=lambda x: abs(x - t)) if options else t
    return t


def keep_in_scene(moment):
    """Pull the edges back inside `moment.scene` after a re-snap."""
    if moment.scene:
        a, b = moment.scene
        moment.start = round(max(moment.start, a), 3)
        moment.end = round(min(moment.end, b), 3)
    return moment


# ---------------------------------------------------------------- transcript
def _caption_track(info):
    """The best json3 caption URL: manual English, then English auto captions."""
    lang = (info.get("language") or "en").split("-")[0]
    sources = [(info.get("subtitles") or {}, False),
               (info.get("automatic_captions") or {}, True)]
    preferred = [f"{lang}-orig", lang, "en-orig", "en", "en-US", "en-GB"]
    for tracks, automatic in sources:
        keys = [k for k in preferred if k in tracks] + sorted(
            k for k in tracks if k.startswith("en") and k not in preferred)
        for key in keys:
            for fmt in tracks.get(key) or []:
                if fmt.get("ext") == "json3" and fmt.get("url"):
                    return fmt["url"], automatic
    return None, False


# Speaker-change markers (">>") and sound tags ("[Music]", "[Applause]") are not speech.
_NON_SPEECH = re.compile(r">>|\[[^\]]*\]")
_BLEEPED = re.compile(r"\[\s*_+\s*\]")


def parse_json3(data):
    """Word timings from YouTube's json3 caption format (seconds)."""
    events = json.loads(data).get("events") or []
    words = []
    for event in events:
        segs = event.get("segs") or []
        start = float(event.get("tStartMs", 0)) / 1000
        span = float(event.get("dDurationMs", 0)) / 1000
        pieces = []
        for seg in segs:
            # "[ __ ]" is a swear YouTube bleeped: keep it as one word to mute.
            text = _BLEEPED.sub(f" {BLEEP} ", seg.get("utf8") or "")
            text = _NON_SPEECH.sub(" ", text)
            # Drop leftovers with no letters or digits (">>", "-", "♪").
            tokens = [t for t in text.split() if t == BLEEP or re.search(r"\w", t)]
            if not tokens:
                continue
            offset = float(seg.get("tOffsetMs", 0)) / 1000
            for i, token in enumerate(tokens):
                pieces.append([start + offset, token, len(tokens), i])
        if not pieces:
            continue
        # Manual captions are one segment per line: spread its words evenly.
        if len(segs) == 1 or all(p[0] == pieces[0][0] for p in pieces):
            step = span / max(1, len(pieces)) if span else 0.3
            for i, piece in enumerate(pieces):
                piece[0] = start + i * step
        for i, (t, token, _, _) in enumerate(pieces):
            nxt = pieces[i + 1][0] if i + 1 < len(pieces) else start + (span or 0.6)
            words.append({"start": round(t, 3),
                          "end": round(max(t + 0.08, min(nxt, t + 1.2)), 3),
                          "text": token})
    words.sort(key=lambda w: w["start"])
    return words


_MUSIC_TAG = re.compile(r"\[[^\]]*m[uú][sz][^\]]*\]|[♪♫]", re.IGNORECASE)


def parse_music(data):
    """(start, end) seconds that YouTube's captions mark as music."""
    spans = []
    for event in json.loads(data).get("events") or []:
        if any(_MUSIC_TAG.search(seg.get("utf8") or "") for seg in event.get("segs") or []):
            start = float(event.get("tStartMs", 0)) / 1000
            spans.append((start, start + float(event.get("dDurationMs", 0)) / 1000))
    return spans


def fetch_transcript(info, progress=None):
    """Return (words, source) from YouTube captions, or ([], None) when none exist.

    Stretches the captions mark as music are left in `info["music_spans"]`."""
    url, automatic = _caption_track(info)
    if not url:
        return [], None
    import yt_dlp
    if progress:
        progress(Progress(0.06, "Reading YouTube captions"))
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True,
                               "socket_timeout": 20}) as dl:
            data = dl.urlopen(url).read().decode("utf-8", "replace")
        words = parse_json3(data)
        info["music_spans"] = parse_music(data)
    except Exception:
        return [], None
    return words, ("YouTube auto captions" if automatic else "YouTube captions")


# ---------------------------------------------------------------- download
def _bytes_per_second(info):
    formats = info.get("requested_formats") or [info]
    kbps = sum(float(f.get("tbr") or 0) for f in formats)
    return kbps * 125 if kbps > 0 else 450_000


def download_sections(info, moments, folder, progress=None, workers=4,
                      padding=DOWNLOAD_PADDING):
    """Download only the selected time ranges (plus padding) in parallel.

    Sets `moment.file` and `moment.file_offset`. Progress is estimated from the
    bytes written against the stream bitrate, so the bar moves while
    FFmpeg works rather than jumping once per clip.
    """
    import yt_dlp
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    duration = float(info.get("duration") or max(m.end for m in moments) + padding)
    video_id = info.get("id") or "video"
    rate = _bytes_per_second(info)
    ranges = [(max(0.0, m.start - padding), min(duration, m.end + padding)) for m in moments]
    expected = sum((b - a) * rate for a, b in ranges) or 1.0
    finished = {}
    done = threading.Event()
    lock = threading.Lock()

    def report(text=None):
        if not progress:
            return
        written = 0
        for path in folder.glob(f"{video_id}_sec*"):
            try:
                written += path.stat().st_size
            except OSError:
                pass
        with lock:
            count = len(finished)
        fraction = min(0.99 if count < len(ranges) else 1.0, written / expected)
        fraction = max(fraction, count / len(ranges))
        progress(Progress(fraction, text or f"Downloading top moments ({count}/{len(ranges)} done)"))

    def monitor():
        while not done.wait(0.5):
            report()

    def fetch(index, start, end):
        stem = f"{video_id}_sec{index}_{int(start)}"
        existing = [p for p in folder.glob(stem + ".*") if p.suffix in {".mp4", ".mkv", ".webm"}]
        if existing:
            return index, existing[0]
        options = {
            "outtmpl": str(folder / (stem + ".%(ext)s")),
            "format": VIDEO_FORMAT, "merge_output_format": "mp4",
            "download_ranges": lambda *_: [{"start_time": start, "end_time": end}],
            "noplaylist": True, "quiet": True, "no_warnings": True,
            "overwrites": False, "socket_timeout": 20, "retries": 3,
            "fragment_retries": 3, "logger": _DownloadLogger(None),
            **_js_runtime_options(),
        }
        try:
            with yt_dlp.YoutubeDL(options) as dl:
                dl.process_ie_result(copy.deepcopy(info), download=True)
        except yt_dlp.utils.DownloadError as exc:
            raise VideoDownloadError(_error_message(exc)) from exc
        found = sorted((p for p in folder.glob(stem + ".*")
                        if p.suffix in {".mp4", ".mkv", ".webm"}),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        if not found:
            raise VideoDownloadError("A section finished downloading but no file was found.")
        return index, found[0]

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(ranges)))) as pool:
            jobs = [pool.submit(fetch, i, a, b) for i, (a, b) in enumerate(ranges)]
            for job in as_completed(jobs):
                index, path = job.result()
                with lock:
                    finished[index] = path
                report()
    finally:
        done.set()
    for index, moment in enumerate(moments):
        moment.file = finished[index]
        moment.file_offset = ranges[index][0]
    report("Downloaded only the top moments")
    return moments

