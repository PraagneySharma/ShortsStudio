"""Find hard cuts between unrelated scenes inside a downloaded section.

Compilation videos ("X being X for 1 hour") stitch many short moments
together, so a 24-second "most replayed" window often crosses one or two
joins and looks like extra clips in the Short. We only want cuts to a
different place or stream, not ordinary camera switches or a shaky phone
camera, so a cut must be both

* a one-frame spike in pixel change (not sustained motion), and
* a change in what the scene looks like: the colour mix and rough layout of
  the second before and the second after have little in common.

Everything runs on tiny 64x36 frames decoded by FFmpeg, about a second of
work per section.
"""
from __future__ import annotations

import subprocess

import numpy as np
from PIL import Image

FPS = 10
SIZE = (64, 36)
MIN_DIFF = 0.18          # mean absolute pixel change of the cut frame (0..1)
MIN_SPIKE = 2.5          # ... compared with the frames around it
MAX_SIMILARITY = 0.6     # colour + layout similarity of the seconds either side
MERGE_WITHIN = 0.6       # seconds; one cut often spans two or three frames


def read_frames(path, start=None, duration=None):
    """Small RGB frames at FPS as a float array (n, 36, 64, 3)."""
    args = ["ffmpeg", "-v", "error", "-nostdin"]
    if start is not None:
        args += ["-ss", f"{max(0.0, start):.3f}"]
    args += ["-i", str(path)]
    if duration is not None:
        args += ["-t", f"{duration:.3f}"]
    args += ["-an", "-vf", f"fps={FPS},scale={SIZE[0]}:{SIZE[1]}",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(args, capture_output=True, timeout=600).stdout
    w, h = SIZE
    count = len(raw) // (w * h * 3)
    return np.frombuffer(raw[:count * w * h * 3], np.uint8).reshape(count, h, w, 3)


def _hue_sat_hist(frames):
    total = np.zeros(256)
    for frame in frames[::2]:
        hsv = np.asarray(Image.fromarray(frame).convert("HSV")).astype(np.int64)
        total += np.bincount(((hsv[..., 0] // 16) * 16 + hsv[..., 1] // 16).ravel(),
                             minlength=256)
    return total / max(1.0, total.sum())


def _layout(frames):
    grey = frames.astype(np.float32).mean(axis=(0, 3))
    h, w = grey.shape
    grey = grey[:h - h % 4, :w - w % 4].reshape(h // 4, 4, w // 4, 4).mean(axis=(1, 3))
    grey -= grey.mean()
    return grey / (np.linalg.norm(grey) + 1e-6)


def similarity(before, after):
    """1 = same scene, lower = unrelated scenes. Colour mix plus 0.3 x layout."""
    colour = np.minimum(_hue_sat_hist(before), _hue_sat_hist(after)).sum()
    return float(colour + 0.3 * (_layout(before) * _layout(after)).sum())


def find_cuts(frames, fps=FPS):
    """Seconds (from the first frame) where the picture jumps to another scene."""
    if len(frames) < 12:
        return []
    f = frames.astype(np.float32)
    diff = np.abs(f[1:] - f[:-1]).mean(axis=(1, 2, 3)) / 255
    found = []
    for i in np.where(diff >= MIN_DIFF)[0]:
        around = np.r_[diff[max(0, i - 6):i], diff[i + 1:i + 7]]
        if not len(around) or diff[i] < MIN_SPIKE * max(0.01, float(np.median(around))):
            continue
        cut = i + 1                       # first frame of the new scene
        before = frames[max(0, cut - 22):max(0, cut - 2)]
        after = frames[cut + 2:cut + 22]
        if len(before) < 5 or len(after) < 5:
            continue
        score = similarity(before, after)
        if score < MAX_SIMILARITY:
            t = cut / fps
            if found and t - found[-1][0] <= MERGE_WITHIN:
                if score < found[-1][1]:
                    found[-1] = (t, score)
                continue
            found.append((t, score))
    return [round(float(t), 2) for t, _ in found]


def detect_cuts(path, offset=0.0):
    """Scene cuts in a video file, as seconds of the original video (file start = offset)."""
    try:
        frames = read_frames(path)
    except (OSError, subprocess.SubprocessError):
        return []
    return [round(float(offset) + t, 2) for t in find_cuts(frames)]
