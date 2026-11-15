"""FFmpeg invocation, video probes and time labels."""
from pathlib import Path
import subprocess
import json
import math

def format_time(seconds):
    minutes, secs = divmod(max(0.0, seconds), 60)
    return f"{int(minutes):02d}:{secs:05.2f}"

def run(args, timeout=3600):
    return subprocess.run(args, capture_output=True, text=True,
                          errors="replace", timeout=timeout)

def probe_video(filename):
    path = Path(filename)
    if not path.is_file():
        raise FileNotFoundError(path)
    result = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                  "-show_entries", "stream=codec_type", "-of", "json", str(path)])
    if result.returncode:
        raise RuntimeError(result.stderr[-500:])
    info = json.loads(result.stdout)
    duration = float(info.get("format", {}).get("duration", 0))
    if duration <= 0 or not math.isfinite(duration):
        raise ValueError("Invalid video duration.")
    return duration, any(s.get("codec_type") == "audio" for s in info.get("streams", []))
