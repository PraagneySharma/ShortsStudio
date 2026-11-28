"""Search YouTube and download user-approved source videos with useful diagnostics."""
from pathlib import Path
from urllib.parse import urlparse
import re
import shutil

from ..models import Progress


class VideoDownloadError(RuntimeError):
    """A media download failed with an actionable, user-facing message."""


class _DownloadLogger:
    def __init__(self, progress):
        self.progress = progress

    def debug(self, message):
        # Never forward verbose debug logs: they can contain signed stream URLs.
        return None

    def warning(self, message):
        if self.progress and "PO Token" in str(message):
            self.progress("YouTube requests additional playback verification.")

    def error(self, message):
        return None


def _js_runtime_options():
    """Enable a JavaScript runtime needed by recent yt-dlp YouTube extractors."""
    if shutil.which("deno"):
        return {"js_runtimes": {"deno": {}}}
    if shutil.which("node"):
        return {"js_runtimes": {"node": {}}}
    return {}


def _error_message(exc):
    message = str(exc)
    if re.search(r"HTTP Error 403|403:\s*Forbidden", message, re.IGNORECASE):
        return (
            "YouTube rejected the video stream (HTTP 403). "
            "The stream may require additional playback verification, "
            "or the video/account/network may be restricted. "
            "Make sure yt-dlp and its EJS component are up to date. "
            "If it persists, try another authorized source or import "
            "a local video that you have permission to use."
        )
    if any(term in message.lower() for term in
           ("sign in to confirm", "login required", "members-only",
            "private video", "age-restricted")):
        return (
            "This YouTube video requires account authorization or is restricted. "
            "The studio cannot download it without appropriate access. "
            "Choose another source or import an authorized local video."
        )
    return message


def search_youtube(query, limit=12):
    """Retrieve public video metadata using yt-dlp's search extractor."""
    import yt_dlp
    if not query.strip():
        raise ValueError("Enter a subject to search.")
    with yt_dlp.YoutubeDL({
        "extract_flat": "in_playlist",
        "skip_download": True,
        "quiet": True, "no_warnings": True,
        "socket_timeout": 15, "ignoreerrors": True,
        **_js_runtime_options(),
    }) as dl:
        info = dl.extract_info(f"ytsearch{max(1, min(25, limit))}:{query.strip()}",
                               download=False)
    videos = []
    for item in (info or {}).get("entries", []):
        if not item or not item.get("id"):
            continue
        videos.append({"title": item.get("title") or "Untitled",
                       "channel": item.get("channel") or item.get("uploader") or "Unknown",
                       "duration": item.get("duration"),
                       "url": "https://www.youtube.com/watch?v=" + str(item["id"])})
    return videos


def _check_youtube_url(url):
    host = (urlparse(url).hostname or "").lower()
    if host not in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}:
        raise ValueError("Expected a YouTube URL.")


def download_video(url, output_dir, progress=None):
    """Download a user-selected video following explicit confirmation of reuse rights."""
    import yt_dlp

    _check_youtube_url(url)

    if progress:
        progress(f"Starting download with yt-dlp {yt_dlp.version.__version__}…")
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    before = set(folder.iterdir())
    last_percentage = -1

    def on_progress(update):
        nonlocal last_percentage
        if not progress or update.get("status") != "downloading":
            return
        total = update.get("total_bytes") or update.get("total_bytes_estimate")
        received = update.get("downloaded_bytes", 0)
        if total:
            percentage = min(100, int(received * 100 / total))
            if percentage != last_percentage:
                last_percentage = percentage
                progress(Progress(received / total, "Downloading video"))

    options = {
        "outtmpl": str(folder / "%(title).100B_%(id)s.%(ext)s"),
        "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True, "no_warnings": False,
        "continuedl": True, "overwrites": False, "restrictfilenames": True,
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 3,
        "logger": _DownloadLogger(progress),
        "progress_hooks": [on_progress],
        **_js_runtime_options(),
    }
    try:
        with yt_dlp.YoutubeDL(options) as dl:
            info = dl.extract_info(url, download=True)
            if info is None:
                raise VideoDownloadError("YouTube returned no video metadata.")
            original = Path(dl.prepare_filename(info))
    except yt_dlp.utils.DownloadError as exc:
        raise VideoDownloadError(_error_message(exc)) from exc

    alternatives = [original, original.with_suffix(".mp4")]
    alternatives.extend(
        sorted((p for p in folder.iterdir()
                if p not in before and p.suffix.lower() in {".mp4", ".mkv", ".webm"}),
               key=lambda p: p.stat().st_mtime, reverse=True)
    )
    for candidate in alternatives:
        if candidate.is_file():
            if progress:
                progress("Source video saved successfully.")
            return candidate
    raise VideoDownloadError("The download finished but no finished video file was found.")
