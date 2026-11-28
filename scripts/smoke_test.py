"""Headless end-to-end smoke test for the Top 5 Shorts pipeline.

Runs the same code the Auto page uses (StudioWorkflow.auto_prepare ->
auto_render -> fast_render.render_short) on a small generated test video,
then checks the finished Short and saves a few frames you can look at.

Offline by default: the YouTube parts (metadata/heatmap, captions, section
download) are replaced by local stand-ins, so nothing is downloaded or
uploaded. Everything after that is the real code.

    py -3.13 scripts/smoke_test.py                  # generated video, offline
    py -3.13 scripts/smoke_test.py --video my.mp4   # your own local video
    py -3.13 scripts/smoke_test.py --url https://www.youtube.com/watch?v=...  # real YouTube run
    py -3.13 scripts/smoke_test.py --no-whisper     # skip Whisper, use script timings

Options worth knowing: --cpu (skip GPU encoders), --keep (keep work files),
--out DIR. Set OPENROUTER_API_KEY to test AI captions; otherwise the local
fallback captions are used and reported as such.

Exit code 0 means every check that ran passed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from shorts_builder.models import Progress  # noqa: E402
from shorts_builder.rendering import fast_render, profanity  # noqa: E402
from shorts_builder.services import ai_text, heatmap  # noqa: E402
from shorts_builder.workflows.pipeline import StudioWorkflow  # noqa: E402

# Spoken over the generated video. One mild swear word is in here on purpose,
# so the profanity mute and caption censoring get exercised.
SCRIPT = [
    "Welcome back to the channel. Today we are testing the shorts builder.",
    "This is the first section of the video. It talks about red apples.",
    "Here is the second part. Green trees grow tall in the summer.",
    "Now the third section begins. Blue water flows down the river.",
    "This part is a little rude. Oh shit, I dropped my coffee again.",
    "The fifth section is about yellow bananas and a sunny beach.",
    "Number six talks about purple grapes and a quiet evening.",
    "The seventh part covers orange sunsets over the mountains.",
    "Here comes number eight. White snow falls in the winter.",
    "This is the last section. Thanks for watching, and see you soon.",
]


# ---------------------------------------------------------------- reporting
class Report:
    def __init__(self):
        self.rows = []

    def add(self, stage, status, detail=""):
        self.rows.append((stage, status, detail))
        mark = {"PASS": "[PASS]", "FAIL": "[FAIL]", "SKIP": "[SKIP]", "STUB": "[STUB]",
                "WARN": "[WARN]"}[status]
        print(f"{mark} {stage}" + (f": {detail}" if detail else ""), flush=True)

    @property
    def failed(self):
        return any(s == "FAIL" for _, s, _ in self.rows)

    def write(self, path):
        lines = ["# Smoke test report", "", f"Run at {datetime.now():%Y-%m-%d %H:%M:%S}", "",
                 "| Stage | Result | Detail |", "|---|---|---|"]
        lines += [f"| {a} | {b} | {c.replace('|', '/')} |" for a, b, c in self.rows]
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, errors="replace", **kw)


def probe(path):
    out = run(["ffprobe", "-v", "error", "-show_entries",
               "format=duration:stream=codec_type,width,height,r_frame_rate",
               "-of", "json", str(path)])
    return json.loads(out.stdout or "{}")


# ---------------------------------------------------------------- test video
def _speech_wav(text, wav):
    """Text to speech: FFmpeg's flite filter, else Windows SAPI. Returns True on success."""
    safe = re.sub(r"[^\w\s.,!?']", " ", text)
    proc = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                "-i", f"flite=text='{safe.replace(chr(39), '')}':voice=slt", "-ar", "48000",
                "-ac", "1", str(wav)])
    if proc.returncode == 0 and Path(wav).stat().st_size > 1000:
        return True
    if os.name == "nt":
        ps = ("Add-Type -AssemblyName System.Speech;"
              "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
              f"$s.SetOutputToWaveFile('{wav}');$s.Speak('{safe}');$s.Dispose()")
        proc = run(["powershell", "-NoProfile", "-Command", ps])
        return proc.returncode == 0 and Path(wav).is_file() and Path(wav).stat().st_size > 1000
    return False


