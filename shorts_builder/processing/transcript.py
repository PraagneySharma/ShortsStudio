"""Timestamped offline speech transcription and local cache for Smart Detection.

No footage or transcript is sent to a cloud service by this module.
Whisper models may be downloaded on the first invocation.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from ..config import DATA_ROOT

CACHE_VERSION = 2
STOPWORDS = frozenset(
    "a an and are as at be been but by can could did do does for from had has "
    "have he her hers him his how i if in into is it its just like me my no not "
    "of on or our out she so some that the their them there these they this "
    "those to up us was we were what when where which who why will with would "
    "you your yeah yes okay right really oh um uh yeah".split()
)


def _cache_path(source, model, root=None):
    path = Path(source).resolve()
    state = path.stat()
    fingerprint = f"{path}|{state.st_size}|{state.st_mtime_ns}|{model}|{CACHE_VERSION}"
    digest = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
    return Path(root or DATA_ROOT) / ".analysis_cache" / (digest + ".json")


def transcribe_video(source, model="base", progress=None, cache_root=None):
    """Return {words, language} with word-level timestamps.

    Caches transcript locally against file modification time, so reviews do not
    transcribe the same source repeatedly. The cache never includes the source
    video's full path or credentials.
    """
    report = progress or (lambda message: None)
    key = _cache_path(source, model, cache_root)
    if key.exists():
        try:
            data = json.loads(key.read_text(encoding="utf-8"))
            if data.get("version") == CACHE_VERSION and isinstance(data.get("words"), list):
                report(f"Loaded cached speech transcript ({len(data['words'])} words).")
                return data
        except (OSError, ValueError, TypeError):
            pass
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "Smart Detection requires faster-whisper. Install with "
            "py -3.13 -m pip install faster-whisper."
        ) from exc

    report(f"Transcribing speech locally ({model} Whisper model)...")
    whisper = WhisperModel(model, device="cpu", compute_type="int8",
                           cpu_threads=max(1, min(8, os.cpu_count() or 4)))
    segments, info = whisper.transcribe(
        str(source), beam_size=3, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False,
    )
    words = []
    for segment in segments:
        for word in (segment.words or []):
            if word.start is not None and word.end is not None:
                words.append({"start": round(float(word.start), 3),
                              "end": round(float(word.end), 3),
                              "text": str(word.word).strip()})
    data = {"version": CACHE_VERSION,
            "language": getattr(info, "language", "unknown"),
            "words": words}
    key.parent.mkdir(parents=True, exist_ok=True)
    temp = key.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temp.replace(key)
    except OSError:
        temp.unlink(missing_ok=True)
    report(f"Transcribed {len(words)} words (local cache).")
    return data


def words_in_range(words, start, end):
    return [w for w in words if float(w["end"]) > start and float(w["start"]) < end]


def phrase(words, start, end, limit=450):
    return " ".join(w["text"] for w in words_in_range(words, start, end))[:limit]


def _vocabulary(items):
    tokens = re.findall(r"[a-zA-Z0-9']+", " ".join(w["text"] for w in items).lower())
    return {token for token in tokens if len(token) >= 3 and token not in STOPWORDS}


def speech_context(words, second, window=13.0):
    """Topic change, word-level cut safety and a likely completed sentence.

    Topic shift is lexical rather than a true language-model judgement; it is
    never treated as a calibrated probability.
    """
    before = words_in_range(words, second-window, second-0.35)
    after = words_in_range(words, second+0.35, second+window)
    before_vocab, after_vocab = _vocabulary(before), _vocabulary(after)
    informative = len(before_vocab) >= 3 and len(after_vocab) >= 3
    overlap = (len(before_vocab & after_vocab) /
               max(1, len(before_vocab | after_vocab))) if informative else 0.0
    crossing = any(w["start"] < second < w["end"] for w in words)
    previous = next((w for w in reversed(words) if w["end"] <= second), None)
    upcoming = next((w for w in words if w["start"] >= second), None)
    gap = max(0.0, float(upcoming["start"]) - float(previous["end"])) if (
        previous and upcoming) else 0.0
    complete_sentence = bool(previous and
                             previous["text"].rstrip().endswith((".", "!", "?")) and
                             (gap >= .3))
    # Segments with no transcript on one side must not be labelled "topic change".
    return {
        "topic_shift": max(0.0, min(1.0, 1.0-overlap)) if informative else None,
        "crossing": crossing,
        "unfinished": bool(previous and upcoming and gap < .9 and
                           not previous["text"].rstrip().endswith((".", "!", "?"))),
        "sentence_end": complete_sentence,
        "speech_gap": gap,
        "left": phrase(words, second-window, second-0.25),
        "right": phrase(words, second+0.25, second+window),
    }


def speech_gap_candidates(words, minimum_gap=.65):
    """Propose speech breaks even when the video contains no visual transition."""
    suggestions = []
    for left, right in zip(words, words[1:]):
        gap = float(right["start"]) - float(left["end"])
        if gap >= minimum_gap:
            suggestions.append(round((left["end"] + right["start"])/2, 3))
    return suggestions
