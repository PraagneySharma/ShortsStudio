"""Adapter for the existing Top 5 compiler, now located inside the app package."""
from pathlib import Path


def render_top_five(clips_folder, output_folder, progress=None):
    """Render five clips with the retained caption and visual effects."""
    source = Path(clips_folder)
    if len(list(source.glob("*.mp4"))) < 5:
        raise ValueError("At least 5 clips are needed.")
    output = Path(output_folder)
    output.mkdir(parents=True, exist_ok=True)
    if list(output.glob("compilation_part*.mp4")):
        raise FileExistsError("Choose a new empty output folder to avoid overwriting.")

    # Delay heavy OCR/video imports until the user actually requests rendering.
    from .compiler import SimpleVideoCompiler

    generator = SimpleVideoCompiler(progress_callback=progress)
    if not generator.generate_video(str(source), str(output)):
        raise RuntimeError("The Top 5 renderer reported a failure.")
    return sorted(output.glob("compilation_part*.mp4"))
