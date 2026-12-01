"""One-clip Short layouts, used by the extra channels.

    speech   one speech/podcast clip on a blurred background, a hook title at the
             top, the speaker's name and word-by-word captions
    split    one funny moment on the top half and an original animation
             (see rendering/sims.py) on the bottom half, captions on the seam

Both reuse the Top 5 renderer's caption strips, profanity muting and encoder
choice, so they look like the rest of the app's Shorts.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from ..models import Progress
from . import fast_render, sims
from .encoders import best_encoder
from .fast_render import FPS, H, W, _fit, _probe, _run_ffmpeg, title_lines
from .profanity import mute_intervals

HALF = H // 2


def _draw_title(draw, title, top, size=72, max_width=W - 80):
    """Title lines centred, ALL CAPS words in yellow. Returns the y below the text."""
    lines = title_lines(title, size, max_width)
    y = top
    for line in lines:
        font = _fit(" ".join(line), size, max_width)
        gap = font.getlength(" ")
        widths = [font.getlength(w) for w in line]
        x = (W - (sum(widths) + gap * (len(line) - 1))) / 2
        for word, width in zip(line, widths):
            upper = any(c.isalpha() for c in word) and word == word.upper()
            draw.text((x, y), word, font=font,
                      fill=(255, 255, 0) if upper else (255, 255, 255),
                      stroke_width=5, stroke_fill=(0, 0, 0))
            x += width + gap
        y += int(size * 1.2)
    return y


def speech_overlay(path, title, speaker=""):
    image = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    y = _draw_title(draw, title, 150, size=78)
    if speaker:
        label = speaker.upper()
        font = _fit(label, 46, W - 200, italic=False)
        width = font.getlength(label)
        draw.text(((W - width) / 2, y + 24), label, font=font, fill=(255, 210, 60),
                  stroke_width=4, stroke_fill=(0, 0, 0))
    image.save(path, "PNG")
    return path


def split_overlay(path, title):
    image = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    _draw_title(ImageDraw.Draw(image), title, 70, size=66)
    image.save(path, "PNG")
    return path


def _output(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / "short.mp4"
    if final.exists():
        raise FileExistsError("Choose a new empty output folder to avoid overwriting.")
    return folder, final


def _with_cpu_fallback(render, encoder, report):
    try:
        return render(encoder)
    except RuntimeError:
        if encoder[0] == "libx264":
            raise
        report(Progress(0.0, "GPU encoder failed, rendering on CPU"))
        return render(best_encoder(False))


def _metadata(folder, title, moment, layout, **extra):
    (Path(folder) / "short.json").write_text(json.dumps({
        "title": title, "layout": layout,
        "clip": {"start": moment.start, "end": moment.end, "heat": moment.heat},
        **extra}, indent=2), encoding="utf-8")


def render_speech(moment, title, output_folder, progress=None, *, speaker="",
                  allow_hardware=True):
    """One speech clip with title, speaker name and captions. Returns the MP4 path."""
    report = progress or (lambda update: None)
    folder, final = _output(output_folder)
    encoder = best_encoder(allow_hardware)
    with tempfile.TemporaryDirectory(prefix="shorts_speech_") as temp:
        temp = Path(temp)
        overlay = speech_overlay(temp / "overlay.png", title, speaker)

        def render(chosen):
            for old in temp.glob("cap_*.png"):
                old.unlink()
            return fast_render.render_clip(
                moment, overlay, temp, final, chosen,
                lambda f: report(Progress(f * 0.98, f"Rendering ({chosen[2]})")))
        _with_cpu_fallback(render, encoder, report)
    _metadata(folder, title, moment, "speech", speaker=speaker)
    report(Progress(1.0, "Short rendered"))
    return final


def render_split(moment, title, output_folder, progress=None, *, sim="ring_escape", seed=0,
                 allow_hardware=True):
    """Funny moment on top, original animation below. Returns the MP4 path."""
    report = progress or (lambda update: None)
    folder, final = _output(output_folder)
    duration = moment.duration
    encoder = best_encoder(allow_hardware)
    with tempfile.TemporaryDirectory(prefix="shorts_split_") as temp:
        temp = Path(temp)
        report(Progress(0.02, "Drawing the animation"))
        events = sims.render_sim(sim, duration + 0.5, temp / "sim.mp4", (W, H - HALF), seed)
        pings = sims.write_pings(events, duration + 0.5, temp / "pings.wav")
        overlay = split_overlay(temp / "overlay.png", title)
        words = moment.local_words()
        captions = fast_render.write_caption_track(temp, words, duration)
        _, _, has_audio = _probe(moment.file)
        seek = max(0.0, moment.start - moment.file_offset)
        strip_y = HALF - fast_render.CAPTION_STRIP_H // 2

        def render(chosen):
            name, quality, label = chosen
            args = ["-y", "-ss", f"{seek:.3f}", "-t", f"{duration:.3f}", "-i", str(moment.file),
                    "-i", str(temp / "sim.mp4"), "-i", str(overlay),
                    "-f", "concat", "-safe", "0", "-i", str(captions),
                    "-i", str(pings)]
            graph = (
                f"[0:v]fps={FPS},scale={W}:{HALF}:force_original_aspect_ratio=increase,"
                f"crop={W}:{HALF},setsar=1[top];"
                f"[1:v]fps={FPS},scale={W}:{H - HALF},setsar=1[bottom];"
                f"[top][bottom]vstack=inputs=2[base];"
                f"[base][2:v]overlay=0:0[s];"
                f"[s][3:v]overlay=0:{strip_y}:eof_action=repeat,format=yuv420p[v];"
                f"[4:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.6[ping]"
            )
            if has_audio:
                audio = "[0:a]aresample=48000,aformat=channel_layouts=stereo"
                mutes = mute_intervals(words)
                if mutes:
                    expr = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in mutes)
                    audio += f",volume=0:eval=frame:enable='{expr}'"
                graph += (f";{audio}[clip];"
                          "[clip][ping]amix=inputs=2:duration=first:normalize=0[aout]")
            else:
                graph += ";[ping]anull[aout]"
            args += ["-filter_complex", graph, "-map", "[v]", "-map", "[aout]",
                     "-c:v", name, *quality, "-g", str(FPS * 2), "-r", str(FPS),
                     "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-ar", "48000",
                     "-t", f"{duration:.3f}", "-movflags", "+faststart", str(final)]
            _run_ffmpeg(args, duration,
                        lambda f: report(Progress(0.3 + f * 0.68, f"Rendering ({label})")))
            return final
        _with_cpu_fallback(render, encoder, report)
    _metadata(folder, title, moment, "split", animation=sim, seed=seed)
    report(Progress(1.0, "Short rendered"))
    return final
