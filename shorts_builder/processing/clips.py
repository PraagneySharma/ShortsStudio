"""Precise clip export and CSV timing manifests."""
from pathlib import Path
from datetime import datetime
import csv
import math
from .media import run, probe_video
from ..models import Progress
from ..config import EncodingSettings

def split_video(filename, cuts, destination, progress=None, *, encoding=None):
    """Export H.264/AAC clips into a new non-overwriting output folder."""
    encoding = encoding or EncodingSettings()
    encoding.validate()
    duration, _ = probe_video(filename)
    cuts = sorted(set(round(float(t), 3) for t in cuts))
    edges = [0.0] + cuts + [duration]
    if any(not math.isfinite(t) or t <= 0 or t >= duration for t in cuts):
        raise ValueError("A cut falls outside the video.")
    if any(b-a < .2 for a, b in zip(edges, edges[1:])):
        raise ValueError("Cuts are too close together.")
    base = Path(destination)
    base.mkdir(parents=True, exist_ok=True)
    out = base / datetime.now().strftime("clips_%Y%m%d_%H%M%S")
    n = 2
    while out.exists():
        out = base / f"clips_{datetime.now():%Y%m%d_%H%M%S}_{n}"
        n += 1
    out.mkdir()
    with (out / "cuts.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["index", "start_sec", "end_sec", "duration_sec"])
        for index, (a, b) in enumerate(zip(edges, edges[1:])):
            writer.writerow([index, f"{a:.3f}", f"{b:.3f}", f"{b-a:.3f}"])
    report = progress or (lambda msg: None)
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        report(Progress(i / (len(edges)-1), f"Exporting clip {i+1}/{len(edges)-1}"))
        proc = run(["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error",
                    "-ss", f"{a:.3f}", "-i", str(filename), "-t", f"{b-a:.3f}",
                    "-map", "0:v:0", "-map", "0:a?", "-c:v", encoding.video_codec,
                    "-preset", encoding.preset, "-crf", str(encoding.crf), "-pix_fmt", "yuv420p",
                    "-c:a", encoding.audio_codec, "-movflags", "+faststart", "-n",
                    str(out / f"clip_{i:04d}.mp4")])
        if proc.returncode:
            raise RuntimeError("Export error: " + proc.stderr[-700:])
    return out
