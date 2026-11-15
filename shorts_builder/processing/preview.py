"""Preview operations without any UI or Tkinter dependencies."""
from pathlib import Path
import subprocess

from .media import run


def capture_frame(filename, at_seconds, destination):
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    result = run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                  "-ss", f"{max(0, at_seconds):.3f}", "-i", str(filename),
                  "-frames:v", "1", "-vf", "scale=960:-2",
                  "-y", str(path)])
    if result.returncode:
        raise RuntimeError("Could not create preview: " + result.stderr[-500:])
    return path


def play_excerpt(filename, at_seconds, duration=10.0):
    start = max(0.0, float(at_seconds) - duration / 2.0)
    return subprocess.Popen(
        ["ffplay", "-hide_banner", "-loglevel", "error", "-autoexit",
         "-window_title", "Shorts Studio preview", "-ss", f"{start:.3f}",
         "-t", f"{duration:.3f}", str(filename)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
