import subprocess
from pathlib import Path

def ensure_inter_font() -> str:
    """Return path to a bold font available on Windows systems."""
    # Try Arial Bold first (most common on Windows)
    arial_bold = Path("C:/Windows/Fonts/arialbd.ttf")
    if arial_bold.exists():
        return str(arial_bold.resolve())

    # Fallback to Arial Regular
    arial_regular = Path("C:/Windows/Fonts/arial.ttf")
    if arial_regular.exists():
        return str(arial_regular.resolve())

    # Last resort - use system default
    return "arial"

def _esc_ff(s: str) -> str:
    # Escape for ffmpeg drawtext (Windows-safe)
    return s.replace("\\", "/").replace(":", "\\:").replace("'", r"\'").replace("\n", r"\n")

def add_text_with_inter(input_video: str, output_video: str, text: str, fontsize: int = 48):
    fontfile = ensure_inter_font()
    # Use simpler font specification for better compatibility
    if fontfile == "arial":
        drawtext = (
            f"drawtext=text='{_esc_ff(text)}'"
            f":fontsize={fontsize}:fontcolor=white"
            f":x=(w-text_w)/2:y=(h-text_h)/2"
            f":shadowcolor=black:shadowx=2:shadowy=2"
        )
    else:
        drawtext = (
            f"drawtext=text='{_esc_ff(text)}'"
            f":fontfile='{_esc_ff(fontfile)}'"
            f":fontsize={fontsize}:fontcolor=white"
            f":x=(w-text_w)/2:y=(h-text_h)/2"
            f":shadowcolor=black:shadowx=2:shadowy=2"
        )
    cmd = [
        "ffmpeg","-y","-i", str(input_video),
        "-vf", drawtext,
        "-c:v","libx264","-preset","veryfast","-crf","18",
        "-c:a","copy",
        str(output_video)
    ]
    subprocess.run(cmd, check=True)

# Example usage:
# add_text_with_inter(r"C:\path\to\in.mp4", r"C:\path\to\out.mp4", "Your Caption")
