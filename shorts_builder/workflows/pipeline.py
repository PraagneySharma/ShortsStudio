"""High-level operations shared by UI and future CLI/batch integrations.

The workflow layer coordinates services; it doesn't own widgets or credentials.
No download or publish occurs implicitly when analyzing or rendering.
"""
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from ..config import ROOT, AnalysisSettings
from ..models import Progress
from ..processing.boundaries import analyze_video
from ..processing.smart import analyze_smart
from ..processing.feedback import FeedbackStore
from ..processing.clips import split_video
from ..rendering.top_five import render_top_five
from ..processing.preview import capture_frame, play_excerpt
from ..processing.scene_cuts import detect_cuts
from ..services.discovery import search_youtube, download_video
from ..services.publishing import upload_video
from ..services import heatmap, ai_text


MAX_SHORT_SECONDS = 58.0     # YouTube blocks a claimed Short worldwide once it is over 60s


@dataclass
class AutoProject:
    """A video's most-replayed candidates, ready for review and rendering."""
    url: str
    video_id: str
    video_title: str
    duration: float
    candidates: list            # Moments by heat, the first `clips` are selected
    selected: list = field(default_factory=list)
    title: str = ""
    transcript_source: str | None = None
    model: str | None = None
    channel: str = ""           # YouTube channel name (uploader), "" if unknown
    music_spans: list = field(default_factory=list)  # (start, end) the captions mark as music
    clips: int = 5              # clips in the Short; with four, the list's #1 stays empty
    music_credit: str = ""      # attribution for the royalty-free track, if it needs one


def _stage(progress, lo, hi):
    """Map a sub-step's 0..1 progress into [lo, hi] of the whole job."""
    if not progress:
        return None
    last = [lo]

    def report(update):
        if isinstance(update, Progress):
            last[0] = lo + (hi - lo) * max(0.0, min(1.0, update.fraction))
            progress(Progress(last[0], update.text))
        else:
            progress(Progress(last[0], str(update)))
    return report


