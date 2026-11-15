"""Opt-in multimodal second opinion for *uncertain* boundary candidates.

Only when explicitly selected, sends two reduced still frames and short dialogue
excerpts. Never sends video files, cookies or local paths. Requires an image-capable
SHORTS_VLM_MODEL and OPENROUTER_API_KEY.
"""
import base64
import json
import os
from urllib.request import Request, urlopen


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "google/gemini-2.5-flash"


def cloud_configured():
    return bool(os.environ.get("OPENROUTER_API_KEY", "").strip())


def _read_json(answer):
    if isinstance(answer, dict):
        return answer
    text = str(answer).strip()
    fence = chr(96)*3
    if text.startswith(fence):
        text = text.split("\n", 1)[1].rsplit(fence, 1)[0].strip()
    return json.loads(text)


def judge_boundary(left_frame, right_frame, left_text, right_text,
                   *, api_key=None, model=None, request_fn=None):
    """Return (different_moment, confidence, reason), or raise RuntimeError."""
    key = (api_key or os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if not key:
        raise ValueError("Cloud review requires OPENROUTER_API_KEY.")
    if not left_frame or not right_frame:
        raise ValueError("Two still frames are needed for cloud boundary review.")
    name = model or os.environ.get("SHORTS_VLM_MODEL", DEFAULT_MODEL)

    instructions = (
        "You are checking whether a compilation switches to a DIFFERENT "
        "independent moment between these two images. A camera angle change, "
        "another speaker, laughter, a reaction shot, or subtitle change alone "
        "is NOT a new moment. Use the before/after transcript to decide if the "
        "same conversation, activity, event, or joke continues. The images are "
        "stills and can be misleading. If uncertain, return same_moment=true. "
        "Return only JSON with boolean same_moment, number confidence between "
        "0 and 1, and short reason (max 100 chars)."
    )
    text = (
        f"Speech before the proposed cut: {left_text[:450]!r}\n"
        f"Speech after the proposed cut: {right_text[:450]!r}\n"
        "Image 1 is BEFORE, image 2 is AFTER."
    )
    parts = [{"type": "text", "text": text}]
    for frame in (left_frame, right_frame):
        parts.append({
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," +
                          base64.b64encode(frame).decode("ascii")}
        })
    payload = {"model": name, "temperature": 0,
               "max_tokens": 180,
               "messages": [{"role": "system", "content": instructions},
                            {"role": "user", "content": parts}]}
    headers = {"Authorization": "Bearer " + key,
               "Content-Type": "application/json",
               "X-Title": "Shorts Studio"}
    request = Request(ENDPOINT, data=json.dumps(payload).encode("utf-8"),
                      headers=headers, method="POST")
    try:
        if request_fn is not None:
            data = request_fn(request)
        else:
            with urlopen(request, timeout=45) as response:
                data = response.read()
        response = json.loads(data)
        content = response["choices"][0]["message"]["content"]
        result = _read_json(content)
        if not isinstance(result.get("same_moment"), bool):
            raise ValueError("AI response lacks a Boolean same_moment field.")
        confidence = float(result.get("confidence", 0))
        if not 0 <= confidence <= 1:
            raise ValueError("AI response confidence outside 0..1.")
        reason = str(result.get("reason", ""))[:100].replace("\n", " ")
        return not result["same_moment"], confidence, reason
    except Exception as exc:
        # Do not leak authentication headers, keys, signed stream URLs into UI.
        raise RuntimeError("Cloud boundary review failed; local results retained "
                           f"({type(exc).__name__}).") from exc
