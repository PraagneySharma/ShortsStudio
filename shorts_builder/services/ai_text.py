"""Short title and per-clip hook captions written by a text model on OpenRouter.

The title is always "Top 5 <creator> <KIND> Moments"; the model only picks
the creator's name (checked against the video title and channel) and the
one-word kind. Hook lines go on the clips. Sends only the video title, the
channel name and the five short transcripts (text, no video,
no file paths). Without a key, simple local captions are used so the user
can still edit them before rendering.
"""
from __future__ import annotations

import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
MODELS_ENDPOINT = "https://openrouter.ai/api/v1/models"
# Tried in order among the free models currently listed; any :free model works.
PREFERRED_FREE = ("llama-3.3-70b", "deepseek", "qwen3", "gemini", "gemma", "gpt-oss",
                  "mistral-small", "llama")
CAPTION_MAX_CHARS = 30
KIND_MAX_CHARS = 14
DEFAULT_KIND = "FUNNIEST"

SYSTEM = (
    "You write on-screen text for YouTube Shorts ranking compilations. "
    "You get a video's title, its channel name and five clips ranked by how "
    "often viewers replayed them (rank 1 = most replayed), each with its "
    "transcript. The Short's title is always 'Top 5 <creator> <kind> Moments'.\n"
    "1. creator: the name of the person or channel the clips are about, "
    "exactly as written in the video title or the channel name (a clip or fan "
    "channel is not the creator when the title names someone else; prefer the "
    "person named in the video title over a compilation channel's name).\n"
    "2. kind: one word that fits these clips, e.g. FUNNIEST, CRAZIEST, WILDEST, "
    "SCARIEST, SMARTEST, CRINGIEST. Use FUNNIEST when unsure.\n"
    f"3. captions: one per clip, at most {CAPTION_MAX_CHARS} characters, shown "
    "next to its rank number. Each is a hook about that specific clip that "
    "creates curiosity without spoiling the punchline. Frame them around stakes, "
    "absolutes or secrets, with the one most important word in ALL CAPS and the "
    "rest in Title Case (e.g. 'He NEVER Saw This Coming', 'Was He WRONG Here?', "
    "'Nobody Expected THIS'). Make rank 1 the strongest.\n"
    "Base everything on what is actually said. No emojis, hashtags, quotes, "
    "slurs or made-up facts. Reply with JSON only: "
    '{"creator": "...", "kind": "FUNNIEST", '
    '"captions": ["rank 1", "rank 2", "rank 3", "rank 4", "rank 5"]}'
)


def make_title(creator, kind=DEFAULT_KIND):
    """'Top 5 <creator> <KIND> Moments'; the ALL CAPS word is drawn in yellow."""
    creator = re.sub(r"\s+", " ", str(creator or "")).strip()
    kind = (kind or DEFAULT_KIND).upper()
    return f"Top 5 {creator} {kind} Moments" if creator else f"Top 5 {kind} Moments"


def api_key(explicit=None):
    return (explicit or os.environ.get("OPENROUTER_API_KEY") or "").strip()


def _post(payload, key, timeout=60, request_fn=None):
    request = Request(ENDPOINT, data=json.dumps(payload).encode("utf-8"), method="POST",
                      headers={"Authorization": "Bearer " + key,
                               "Content-Type": "application/json",
                               "X-Title": "Shorts Studio"})
    if request_fn:
        return json.loads(request_fn(request))
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def free_models(request_fn=None, timeout=20):
    """IDs of currently listed free text models, best guesses first."""
    try:
        if request_fn:
            data = json.loads(request_fn(Request(MODELS_ENDPOINT)))
        else:
            with urlopen(Request(MODELS_ENDPOINT), timeout=timeout) as response:
                data = json.loads(response.read())
    except Exception:
        return []
    ids = []
    for model in data.get("data", []):
        mid = str(model.get("id", ""))
        arch = model.get("architecture") or {}
        outputs = arch.get("output_modalities") or ["text"]
        if mid.endswith(":free") and "text" in outputs:
            ids.append(mid)

    def rank(mid):
        for i, word in enumerate(PREFERRED_FREE):
            if word in mid:
                return i
        return len(PREFERRED_FREE)
    return sorted(ids, key=rank)