def make_test_video(folder, seconds_per_part=13.0):
    """~130 s 640x360 video: ten spoken parts, a big part number on screen, a colour change per part.

    Returns (path, script_words). script_words are timings from the generator,
    used when Whisper is not available.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    colors = ["0x8B0000", "0x006400", "0x00008B", "0x8B008B", "0x8B8B00",
              "0x008B8B", "0x4B0082", "0xFF8C00", "0x2F4F4F", "0x800000"]
    parts, words, spoke = [], [], True
    for i, (sentence, color) in enumerate(zip(SCRIPT, colors)):
        wav = folder / f"part{i}.wav"
        spoke = _speech_wav(sentence, wav) and spoke
        if not wav.is_file() or wav.stat().st_size <= 1000:
            run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                 f"sine=frequency={300 + 40 * i}:duration=3", "-ar", "48000", str(wav)])
        speech = float(probe(wav).get("format", {}).get("duration") or 3.0)
        lead = 0.6
        tokens = sentence.split()
        step = min(speech, seconds_per_part - lead - 0.4) / len(tokens)
        base = i * seconds_per_part + lead
        for k, token in enumerate(tokens):
            words.append({"start": round(base + k * step, 3),
                          "end": round(base + (k + 0.85) * step, 3), "text": token})
        part = folder / f"part{i}.mp4"
        draw = (f"drawbox=x=0:y=0:w=iw:h=ih:color={color}:t=fill,"
                f"drawtext=text='PART {i + 1}':fontsize=96:fontcolor=white:"
                f"x=(w-text_w)/2:y=(h-text_h)/2-30:borderw=4:bordercolor=black,"
                f"drawtext=text='%{{pts\\:hms}}':fontsize=32:fontcolor=white:x=20:y=20")
        proc = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=30:d={seconds_per_part}",
                    "-itsoffset", str(lead), "-i", str(wav),
                    "-filter_complex", f"[0:v]{draw}[v];[1:a]apad,atrim=0:{seconds_per_part},"
                    f"aresample=48000[a]", "-map", "[v]", "-map", "[a]",
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-t", str(seconds_per_part), str(part)])
        if proc.returncode:
            # drawtext needs a font; fall back to a plain coloured part.
            proc = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", f"color=c={color}:s=640x360:r=30:d={seconds_per_part}",
                        "-itsoffset", str(lead), "-i", str(wav),
                        "-filter_complex", f"[1:a]apad,atrim=0:{seconds_per_part},aresample=48000[a]",
                        "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-t", str(seconds_per_part), str(part)])
            if proc.returncode:
                raise RuntimeError("Could not build test video: " + proc.stderr[-400:])
        parts.append(part)
    listing = folder / "parts.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    video = folder / "smoke_source.mp4"
    proc = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat",
                "-safe", "0", "-i", str(listing), "-c", "copy", str(video)])
    if proc.returncode:
        raise RuntimeError("Could not join test video: " + proc.stderr[-400:])
    return video, words, spoke


def fake_heatmap(duration, hot_seconds):
    """100 buckets like YouTube's, with peaks at `hot_seconds` (hottest first)."""
    buckets, n = [], 100
    width = duration / n
    for i in range(n):
        mid = (i + 0.5) * width
        value = 0.05
        for rank, hot in enumerate(hot_seconds):
            value += (1.0 - 0.12 * rank) * max(0.0, 1 - abs(mid - hot) / 9.0)
        buckets.append({"start_time": i * width, "end_time": (i + 1) * width,
                        "value": min(1.0, value)})
    return buckets


# ---------------------------------------------------------------- local stand-ins
def local_sections(source):
    """Replacement for heatmap.download_sections: cut the same padded ranges from a local file."""
    def download_sections(info, moments, folder, progress=None, workers=4,
                          padding=heatmap.DOWNLOAD_PADDING):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        duration = float(info["duration"])
        for index, moment in enumerate(moments):
            a = max(0.0, moment.start - padding)
            b = min(duration, moment.end + padding)
            out = folder / f"{info['id']}_sec{index}_{int(a)}.mp4"
            if not out.exists():
                proc = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                            "-ss", f"{a:.3f}", "-i", str(source), "-t", f"{b - a:.3f}",
                            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(out)])
                if proc.returncode:
                    raise RuntimeError(proc.stderr[-400:])
            moment.file, moment.file_offset = out, a
            if progress:
                progress(Progress((index + 1) / len(moments), f"Cut section {index + 1}"))
        return moments
    return download_sections


