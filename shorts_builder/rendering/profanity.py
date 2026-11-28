"""Profanity list shared by the renderers (same words as the original compiler)."""
import unicodedata

_ROOTS = {
    "ass", "fuck", "bitch", "hoe", "slut", "whore", "nigger", "nigga", "shit",
    "boob", "butt", "cock", "coon", "cum", "pussy", "faggot", "retard",
    "meth", "weed", "coke", "penis", "vagina", "tit", "rape", "slave",
    "gay", "sex",
}
_SUFFIXES = ("s", "es", "ed", "ing", "ings", "er", "ers")
_COMPOUNDS = {
    "bullshit", "shithead", "shitheads", "shitty",
    "motherfucker", "motherfuckers", "motherfucking",
    "asshole", "assholes", "dumbass", "dumbasses", "jackass", "jackasses",
    "badass", "badasses", "asshat", "asshats", "asswipe", "asswipes", "bitchass",
}
PROFANITY = {r + s for r in _ROOTS for s in ("",) + _SUFFIXES} | _COMPOUNDS
# Stands in for a word YouTube already bleeped in its captions ("[ __ ]").
BLEEP = "****"


def normalize(token):
    token = unicodedata.normalize("NFKD", (token or "").lower())
    return "".join(c for c in token if c.isalnum() and not unicodedata.combining(c))


def is_profane(token):
    return (token or "").strip() == BLEEP or normalize(token) in PROFANITY


def censor(token):
    if is_profane(token) and len(token) > 2:
        mid = len(token) // 2
        return token[:mid] + "*" + token[mid + 1:]
    return token


def mute_intervals(words, pad_before=0.12, pad_after=0.08):
    """Merged (start, end) spans of profane words.

    Word timings from captions or Whisper are often ~0.1 s late on the onset,
    so each span is padded a little; otherwise the start of the word is heard.
    """
    spans = sorted((max(0.0, w["start"] - pad_before), w["end"] + pad_after)
                   for w in words if is_profane(w["text"]))
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 1e-3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged
