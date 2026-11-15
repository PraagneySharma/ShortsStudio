"""Multi-cue heuristic video-moment boundary detection."""
import re
from ..models import Boundary
from .media import run, probe_video, format_time

def parse_scene_log(log):
    found, current_time = [], None
    for line in log.splitlines():
        time_match = re.search(r"\bpts_time:\s*(-?\d+(?:\.\d+)?)", line)
        if time_match:
            current_time = float(time_match.group(1))
        score_match = re.search(r"lavfi\.scene_score=(\d+(?:\.\d+)?)", line)
        if score_match and current_time is not None:
            found.append((current_time, float(score_match.group(1))))
            current_time = None
    return found

def parse_silences(log):
    found, start = [], None
    for line in log.splitlines():
        s = re.search(r"silence_start:\s*(-?\d+(?:\.\d+)?)", line)
        e = re.search(r"silence_end:\s*(-?\d+(?:\.\d+)?)", line)
        if s:
            start = float(s.group(1))
        if e:
            end = float(e.group(1))
            if start is not None and 0.2 <= end - start <= 7:
                found.append((start, end))
            start = None
    return found

def score_candidates(scene_changes, silences, blacks, duration):
    """Heuristic scores for review, not calibrated prediction probabilities."""
    candidates = []
    for t, strength in scene_changes:
        score = 30 + int(24 * min(1, max(0, (strength - .2) / .5)))
        cues = ["visual change"]
        if any(abs(t - x) <= .75 for a, b in silences for x in (a, (a+b)/2, b)):
            score += 33
            cues.append("audio pause")
        if any(a-.7 <= t <= b+.7 for a, b in blacks):
            score += 35
            cues.append("black frame")
        candidates.append(Boundary(t, min(99, score), " + ".join(cues)))
    for a, b in silences:
        t = (a+b)/2
        if not any(abs(c.seconds-t) < .8 for c in candidates):
            candidates.append(Boundary(t, 55, "audio pause"))
    for a, b in blacks:
        t = (a+b)/2
        if not any(abs(c.seconds-t) < .8 for c in candidates):
            candidates.append(Boundary(t, 72, "black frame"))
    selected = []
    for candidate in sorted(candidates, key=lambda c: c.seconds):
        if not .2 < candidate.seconds < duration-.2:
            continue
        if selected and candidate.seconds-selected[-1].seconds < .65:
            if candidate.score > selected[-1].score:
                selected[-1] = candidate
        else:
            selected.append(candidate)
    return selected

def select_boundaries(candidates, duration, minimum=10, target=27, maximum=55):
    """Choose moment boundaries rather than splitting at every camera cut."""
    if not 2 <= minimum < target <= maximum:
        raise ValueError("Expected 2 <= minimum < target <= maximum.")
    selected, start = [], 0.0
    while duration-start > maximum+minimum:
        eligible = [c for c in candidates if start+minimum <= c.seconds <=
                    min(start+maximum, duration-minimum)]
        if eligible:
            best = max(eligible, key=lambda c: c.score -
                       32*abs(c.seconds-start-target)/target)
        else:
            best = Boundary(min(start+target, duration-minimum), 12,
                            "timing fallback: review")
        if best.seconds <= start+.05:
            break
        selected.append(best)
        start = best.seconds
    if duration-start > target+minimum:
        eligible = [c for c in candidates if start+minimum <= c.seconds <= duration-minimum]
        if eligible:
            selected.append(max(eligible, key=lambda c: c.score -
                                32*abs(c.seconds-start-target)/target))
    return selected

def analyze_video(filename, minimum=10, target=27, maximum=55, progress=None):
    report = progress or (lambda msg: None)
    duration, audio_exists = probe_video(filename)
    report(f"Detecting scene changes in {format_time(duration)} of footage...")
    proc = run(["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info",
                "-i", str(filename), "-vf",
                "select='gt(scene,0.20)',metadata=print", "-an", "-f", "null", "-"])
    if proc.returncode:
        raise RuntimeError("Scene detection failed: " + proc.stderr[-500:])
    scenes = parse_scene_log(proc.stderr)
    report(f"{len(scenes)} visual candidates")
    silences = []
    if audio_exists:
        proc = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(filename),
                    "-af", "silencedetect=noise=-32dB:d=0.3",
                    "-vn", "-f", "null", "-"])
        if proc.returncode == 0:
            silences = parse_silences(proc.stderr)
    report(f"{len(silences)} audio pauses")
    proc = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(filename),
                "-vf", "blackdetect=d=0.14:pix_th=0.11",
                "-an", "-f", "null", "-"])
    blacks = ([(float(a), float(b)) for a, b in re.findall(
        r"black_start:(\d+(?:\.\d+)?)\s+black_end:(\d+(?:\.\d+)?)", proc.stderr)]
        if proc.returncode == 0 else [])
    candidates = score_candidates(scenes, silences, blacks, duration)
    suggestions = select_boundaries(candidates, duration, minimum, target, maximum)
    report(f"Suggested {len(suggestions)} boundaries; review before splitting.")
    return duration, suggestions, candidates