def _clean(text, limit):
    text = re.sub(r"[^\w\s'?!.,&%$#-]", "", str(text or ""), flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text).strip().strip("\"'")
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",.-") or text[:limit]
    return text


def _squash(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _creator(answer, video_title, channel):
    """The model's creator name, only when it really is in the title or channel name."""
    name = _clean(answer, 40)
    if name and _squash(name) and (_squash(name) in _squash(video_title)
                                   or _squash(name) in _squash(channel)):
        return name
    return fallback_creator(video_title, channel)


def _kind(answer):
    word = re.sub(r"[^A-Za-z ]", "", str(answer or "")).strip().upper()
    if not word or len(word) > KIND_MAX_CHARS or len(word.split()) > 2:
        return DEFAULT_KIND
    return word


def _parse(content, count, video_title="", channel=""):
    text = str(content).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    data = json.loads(match.group(0) if match else text)
    captions = [_clean(c, CAPTION_MAX_CHARS) for c in (data.get("captions") or [])][:count]
    if len(captions) < count or not all(captions):
        raise ValueError("The model's answer was missing a caption.")
    title = make_title(_creator(data.get("creator"), video_title, channel),
                       _kind(data.get("kind")))
    return title, captions


FALLBACK_CAPTIONS = ("He NEVER Saw This Coming", "Was He WRONG Here?", "Nobody Expected THIS",
                     "Who's RIGHT Here?", "This Got Out Of HAND", "Did He MEAN It?",
                     "Everyone MISSED This", "Would YOU Do This?")


def fallback_creator(video_title, channel=""):
    """The channel name, or the first words of the video title without one."""
    name = _clean(channel, 40)
    if name:
        return name
    words = re.sub(r"[^\w\s']", " ", video_title or "").split()
    return " ".join(words[:2])


def fallback_text(video_title, moments, channel=""):
    """Local title and captions when no model is available; the user can edit them."""
    title = make_title(fallback_creator(video_title, channel))
    captions = [FALLBACK_CAPTIONS[i % len(FALLBACK_CAPTIONS)] for i in range(len(moments))]
    return title, captions


def write_hooks(video_title, moments, *, channel="", key=None, model=None, progress=None,
                request_fn=None, guidance=""):
    """Return (title, captions, model_used). Falls back to local text on failure.

    The title is 'Top 5 <creator> <KIND> Moments'; captions are per-clip hooks.
    """
    key = api_key(key)
    if not key:
        title, captions = fallback_text(video_title, moments, channel)
        return title, captions, None
    clips = "\n\n".join(f"Rank {m.rank} ({m.duration:.0f}s): {m.text(900) or '[no speech]'}"
                        for m in moments)
    # Many free models reason before answering and count that against
    # max_tokens; a small budget ends in an empty answer (finish: length).
    payload = {"temperature": 0.8, "max_tokens": 4000,
               "reasoning": {"effort": "low", "exclude": True},
               "messages": [{"role": "system", "content": SYSTEM},
                            {"role": "user", "content":
                             f"Video title: {video_title}\nChannel: {channel or 'unknown'}\n\n{clips}\n\n"
                             + (f"What we learned from this channel's own numbers:\n{guidance}\n\n"
                                if guidance else "")
                             + f"Return exactly {len(moments)} captions in rank order."}]}
    chosen = model or os.environ.get("SHORTS_TEXT_MODEL", "").strip()
    candidates = [chosen] if chosen else []
    candidates += [m for m in free_models(request_fn)[:4] if m not in candidates]
    errors = []
    for name in candidates:
        if progress:
            progress(f"Writing captions with {name}")
        try:
            response = _post({**payload, "model": name}, key, request_fn=request_fn)
            choice = response["choices"][0]
            content = choice["message"].get("content") or ""
            if not content.strip():
                errors.append(f"{name}: empty answer ({choice.get('finish_reason') or 'no reason'})")
                continue
            title, captions = _parse(content, len(moments), video_title, channel)
            return title, captions, name
        except HTTPError as exc:
            errors.append(f"{name}: HTTP {exc.code}")
            if exc.code in (401, 402):
                break
        except Exception as exc:  # keep keys and payloads out of the UI
            errors.append(f"{name}: {type(exc).__name__}")
    title, captions = fallback_text(video_title, moments, channel)
    if progress:
        progress("AI captions unavailable (" + "; ".join(errors[-4:]) +
                 "). Using simple captions you can edit.")
    return title, captions, None


# ------------------------------------------------ one-clip Shorts (speech, split screen)
SINGLE_TITLE_MAX_CHARS = 55
SINGLE_PROMPTS = {
    "speech": (
        "You write the on-screen title for a YouTube Short that is one clip of a "
        "speech, lecture or podcast. You get the speaker and the clip's transcript. "
        "Write one title that states the clip's core idea as a hook a viewer can't "
        "scroll past (e.g. 'Discipline Is Doing It When You HATE It', 'Why Comfort "
        "Is Slowly KILLING You'). Put the one most important word in ALL CAPS and "
        "the rest in Title Case."),
    "moment": (
        "You write the on-screen title for a YouTube Short that is one funny or "
        "crazy moment from a video. You get the video's title and the clip's "
        "transcript. Write one hook that creates curiosity without spoiling the "
        "punchline (e.g. 'He Did NOT See This Coming', 'Wait For The ENDING'). Put "
        "the one most important word in ALL CAPS and the rest in Title Case."),
}
SINGLE_FALLBACKS = {
    "speech": ("{name} Will Change How You THINK", "Listen To This When You Feel LOST",
               "Nobody TELLS You This", "This Is Why You Can't QUIT",
               "{name} On What Really MATTERS", "Hear This Before You GIVE UP"),
    "moment": ("He Did NOT See This Coming", "Wait For The ENDING", "Nobody Expected THIS",
               "This Got Out Of HAND", "I Can't BELIEVE This Happened",
               "Watch Until The END"),
}


def fallback_single_title(kind, name="", seed=""):
    options = SINGLE_FALLBACKS.get(kind, SINGLE_FALLBACKS["moment"])
    if not name:
        options = [o for o in options if "{name}" not in o] or options
    pick = options[sum(map(ord, str(seed))) % len(options)]
    return pick.format(name=name).strip()


def write_single_title(kind, video_title, transcript, *, name="", seed="", key=None,
                       model=None, request_fn=None, guidance=""):
    """(title, model_used) for a one-clip Short; a local title when no model answers.

    Sends only the video title, the speaker/creator name and the clip's transcript.
    """
    key = api_key(key)
    fallback = fallback_single_title(kind, name, seed)
    if not key or not str(transcript or "").strip():
        return fallback, None
    system = (SINGLE_PROMPTS.get(kind, SINGLE_PROMPTS["moment"]) +
              f" At most {SINGLE_TITLE_MAX_CHARS} characters. Base it on what is actually "
              "said. No emojis, hashtags, quotes, slurs or made-up facts. "
              'Reply with JSON only: {"title": "..."}')
    payload = {"temperature": 0.8, "max_tokens": 3000,
               "reasoning": {"effort": "low", "exclude": True},
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content":
                             f"Video title: {video_title}\nSpeaker/creator: {name or 'unknown'}"
                             f"\n\nClip transcript:\n{str(transcript)[:2500]}"
                             + (f"\n\nWhat we learned from this channel's own numbers:\n{guidance}"
                                if guidance else "")}]}
    chosen = model or os.environ.get("SHORTS_TEXT_MODEL", "").strip()
    candidates = [chosen] if chosen else []
    candidates += [m for m in free_models(request_fn)[:4] if m not in candidates]
    for name_ in candidates:
        try:
            response = _post({**payload, "model": name_}, key, request_fn=request_fn)
            content = response["choices"][0]["message"].get("content") or ""
            match = re.search(r"\{.*\}", content, re.DOTALL)
            title = _clean(json.loads(match.group(0) if match else content).get("title"),
                           SINGLE_TITLE_MAX_CHARS)
            if title:
                return title, name_
        except HTTPError as exc:
            if exc.code in (401, 402):
                break
        except Exception:
            continue
    return fallback, None
