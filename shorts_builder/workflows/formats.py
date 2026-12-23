"""One-clip Short workflows for the extra channels.

They follow the same contract as StudioWorkflow's Top 5 path, so the daily
Runner can use them unchanged: `auto_prepare(url)` returns a project with
`selected`/`candidates`, `title_for(project, candidate)` names it, and
`auto_render(project)` returns the finished MP4.
"""
from __future__ import annotations

import zlib
from datetime import datetime

from ..services import ai_text, heatmap
from .pipeline import AutoProject, StudioWorkflow

PADDING = 5.0     # downloaded either side of the clip, so cuts can move to pauses


class OneClipWorkflow(StudioWorkflow):
    """The single most replayed stretch of a video, cut on pauses in speech."""

    kind = "moment"            # caption style for ai_text.write_single_title
    target_seconds = 24.0
    min_seconds = 12.0
    max_seconds = 29.0

    def auto_prepare(self, url, progress=None, *, whisper_model="base", clip_seconds=None,
                     guidance="", **_ignored):
        """`clip_seconds` (the weekly review's length test) replaces the usual target."""
        target = float(clip_seconds or self.target_seconds)
        info = heatmap.fetch_info(url)
        buckets = heatmap.heatmap_of(info)
        if not buckets:
            raise heatmap.NoHeatmapError(
                "YouTube has no 'most replayed' data for this video. Skipped.")
        duration = float(info.get("duration") or buckets[-1][1])
        if duration < self.min_seconds + 20:
            raise heatmap.NoHeatmapError("This video is too short for a clip. Skipped.")
        moments = heatmap.pick_moments(buckets, duration, count=1,
                                       length=min(target, duration))
        if not moments:
            raise heatmap.NoHeatmapError("No replayed moment was found. Skipped.")
        moment = moments[0]
        words, source = heatmap.fetch_transcript(info)
        moment.words = words
        self._snap(moment, duration)
        heatmap.download_sections(info, [moment], self.root / "source_videos" / "sections",
                                  padding=PADDING)
        if not words:
            source = "Whisper (on this computer)"
            self._transcribe(moment, duration, whisper_model)
        moment.rank, moment.caption = 1, ""
        project = AutoProject(url, info.get("id") or "", info.get("title") or "Untitled",
                              duration, [moment], [moment], transcript_source=source,
                              channel=info.get("channel") or info.get("uploader") or "",
                              music_spans=info.get("music_spans") or [])
        project.guidance = guidance
        return project

    def _snap(self, moment, duration):
        heatmap.snap_to_speech(moment, moment.words, duration, max_len=self.max_seconds,
                               min_len=self.min_seconds, reach=4.0)

    def _transcribe(self, moment, duration, whisper_model):
        from ..processing.transcript import transcribe_video
        data = transcribe_video(moment.file, model=whisper_model, cache_root=self.root)
        moment.words = [{"start": w["start"] + moment.file_offset,
                         "end": w["end"] + moment.file_offset, "text": w["text"]}
                        for w in data.get("words", [])]
        file_end = min(duration, moment.end + PADDING)
        self._snap(moment, file_end)
        moment.start = max(moment.start, moment.file_offset)
        moment.end = min(moment.end, file_end)

    def title_for(self, project, candidate):
        moment = project.selected[0]
        title, used = ai_text.write_single_title(
            self.kind, project.video_title, moment.text(2500),
            name=candidate.get("name") or "", seed=project.video_id,
            guidance=getattr(project, "guidance", ""))
        project.model = used
        return title

    def _folder(self, project, prefix):
        return (self.root / "studio_output" /
                f"{prefix}_{project.video_id}_{datetime.now():%Y%m%d_%H%M%S}")


class SpeechWorkflow(OneClipWorkflow):
    """Motivational / philosophical speech: longer clips that finish the thought."""

    kind = "speech"
    target_seconds = 42.0
    min_seconds = 25.0
    max_seconds = 58.0

    def title_for(self, project, candidate):
        project.speaker = candidate.get("name") or ""
        return super().title_for(project, candidate)

    def auto_render(self, project, progress=None, output_folder=None):
        from ..rendering.formats import render_speech
        return render_speech(project.selected[0], project.title,
                             output_folder or self._folder(project, "speech"), progress,
                             speaker=getattr(project, "speaker", ""))


class SplitScreenWorkflow(OneClipWorkflow):
    """A funny moment on top, one of our own animations underneath."""

    def __init__(self, root, sim="ring_escape"):
        super().__init__(root)
        self.sim = sim

    def auto_render(self, project, progress=None, output_folder=None):
        from ..rendering.formats import render_split
        seed = zlib.crc32(project.video_id.encode("utf-8"))
        return render_split(project.selected[0], project.title,
                            output_folder or self._folder(project, "split"), progress,
                            sim=self.sim, seed=seed)


def workflow_for(config, root):
    """The workflow for a channel's `format`: top5 (default), speech or split."""
    layout = (config.get("format") or "top5").lower()
    if layout == "top5":
        return StudioWorkflow(root)
    if layout == "speech":
        return SpeechWorkflow(root)
    if layout == "split":
        return SplitScreenWorkflow(root, config.get("animation") or "ring_escape")
    raise ValueError(f"Unknown format {layout!r}; use top5, speech or split.")