# ---------------------------------------------------------------- checks
def segment_peak_db(path, start, length):
    proc = run(["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
                "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"])
    match = re.search(r"max_volume:\s*(-?[\d.]+|-inf) dB", proc.stderr)
    if not match:
        return -999.0
    return -999.0 if match.group(1) == "-inf" else float(match.group(1))


def grab_frame(video, second, out):
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{second:.3f}",
         "-i", str(video), "-frames:v", "1", str(out)])
    return Path(out).is_file()


def contact_sheet(frames, out):
    from PIL import Image
    images = [Image.open(f).convert("RGB") for f in frames if Path(f).is_file()]
    if not images:
        return None
    w, h = 360, 640
    sheet = Image.new("RGB", (w * len(images) + 10 * (len(images) - 1), h), (20, 20, 20))
    for i, img in enumerate(images):
        sheet.paste(img.resize((w, h)), (i * (w + 10), 0))
    sheet.save(out)
    return out


# ---------------------------------------------------------------- main
def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--video", help="local video to use instead of the generated one")
    parser.add_argument("--url", help="real YouTube URL (needs network; downloads 5-8 sections)")
    parser.add_argument("--out", help="output folder (default studio_output/smoke_<time>)")
    parser.add_argument("--no-whisper", action="store_true",
                        help="don't run Whisper; use the generator's own word timings")
    parser.add_argument("--whisper-model", default="base")
    parser.add_argument("--cpu", action="store_true", help="don't try GPU encoders")
    parser.add_argument("--keep", action="store_true", help="keep the work folder")
    opts = parser.parse_args()

    report = Report()
    out = Path(opts.out or PROJECT / "studio_output" / f"smoke_{datetime.now():%Y%m%d_%H%M%S}")
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="shorts_smoke_"))
    root = work / "root"          # StudioWorkflow root: sections and caches go here
    wf = StudioWorkflow(root)
    started = time.time()

    def progress(update):
        text = str(update)
        if not hasattr(progress, "last") or progress.last != text:
            progress.last = text
            print("    ..", text, flush=True)

    # 1. tools
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        report.add("FFmpeg on PATH", "FAIL", "missing " + ", ".join(missing))
        report.write(out / "report.md")
        return 1
    report.add("FFmpeg on PATH", "PASS")
    encoder = fast_render.best_encoder(not opts.cpu)
    report.add("Encoder probe", "PASS", f"{encoder[0]} ({encoder[2]})")

    whisper_ok = False
    if not opts.no_whisper:
        try:
            import faster_whisper  # noqa: F401
            whisper_ok = True
        except ImportError:
            report.add("Whisper installed", "SKIP", "faster-whisper not installed")

    # 2. source + YouTube stand-ins
    patches = {}
    try:
        if opts.url:
            report.add("YouTube metadata/heatmap/download", "PASS", "using the real network path")
            url = opts.url
            script_words, spoke = [], True
        else:
            if opts.video:
                source, script_words, spoke = Path(opts.video).resolve(), [], True
                report.add("Test video", "PASS", f"using {source.name}")
            else:
                source, script_words, spoke = make_test_video(work / "gen")
                report.add("Test video", "PASS" if spoke else "WARN",
                           "generated with speech" if spoke else
                           "generated, but no text-to-speech found (tones only)")
            duration = float(probe(source)["format"]["duration"])
            hot = [0.62 * duration, 0.18 * duration, 0.85 * duration,
                   0.40 * duration, 0.05 * duration + 12]
            info = {"id": "smoketest", "title": "Smoke Test Video About Fruit And Weather",
                    "duration": duration, "heatmap": fake_heatmap(duration, hot)}
            url = "https://www.youtube.com/watch?v=smoketest"
            use_whisper = whisper_ok and spoke
            transcript = [] if use_whisper else script_words
            patches = {
                "fetch_info": lambda u, p=None: info,
                "fetch_transcript": lambda i, p=None: (
                    (transcript, "Smoke test script timings") if transcript else ([], None)),
                "download_sections": local_sections(source),
            }
            for name, fn in patches.items():
                patches[name] = (getattr(heatmap, name), fn)
                setattr(heatmap, name, fn)
            report.add("YouTube metadata/heatmap/download", "STUB",
                       "offline stand-ins (fake heatmap, sections cut locally)")
            if not transcript and not use_whisper:
                report.add("Transcript", "WARN", "no speech and no script timings")

        # 3. prepare: heatmap pick, snap, sections, transcript, captions
        t = time.time()
        try:
            project = wf.auto_prepare(url, progress, whisper_model=opts.whisper_model)
        except Exception as exc:
            report.add("auto_prepare (pick, snap, sections, transcript, hooks)", "FAIL",
                       f"{type(exc).__name__}: {exc}")
            traceback.print_exc()
            report.write(out / "report.md")
            return 1
        report.add("auto_prepare (pick, snap, sections, transcript, hooks)", "PASS",
                   f"{len(project.candidates)} candidates in {time.time() - t:.0f}s, "
                   f"transcript: {project.transcript_source}")

        sel = project.selected
        ok = (len(sel) == 5 and sorted(m.rank for m in sel) == [1, 2, 3, 4, 5]
              and all(m.file and Path(m.file).is_file() for m in sel))
        report.add("Five ranked clips with files", "PASS" if ok else "FAIL",
                   ", ".join(f"#{m.rank} {m.start:.1f}-{m.end:.1f}s ({m.duration:.1f}s)"
                             for m in sorted(sel, key=lambda m: m.rank)))
        overlaps = [(a.rank, b.rank) for a in sel for b in sel
                    if a.rank < b.rank and a.start < b.end and b.start < a.end]
        too_long = [m.rank for m in sel if m.duration > heatmap.MAX_CLIP_SECONDS + 0.01
                    or m.duration < 3]
        report.add("Clip boundaries", "FAIL" if overlaps or too_long else "PASS",
                   (f"overlapping ranks {overlaps} " if overlaps else "") +
                   (f"bad length ranks {too_long}" if too_long else "no overlaps, all < 30s"))

        mid_word = [m.rank for m in sel for edge in (m.start, m.end)
                    if any(w["start"] + 0.02 < edge < w["end"] - 0.02 for w in m.words)]
        report.add("Clip edges fall between words", "FAIL" if mid_word else "PASS",
                   f"cuts through a word in ranks {sorted(set(mid_word))}" if mid_word else "")
        no_words = [m.rank for m in sel if not m.local_words()]
        report.add("Spoken captions (word timings per clip)",
                   "PASS" if not no_words else ("WARN" if not spoke else "FAIL"),
                   f"{sum(len(m.local_words()) for m in sel)} words"
                   + (f"; none for ranks {no_words}" if no_words else ""))
        bad_times = [m.rank for m in sel for w in m.local_words()
                     if not (0 <= w["start"] <= w["end"] <= m.duration + 0.01)]
        report.add("Caption timings inside clips", "FAIL" if bad_times else "PASS",
                   f"out of range in ranks {sorted(set(bad_times))}" if bad_times else "")
        if script_words and whisper_ok and spoke and not opts.video:
            # Whisper output vs. what we actually said: timings should land near the script.
            drift = []
            for m in sel:
                for w in m.local_words():
                    g = w["start"] + m.start
                    near = min(script_words, key=lambda s: abs(s["start"] - g))
                    drift.append(abs(near["start"] - g))
            if drift:
                mean = sum(drift) / len(drift)
                report.add("Whisper timing vs. script", "PASS" if mean < 1.0 else "FAIL",
                           f"mean offset {mean:.2f}s over {len(drift)} words")

        has_key = bool(ai_text.api_key())
        fallback = ("local fallback (AI captions failed)" if has_key
                    else "local fallback (no OPENROUTER_API_KEY)")
        report.add("Hook title + captions", "PASS" if project.title and all(
            m.caption for m in sel) else "FAIL",
            f"'{project.title}' by {project.model or fallback}")
        if project.model:
            report.add("AI captions (OpenRouter)", "PASS", project.model)
        elif has_key:
            report.add("AI captions (OpenRouter)", "FAIL",
                       "key is set but every model failed; see the progress log above")
        else:
            report.add("AI captions (OpenRouter)", "SKIP", "no OPENROUTER_API_KEY set")

        # 4. render
        t = time.time()
        render_dir = out / "render"
        try:
            final = wf.auto_render(project, progress, output_folder=render_dir) if not opts.cpu \
                else fast_render.render_short(wf.rank_selected(project), project.title,
                                              render_dir, progress, allow_hardware=False)
        except Exception as exc:
            report.add("Render", "FAIL", f"{type(exc).__name__}: {str(exc)[-300:]}")
            traceback.print_exc()
            report.write(out / "report.md")
            return 1
        report.add("Render", "PASS", f"{final.name} in {time.time() - t:.0f}s")

        # 5. verify output
        info_out = probe(final)
        streams = info_out.get("streams", [])
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        got = float(info_out.get("format", {}).get("duration") or 0)
        expected = sum(m.duration for m in sel)
        report.add("Output is 1080x1920 with audio",
                   "PASS" if (video.get("width"), video.get("height")) == (1080, 1920)
                   and has_audio else "FAIL",
                   f"{video.get('width')}x{video.get('height')} {video.get('r_frame_rate')}, "
                   f"audio={has_audio}")
        report.add("Output duration", "PASS" if abs(got - expected) < 1.0 else "FAIL",
                   f"{got:.2f}s, clips add up to {expected:.2f}s")
        meta = json.loads((render_dir / "short.json").read_text(encoding="utf-8"))
        report.add("short.json", "PASS" if len(meta.get("clips", [])) == 5 else "FAIL")

        # where each rank plays in the final video
        by_rank = {m.rank: m for m in sel}
        offsets, cursor = {}, 0.0
        for rank in fast_render.PLAY_ORDER:
            offsets[rank] = cursor
            cursor += by_rank[rank].duration

        muted, checked = [], 0
        for m in sel:
            for a, b in profanity.mute_intervals(m.local_words()):
                checked += 1
                pad = min(0.1, (b - a) / 4)  # parts drift a few ms each when joined
                peak = segment_peak_db(final, offsets[m.rank] + a + pad, max(0.05, b - a - 2 * pad))
                muted.append(peak)
        if checked:
            report.add("Profanity muted", "PASS" if max(muted) < -40 else "FAIL",
                       f"{checked} span(s), loudest {max(muted):.0f} dB")
        else:
            report.add("Profanity muted", "SKIP", "no profane word landed in the chosen clips")

        frames = []
        for rank in fast_render.PLAY_ORDER:
            m = by_rank[rank]
            spoken = m.local_words()
            mid = spoken[len(spoken) // 2] if spoken else None
            at = (mid["start"] + mid["end"]) / 2 if mid else m.duration / 2
            f = out / f"frame_rank{rank}.png"
            if grab_frame(final, offsets[rank] + at, f):
                frames.append(f)
        sheet = contact_sheet(frames, out / "frames_contact_sheet.png")
        report.add("Frames saved", "PASS" if len(frames) == 5 else "FAIL",
                   f"{len(frames)} frames + {sheet.name if sheet else 'no sheet'}")
        (out / "clips.json").write_text(json.dumps([{
            "rank": m.rank, "start": m.start, "end": m.end, "caption": m.caption,
            "words": m.local_words()} for m in sorted(sel, key=lambda m: m.rank)], indent=2),
            encoding="utf-8")
    finally:
        for name, pair in patches.items():
            if isinstance(pair, tuple):
                setattr(heatmap, name, pair[0])
        if not opts.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print("Work files kept in", work)

    report.add("Total time", "PASS", f"{time.time() - started:.0f}s")
    report.write(out / "report.md")
    print("\nResults in", out)
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
