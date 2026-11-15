"""High-level operations shared by UI and future CLI/batch integrations.

The workflow layer coordinates services; it doesn't own widgets or credentials.
No download or publish occurs implicitly when analyzing or rendering.
"""
from pathlib import Path

from ..config import ROOT, AnalysisSettings
from ..processing.boundaries import analyze_video
from ..processing.smart import analyze_smart
from ..processing.feedback import FeedbackStore
from ..processing.clips import split_video
from ..rendering.top_five import render_top_five
from ..processing.preview import capture_frame, play_excerpt
from ..services.discovery import search_youtube, download_video
from ..services.publishing import upload_video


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