class StudioWorkflow:
    def __init__(self, root: Path = ROOT):
        self.root = Path(root)

    def search(self, query: str, limit: int = 12):
        return search_youtube(query, limit=limit)

    def download(self, url: str, output_dir=None, progress=None):
        return download_video(url, output_dir or self.root / "source_videos", progress=progress)

    def analyze(self, filename, minimum=5, target=15, maximum=35, progress=None,
                *, mode="fast", use_cloud=False, whisper_model="small"):
        settings = AnalysisSettings(minimum, target, maximum)
        settings.validate()
        if mode == "fast":
            return analyze_video(filename, minimum, target, maximum, progress)
        if mode == "smart":
            return analyze_smart(
                filename, minimum, target, maximum, progress,
                use_cloud=use_cloud, whisper_model=whisper_model,
                cache_root=self.root)
        raise ValueError("Detection mode must be 'fast' or 'smart'.")

    def record_boundary_feedback(self, source, second, evidence, accepted):
        """Capture review corrections locally; never auto-publish them."""
        return FeedbackStore(self.root).record(source, second, evidence, accepted)

    def export(self, filename, cuts, destination=None, progress=None):
        destination = destination or (self.root / "studio_output" / Path(filename).stem)
        return split_video(filename, cuts, destination, progress)

    # ------------------------------------------------ heatmap Top 5
    def auto_prepare(self, url, progress=None, *, api_key=None, model=None,
                     candidates=8, whisper_model="base", clip_seconds=None, guidance="",
                     clips=5):
        """Find the most replayed moments, download only them and write captions.

        `clip_seconds` is the target length of each clip (default 24s) and
        `guidance` is what the weekly review learned, passed to the caption writer.

        With `clips=4` the Short stays under MAX_SHORT_SECONDS and its clips are
        ranked 5 to 2, so the list's #1 is never filled in.

        Raises heatmap.NoHeatmapError when YouTube has no replay data, so the
        caller can skip the video.
        """
        info = heatmap.fetch_info(url, _stage(progress, 0.0, 0.05))
        buckets = heatmap.heatmap_of(info)
        if not buckets:
            raise heatmap.NoHeatmapError(
                "YouTube has no 'most replayed' data for this video "
                "(usually it is too new or has too few views). Skipped.")
        duration = float(info.get("duration") or buckets[-1][1])
        target = float(clip_seconds or heatmap.TARGET_CLIP_SECONDS)
        min_len = heatmap.MIN_CLIP_SECONDS
        max_len = min(heatmap.MAX_CLIP_SECONDS, max(min_len + 2, target + 5))
        if clips < 5:
            target = min(target, MAX_SHORT_SECONDS / clips)
            min_len = min(min_len, target - 2)
            max_len = min(target + 2.5, MAX_SHORT_SECONDS / clips)
        moments = heatmap.pick_moments(buckets, duration, count=candidates, length=target)
        if len(moments) < clips:
            raise heatmap.NoHeatmapError(f"This video is too short for {clips} separate clips. Skipped.")
        words, source = heatmap.fetch_transcript(info, _stage(progress, 0.05, 0.08))
        for moment in moments:
            moment.words = words
            heatmap.snap_to_speech(moment, words, duration, max_len=max_len, min_len=min_len)
        heatmap.resolve_overlaps(moments)
        folder = self.root / "source_videos" / "sections"
        heatmap.download_sections(info, moments, folder, _stage(progress, 0.08, 0.78))
        moments = self.split_at_scene_cuts(moments, buckets, duration,
                                           _stage(progress, 0.78, 0.8))
        project = AutoProject(url, info.get("id") or "", info.get("title") or "Untitled",
                              duration, moments, moments[:clips], transcript_source=source, clips=clips,
                              channel=info.get("channel") or info.get("uploader") or "",
                              music_spans=info.get("music_spans") or [])
        if not words:
            project.transcript_source = "Whisper (on this computer)"
            for index, moment in enumerate(project.selected):
                if progress:
                    progress(Progress(0.8 + 0.12 * index / clips,
                                      f"Transcribing clip {index + 1}/{clips} on this computer"))
                self.transcribe_moment(moment, duration, whisper_model, max_len=max_len,
                                       min_len=min_len)
        self.write_captions(project, _stage(progress, 0.92, 1.0), api_key=api_key, model=model,
                            guidance=guidance)
        return project

    @staticmethod
    def split_at_scene_cuts(moments, buckets, duration, progress=None):
        """Trim each clip to one continuous scene so compilations don't show
        extra mini-clips. Clips with no long enough scene go to the end of the
        list and are only used when fewer than five clips are left."""
        from concurrent.futures import ThreadPoolExecutor
        if progress:
            progress(Progress(0.0, "Checking clips for scene cuts"))

        def check(moment):
            if not moment.file:
                return []
            return detect_cuts(moment.file, moment.file_offset)

        with ThreadPoolExecutor(max_workers=4) as pool:
            all_cuts = list(pool.map(check, moments))
        kept, spare = [], []
        for moment, cuts in zip(moments, all_cuts):
            file_end = min(duration, moment.end + heatmap.DOWNLOAD_PADDING)
            (kept if heatmap.trim_to_scene(moment, cuts, buckets, file_end) else spare).append(moment)
        kept.sort(key=lambda m: -m.heat)
        if progress:
            trimmed = sum(1 for m, c in zip(moments, all_cuts) if c)
            progress(Progress(1.0, f"Scene check done ({trimmed} clip(s) had cuts nearby)"))
        return kept + spare

    def transcribe_moment(self, moment, duration, whisper_model="base",
                          max_len=heatmap.MAX_CLIP_SECONDS, min_len=heatmap.MIN_CLIP_SECONDS):
        """Local Whisper on just this section, when YouTube had no captions."""
        if moment.words or not moment.file:
            return moment
        from ..processing.transcript import transcribe_video
        data = transcribe_video(moment.file, model=whisper_model, cache_root=self.root)
        moment.words = [{"start": w["start"] + moment.file_offset,
                         "end": w["end"] + moment.file_offset,
                         "text": w["text"]} for w in data.get("words", [])]
        file_end = moment.file_offset + (moment.end - moment.start) + 2 * heatmap.DOWNLOAD_PADDING
        heatmap.snap_to_speech(moment, moment.words, min(duration, file_end), max_len=max_len,
                               min_len=min_len)
        moment.start = max(moment.start, moment.file_offset)
        heatmap.keep_in_scene(moment)
        return moment

    @staticmethod
    def rank_selected(project):
        """Rank the chosen clips by replay heat: 1 is the most replayed (2 with four clips)."""
        project.selected.sort(key=lambda m: -m.heat)
        for rank, moment in enumerate(project.selected, start=6 - project.clips):
            moment.rank = rank
        return project.selected

    def write_captions(self, project, progress=None, *, api_key=None, model=None, guidance=""):
        self.rank_selected(project)
        for moment in project.selected:
            self.transcribe_moment(moment, project.duration)
        heatmap.resolve_overlaps(project.selected)
        title, captions, used = ai_text.write_hooks(
            # The writer always counts from 1, whatever number the Short shows.
            project.video_title, [replace(m, rank=i) for i, m in enumerate(project.selected, 1)],
            channel=project.channel,
            key=api_key, model=model, progress=progress, guidance=guidance)
        project.title, project.model = title, used
        for moment, caption in zip(project.selected, captions):
            moment.caption = caption
        if progress:
            progress(Progress(1.0, f"Captions written by {used}" if used else
                              "Simple captions added (no AI key or model available)"))
        return project

    def auto_render(self, project, progress=None, output_folder=None):
        if len(project.selected) != project.clips:
            raise ValueError(f"Choose exactly {project.clips} clips.")
        if not project.title.strip() or not all(m.caption.strip() for m in project.selected):
            raise ValueError("Every clip needs a caption, and the Short needs a title.")
        self.rank_selected(project)
        for moment in project.selected:
            self.transcribe_moment(moment, project.duration)
        heatmap.resolve_overlaps(project.selected)
        if project.clips < 5:
            for moment in project.selected:
                moment.end = min(moment.end, moment.start + MAX_SHORT_SECONDS / project.clips)
        from ..rendering.fast_render import render_short
        folder = output_folder or (self.root / "studio_output" /
                                   f"top5_{project.video_id}_{datetime.now():%Y%m%d_%H%M%S}")
        return render_short(project.selected, project.title, folder, progress)

    def render(self, clips_folder, output_folder, progress=None):
        return render_top_five(clips_folder, output_folder, progress)

    def capture_preview(self, filename, at_seconds, destination):
        return capture_frame(filename, at_seconds, destination)

    def play_preview(self, filename, at_seconds, length=10.0):
        return play_excerpt(filename, at_seconds, length)

    def publish(self, filename, title, description, client_file,
                privacy="private", made_for_kids=False, progress=None):
        return upload_video(filename, title, description, client_file,
                            privacy=privacy, made_for_kids=made_for_kids, progress=progress)
