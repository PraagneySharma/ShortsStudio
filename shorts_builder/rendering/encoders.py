"""Pick the fastest H.264 encoder that actually works on this computer."""
import subprocess
import threading

# Each entry: (ffmpeg encoder, quality arguments, label). Ordered fastest first.
CANDIDATES = (
    ("h264_nvenc", ["-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"], "NVIDIA GPU"),
    ("h264_qsv", ["-preset", "faster", "-global_quality", "23"], "Intel GPU"),
    ("h264_amf", ["-quality", "speed", "-rc", "cqp", "-qp_i", "22", "-qp_p", "24"], "AMD GPU"),
)
SOFTWARE = ("libx264", ["-preset", "veryfast", "-crf", "21"], "CPU")

_lock = threading.Lock()
_cached = None


def _works(name, args):
    """A listed encoder may still lack a driver, so encode a few test frames."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
             "-i", "color=black:s=1080x1920:r=30:d=0.3", "-c:v", name, *args,
             "-pix_fmt", "yuv420p", "-f", "null", "-"],
            capture_output=True, text=True, timeout=30)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def best_encoder(allow_hardware=True):
    """Return (encoder, args, label), cached for the session."""
    global _cached
    with _lock:
        if _cached is not None and (allow_hardware or _cached[0] == SOFTWARE[0]):
            return _cached
        choice = SOFTWARE
        if allow_hardware:
            try:
                listed = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                                        capture_output=True, text=True, timeout=20).stdout
            except (OSError, subprocess.SubprocessError):
                listed = ""
            for name, args, label in CANDIDATES:
                if f" {name} " in listed and _works(name, args):
                    choice = (name, args, label)
                    break
        if allow_hardware:
            _cached = choice
        return choice
