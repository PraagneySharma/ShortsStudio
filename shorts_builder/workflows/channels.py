"""Extra YouTube channels on the same Google account, each with its own niche.

The original Top 5 channel keeps its files where they always were
(`automation.json`, `.private/youtube_token.json`, ...). Every extra channel gets:

    channels/<Name>.json                          settings you may edit (optional)
    .private/channels/<Name>/youtube_token.json   its own YouTube sign-in
    .private/channels/<Name>/automation_history.json

A channel only runs once it has been signed in with
`py -3.13 -m shorts_builder daily auth --channel <Name>`.
"""
from __future__ import annotations

import json
import re
from ..config import DATA_ROOT

CHANNEL_DIRECTORY = DATA_ROOT / "channels"
PRIVATE_CHANNELS = DATA_ROOT / ".private" / "channels"

# The niches agreed for each channel. Anything here can be overridden in
# channels/<Name>.json (`daily init --channel <Name>` writes a copy to edit).
PRESETS = {
    "PhilosophicalFreeSpeech": {
        "format": "speech",
        "videos_per_day": 2,
        "publish_interval_minutes": 180,
        "min_video_minutes": 3,
        "max_video_minutes": 240,
        # "name" is the speaker shown on screen. Andrew Tate is left out on
        # purpose: YouTube banned him and reuploads of his content get strikes.
        "sources": [
            {"search": "David Goggins motivational speech", "limit": 12, "name": "David Goggins"},
            {"search": "Jocko Willink discipline", "limit": 10, "name": "Jocko Willink"},
            {"search": "Jordan Peterson lecture responsibility", "limit": 10,
             "name": "Jordan Peterson"},
            {"search": "Alan Watts lecture", "limit": 10, "name": "Alan Watts"},
            {"search": "Eric Thomas motivational speech", "limit": 10, "name": "Eric Thomas"},
            {"search": "Ryan Holiday stoicism", "limit": 8, "name": "Ryan Holiday"},
        ],
        "trending": {"enabled": False},
        "audio": {"mode": "original"},   # the speech is the point; never replace it
        "tags": ["shorts", "motivation", "philosophy", "mindset", "discipline"],
        "description_footer": "#shorts #motivation #mindset",
    },
    "Core_P": {
        "format": "split",
        "animation": "ring_escape",
        "videos_per_day": 2,
        "publish_interval_minutes": 180,
        "sources": [
            {"search": "Kai Cenat funny moments", "limit": 10},
            {"search": "IShowSpeed funny moments", "limit": 10},
            {"search": "Theo Von funniest moments", "limit": 8},
            {"search": "Flagrant podcast funniest moments", "limit": 8},
            {"search": "Impaulsive funniest moments", "limit": 8},
            {"search": "Jynxzi funny moments", "limit": 8},
        ],
        "trending": {"enabled": False},
        "tags": ["shorts", "funny", "satisfying", "funny moments"],
        "description_footer": "#shorts #funny #satisfying",
    },
    "Core_A": {
        "format": "split",
        "animation": "marble_race",
        "videos_per_day": 2,
        "publish_interval_minutes": 180,
        "sources": [
            {"search": "funniest sports bloopers", "limit": 10},
            {"search": "NBA funny moments", "limit": 8},
            {"search": "soccer fails and funny moments", "limit": 8},
            {"search": "Fortnite clutch moments", "limit": 8},
            {"search": "Warzone funny moments", "limit": 8},
            {"search": "Rocket League insane plays", "limit": 8},
        ],
        "trending": {"enabled": False},
        "tags": ["shorts", "sports", "gaming", "fails", "satisfying"],
        "description_footer": "#shorts #sports #gaming #satisfying",
    },
}


def _safe(name):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name or ""):
        raise ValueError("Channel names may use letters, digits, _ . and - only.")
    return name


def config_file(name):
    return CHANNEL_DIRECTORY / f"{_safe(name)}.json"


def private_folder(name):
    return PRIVATE_CHANNELS / _safe(name)


def token_file(name):
    return private_folder(name) / "youtube_token.json"


def history_file(name):
    return private_folder(name) / "automation_history.json"


def known_channels():
    """Built-in channels plus any extra channels/<Name>.json the user added."""
    names = list(PRESETS)
    if CHANNEL_DIRECTORY.is_dir():
        names += sorted(p.stem for p in CHANNEL_DIRECTORY.glob("*.json") if p.stem not in PRESETS)
    return names


def resolve(name):
    """The channel's name as written in PRESETS/channels, matched without case."""
    for known in known_channels():
        if known.lower() == str(name or "").lower():
            return known
    raise ValueError(f"Unknown channel {name!r}. Known: {', '.join(known_channels())}. "
                     f"Add one by creating {CHANNEL_DIRECTORY / (str(name) + '.json')}.")


def load_config(name, defaults):
    """Daily defaults, then the channel's preset, then channels/<Name>.json."""
    config = {**defaults, **PRESETS.get(name, {})}
    path = config_file(name)
    if path.is_file():
        config.update(json.loads(path.read_text(encoding="utf-8")))
    return config


def write_config(name, defaults):
    path = config_file(name)
    if path.exists():
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {**defaults, **PRESETS.get(name, {})}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path, True


def signed_in(name):
    return token_file(name).is_file()


def title_matches(expected, actual):
    """Does the signed-in channel's title look like the channel we meant?"""
    def squash(text):
        return re.sub(r"[^a-z0-9]", "", str(text or "").lower())
    a, b = squash(expected), squash(actual)
    return bool(a and b) and (a in b or b in a)

