"""Fast Top 5 renderer: one FFmpeg encode per clip, clips in parallel, then a
stream-copy join.

The old renderer encoded every clip five or six times (background, numbers,
title, captions, join, outro) and ran OCR on the CPU. Here all text is drawn
once with Pillow into transparent images and composited in a single filter
graph, using a GPU encoder when one works.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..config import ROOT
from ..models import Progress
from .encoders import best_encoder
from .profanity import censor, mute_intervals

W, H, FPS = 1080, 1920, 30
FONT_ROOT = ROOT / "assets" / "fonts" / "static"
# Clips play as rank 3, 5, 2, 4, then the most replayed (rank 1) last.
PLAY_ORDER = (3, 5, 2, 4, 1)
RANK_COLORS = {1: (255, 255, 0), 2: (192, 192, 192), 3: (205, 127, 50),
               4: (255, 255, 255), 5: (255, 255, 255)}
HIGHLIGHT = (0, 255, 0)
CAPTION_STRIP_H = 160


def _font(size, italic=True):
    name = "Montserrat-BlackItalic.ttf" if italic else "Montserrat-Black.ttf"
    for path in (FONT_ROOT / name, Path("C:/Windows/Fonts/arialbd.ttf")):
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size)


def _fit(text, size, max_width, italic=True, minimum=30):
    while True:
        font = _font(size, italic)
        if font.getlength(text) <= max_width or size <= minimum:
            return font
        size -= 2


def _ff_path(path):
    return str(path).replace("\\", "/").replace("'", "'\\''")


# ---------------------------------------------------------------- overlays
def title_lines(title, size=75, max_width=W - 60):
    """Split the title into at most three lines of even width, as few as fit.

    "Top 5 Stable Ronaldo FUNNIEST Moments" -> "Top 5 Stable Ronaldo" /
    "FUNNIEST Moments", rather than breaking every third word.
    """
    words = (title or "").split()
    if not words:
        return []
    font = _font(size)

    def width(line):
        return font.getlength(" ".join(line))

    def splits(n, lines):
        if lines == 1:
            yield [words[n:]]
            return
        for cut in range(n + 1, len(words) - lines + 2):
            for rest in splits(cut, lines - 1):
                yield [words[n:cut]] + rest

    for count in range(1, min(3, len(words)) + 1):
        if count == 1 and len(words) > 3:
            continue
        best = min(splits(0, count), key=lambda ls: max(width(l) for l in ls))
        if max(width(l) for l in best) <= max_width or count == min(3, len(words)):
            return best
    return [words]


def draw_static_overlay(path, title, captions, revealed):
    """Hook title at the top plus the 1–5 list; only `revealed` ranks show text.

    `captions` maps rank -> caption.
    """
    image = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    lines = title_lines(title)
    for row, line in enumerate(lines):
        font = _fit(" ".join(line), 75, W - 60)
        gap = font.getlength(" ")
        widths = [font.getlength(w) for w in line]
        x = (W - (sum(widths) + gap * (len(line) - 1))) / 2
        for word, width in zip(line, widths):
            upper = any(c.isalpha() for c in word) and word == word.upper()
            draw.text((x, 80 + row * 90), word, font=font,
                      fill=(255, 255, 0) if upper else (255, 255, 255),
                      stroke_width=5, stroke_fill=(0, 0, 0))
            x += width + gap
    top = 370 if len(lines) <= 2 else 400
    number_font = _font(54, italic=False)
    for rank in range(1, 6):
        y = top + (rank - 1) * 92
        color = RANK_COLORS[rank]
        draw.text((24, y), f"{rank}.", font=number_font, fill=color,
                  stroke_width=4, stroke_fill=(0, 0, 0))
        text = (captions.get(rank) or "").strip()
        if rank in revealed and text:
            font = _fit(text, 54, W - 130 - 24)
            draw.text((118, y - 2), text, font=font, fill=color,
                      stroke_width=4, stroke_fill=(0, 0, 0))
    image.save(path, "PNG")
    return path


def _caption_strip(path, words, highlight):
    image = Image.new("RGBA", (W, CAPTION_STRIP_H), (0, 0, 0, 0))
    if words:
        draw = ImageDraw.Draw(image)
        line = " ".join(words)
        font = _fit(line, 60, W - 120)
        gap = font.getlength(" ")
        widths = [font.getlength(w) for w in words]
        total = sum(widths) + gap * (len(words) - 1)
        ascent, descent = font.getmetrics()
        x = (W - total) / 2
        y = (CAPTION_STRIP_H - (ascent + descent)) / 2
        draw.rounded_rectangle((x - 26, y - 14, x + total + 26, y + ascent + descent + 14),
                               radius=22, fill=(0, 0, 0, 150))
        for index, (word, width) in enumerate(zip(words, widths)):
            draw.text((x, y), word, font=font,
                      fill=HIGHLIGHT if index == highlight else (255, 255, 255),
                      stroke_width=4, stroke_fill=(0, 0, 0))
            x += width + gap
    image.save(path, "PNG")
    return path


def caption_timeline(words, duration, max_words=4, max_gap=0.75):
    """[(start, end, chunk_words, highlight_index)] covering 0..duration with gaps."""
    states, i = [], 0
    while i < len(words):
        chunk = [words[i]]
        while (i + len(chunk) < len(words) and len(chunk) < max_words and
               words[i + len(chunk)]["start"] - chunk[-1]["end"] <= max_gap):
            chunk.append(words[i + len(chunk)])
        text = [censor(w["text"]).upper() for w in chunk]
        for k, word in enumerate(chunk):
            start = max(0.0, word["start"])
            nxt = chunk[k + 1]["start"] if k + 1 < len(chunk) else word["end"] + 0.25
            nxt = min(nxt, duration)
            if nxt > start:
                states.append((start, nxt, text, k))
        i += len(chunk)
    # make the states non-overlapping and monotonic
    clean = []
    for start, end, text, k in states:
        if clean and start < clean[-1][1]:
            prev = clean[-1]
            clean[-1] = (prev[0], start, prev[2], prev[3])
            if clean[-1][1] - clean[-1][0] < 0.02:
                clean.pop()
        if end - start >= 0.02:
            clean.append((start, end, text, k))
    return clean


def write_caption_track(folder, words, duration):
    """PNG strips plus an FFmpeg concat list that shows each at the right time."""
    folder = Path(folder)
    blank = _caption_strip(folder / "blank.png", [], -1)
    entries, cursor, cache = [], 0.0, {}
    for start, end, text, k in caption_timeline(words, duration):
        if start > cursor + 0.01:
            entries.append((blank, start - cursor))
        key = (tuple(text), k)
        if key not in cache:
            cache[key] = _caption_strip(folder / f"cap_{len(cache):04d}.png", text, k)
        entries.append((cache[key], end - max(start, cursor)))
        cursor = end
    if cursor < duration:
        entries.append((blank, duration - cursor + 0.5))
    listing = folder / "captions.ffconcat"
    with listing.open("w", encoding="utf-8") as f:
        f.write("ffconcat version 1.0\n")
        for png, seconds in entries:
            f.write(f"file '{_ff_path(png)}'\nduration {max(0.001, seconds):.3f}\n")
        f.write(f"file '{_ff_path(entries[-1][0])}'\n")
    return listing


def draw_outro(path):
    image = Image.new("RGBA", (W, 260), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    font = _fit("LIKE and SUBSCRIBE!", 90, W - 80)
    width = font.getlength("LIKE and SUBSCRIBE!")
    draw.text(((W - width) / 2, 70), "LIKE and SUBSCRIBE!", font=font,
              fill=(255, 255, 0), stroke_width=6, stroke_fill=(0, 0, 0))
    image.save(path, "PNG")
    return path


# ---------------------------------------------------------------- encoding
def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,width,height", "-of", "json", str(path)],
                         capture_output=True, text=True, timeout=60)
    streams = json.loads(out.stdout or "{}").get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = any(s.get("codec_type") == "audio" for s in streams)
    return int(video.get("width") or 1920), int(video.get("height") or 1080), audio


def foreground_rect(src_w, src_h):
    """Where the source sits on the 9:16 frame (same placement as the old renderer)."""
    if src_w / src_h > W / H:
        fw, fh = W, int(round(W * src_h / src_w / 2) * 2)
    else:
        fh, fw = H, int(round(H * src_w / src_h / 2) * 2)
    fx = (W - fw) // 2
    fy = min((H - fh) // 2 + 200, H - fh)
    return fx, fy, fw, fh


def caption_y(fy, fh):
    """Below the source picture when there is room, so burned-in subtitles never cover ours."""
    below = fy + fh + 20
    if below + CAPTION_STRIP_H <= H - 260:
        return below
    return int(H * 0.62)


def _run_ffmpeg(args, duration, on_fraction):
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err:
        process = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats",
             "-progress", "pipe:1", *args],
            stdout=subprocess.PIPE, stderr=err, text=True, errors="replace")
        for line in process.stdout:
            key, _, value = line.strip().partition("=")
            if key in ("out_time_us", "out_time_ms") and value.lstrip("-").isdigit():
                on_fraction(min(1.0, max(0.0, int(value) / 1e6 / max(0.1, duration))))
        process.wait()
        if process.returncode:
            err.seek(0)
            raise RuntimeError("FFmpeg failed: " + err.read()[-800:])
    on_fraction(1.0)


def clip_audio(moment, words, has_audio, index):
    """(extra FFmpeg inputs, filter chain or None) for a clip's sound.

    `index` is the number the next input gets. A clip with `music` set plays that
    track instead of its own sound, which is then not used at all.
    """
    if moment.music:
        return (["-stream_loop", "-1", "-i", str(moment.music)],
                f"[{index}:a]atrim=duration={moment.duration:.3f},asetpts=PTS-STARTPTS,"
                "loudnorm=I=-16:TP=-1.5,aresample=48000,aformat=channel_layouts=stereo")
    if not has_audio:
        return [], None
    audio = "[0:a]aresample=48000,aformat=channel_layouts=stereo"
    mutes = mute_intervals(words)
    if mutes:
        expr = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in mutes)
        audio += f",volume=0:eval=frame:enable='{expr}'"
    return [], audio


def render_clip(moment, overlay_png, work, output, encoder, on_fraction, outro_png=None):
    duration = moment.duration
    src_w, src_h, has_audio = _probe(moment.file)
    fx, fy, fw, fh = foreground_rect(src_w, src_h)
    cy = caption_y(fy, fh)
    words = moment.local_words()
    captions = write_caption_track(work, words, duration)
    seek = max(0.0, moment.start - moment.file_offset)
    args = ["-y", "-ss", f"{seek:.3f}", "-t", f"{duration:.3f}", "-i", str(moment.file),
            "-i", str(overlay_png),
            "-f", "concat", "-safe", "0", "-i", str(captions)]
    graph = (
        f"[0:v]fps={FPS},split=2[a][b];"
        f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
        f"boxblur=8:2,scale={W}:{H},setsar=1[bg];"
        f"[b]scale={fw}:{fh},setsar=1[fg];"
        f"[bg][fg]overlay={fx}:{fy}[base];"
        f"[base][1:v]overlay=0:0[s];"
        f"[s][2:v]overlay=0:{cy}:eof_action=repeat[c]"
    )
    last = "c"
    if outro_png:
        args += ["-i", str(outro_png)]
        start = max(0.0, duration - 3.0)
        graph += f";[c][3:v]overlay=0:{(H - 260) // 2}:enable='gte(t,{start:.2f})'[o]"
        last = "o"
    graph += f";[{last}]format=yuv420p[v]"
    extra, audio = clip_audio(moment, words, has_audio, 4 if outro_png else 3)
    args += extra
    if audio:
        graph += f";{audio}[aout]"
        audio_map = "[aout]"
    else:
        args += ["-f", "lavfi", "-t", f"{duration:.3f}",
                 "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        audio_map = f"{4 if outro_png else 3}:a"
    name, quality, _ = encoder
    args += ["-filter_complex", graph, "-map", "[v]", "-map", audio_map,
             "-c:v", name, *quality, "-g", str(FPS * 2), "-r", str(FPS),
             "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-ar", "48000",
             "-t", f"{duration:.3f}", "-movflags", "+faststart", str(output)]
    _run_ffmpeg(args, duration, on_fraction)
    return output


def render_short(moments, title, output_folder, progress=None, *, allow_hardware=True,
                 workers=None):
    """Render the ranked Short and return the finished MP4 path.

    `moments` are ranked 1..5, or 2..5 for a Short that never shows its #1. Each needs
    a downloaded `file` and a `caption`.
    """
    by_rank = {m.rank: m for m in moments}
    if sorted(by_rank) not in ([1, 2, 3, 4, 5], [2, 3, 4, 5]):
        raise ValueError("Clips ranked 1 to 5, or 2 to 5, are needed.")
    order = [rank for rank in PLAY_ORDER if rank in by_rank]
    report = progress or (lambda update: None)
    output_folder = Path(output_folder)
    output_folder.mkdir(parents=True, exist_ok=True)
    final = output_folder / "short.mp4"
    if final.exists():
        raise FileExistsError("Choose a new empty output folder to avoid overwriting.")
    encoder = best_encoder(allow_hardware)
    report(Progress(0.0, f"Rendering with {encoder[2]} encoder"))
    captions = {m.rank: m.caption for m in moments}
    total = sum(by_rank[r].duration for r in order)
    fractions = {r: 0.0 for r in PLAY_ORDER}
    lock = threading.Lock()

    with tempfile.TemporaryDirectory(prefix="shorts_render_") as temp:
        temp = Path(temp)
        jobs = []
        for position, rank in enumerate(order):
            work = temp / f"clip{position}"
            work.mkdir()
            overlay = draw_static_overlay(work / "overlay.png", title, captions,
                                          set(order[:position + 1]))
            outro = draw_outro(work / "outro.png") if position == len(order) - 1 else None
            jobs.append((rank, overlay, work, temp / f"part{position}.mp4", outro))

        def update(rank):
            def on_fraction(value):
                with lock:
                    fractions[rank] = value
                    done = sum(fractions[r] * by_rank[r].duration for r in order) / total
                    finished = sum(1 for v in fractions.values() if v >= 1.0)
                report(Progress(done * 0.97, f"Rendering clips ({finished}/{len(order)} done, {encoder[2]})"))
            return on_fraction

        if workers is None:
            workers = 3 if encoder[0] != "libx264" else (2 if (os.cpu_count() or 2) >= 8 else 1)

        def run(job):
            rank, overlay, work, out, outro = job
            return render_clip(by_rank[rank], overlay, work, out, encoder, update(rank), outro)

        try:
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                parts = list(pool.map(run, jobs))
        except RuntimeError:
            if encoder[0] == "libx264":
                raise
            # A GPU encoder can pass the probe but fail on real input; retry on CPU.
            encoder = best_encoder(False)
            report(Progress(0.0, "GPU encoder failed, rendering on CPU"))
            with ThreadPoolExecutor(max_workers=1) as pool:
                parts = list(pool.map(run, jobs))
        listing = temp / "parts.ffconcat"
        listing.write_text("ffconcat version 1.0\n" + "".join(
            f"file '{_ff_path(p)}'\n" for p in parts), encoding="utf-8")
        report(Progress(0.98, "Joining clips"))
        _run_ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                     "-c", "copy", "-movflags", "+faststart", str(final)],
                    total, lambda value: None)

    (output_folder / "short.json").write_text(json.dumps({
        "title": title,
        "play_order": order,
        "clips": [{"rank": m.rank, "start": m.start, "end": m.end, "heat": m.heat,
                   "caption": m.caption} for m in sorted(moments, key=lambda m: m.rank)],
    }, indent=2), encoding="utf-8")
    report(Progress(1.0, "Short rendered"))
    return final
