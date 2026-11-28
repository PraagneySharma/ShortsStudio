"""Tests for YouTube downloader configuration and actionable errors."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

import yt_dlp
from shorts_builder.services.discovery import (
    VideoDownloadError, _error_message, _js_runtime_options,
    download_video,
)


class YtDlpRuntimeTests(TestCase):
    @patch("shorts_builder.services.discovery.shutil.which")
    def test_node_used_when_deno_unavailable(self, which):
        which.side_effect = lambda name: r"C:\Program Files\nodejs\node.exe" if name == "node" else None
        self.assertEqual(_js_runtime_options(), {"js_runtimes": {"node": {}}})

    @patch("shorts_builder.services.discovery.shutil.which")
    def test_deno_preferred_when_available(self, which):
        which.side_effect = lambda name: name
        self.assertEqual(_js_runtime_options(), {"js_runtimes": {"deno": {}}})

    def test_403_error_is_actionable(self):
        error = _error_message(Exception("unable to download video data: HTTP Error 403: Forbidden"))
        self.assertIn("HTTP 403", error)
        self.assertIn("local video", error)

    def test_authorization_error_is_actionable(self):
        error = _error_message(Exception("Sign in to confirm you're not a bot"))
        self.assertIn("authorization", error)


class DownloadServiceTests(TestCase):
    @patch("yt_dlp.YoutubeDL")
    def test_successful_download_passes_js_config_progress_and_finds_file(self, downloader):
        with TemporaryDirectory() as directory:
            result = Path(directory) / "owned_source.mp4"
            result.write_bytes(b"data")
            handler = MagicMock()
            handler.__enter__.return_value = handler
            handler.extract_info.return_value = {"id": "abc123", "title": "owned_source", "ext": "mp4"}
            handler.prepare_filename.return_value = str(result)
            downloader.return_value = handler
            updates = []
            with patch("shorts_builder.services.discovery.shutil.which",
                       side_effect=lambda executable: executable if executable == "node" else None):
                path = download_video("https://www.youtube.com/watch?v=abc123",
                                      directory, progress=updates.append)
            self.assertEqual(path, result)
            configuration = downloader.call_args.args[0]
            self.assertEqual(configuration["js_runtimes"], {"node": {}})
            self.assertEqual(configuration["retries"], 3)
            configuration["progress_hooks"][0]({"status": "downloading",
                                                 "total_bytes": 100,
                                                 "downloaded_bytes": 50})
            self.assertTrue(any("50%" in str(text) for text in updates))
            self.assertTrue(any("saved successfully" in str(text) for text in updates))

    @patch("yt_dlp.YoutubeDL")
    def test_403_from_youtube_returns_helpful_error(self, downloader):
        with TemporaryDirectory() as directory:
            handler = MagicMock()
            handler.__enter__.return_value = handler
            handler.extract_info.side_effect = yt_dlp.utils.DownloadError(
                "unable to download video data: HTTP Error 403: Forbidden"
            )
            downloader.return_value = handler
            with self.assertRaises(VideoDownloadError) as exc:
                download_video("https://youtu.be/abc123", directory)
            self.assertIn("playback verification", str(exc.exception))

    @patch("yt_dlp.YoutubeDL")
    def test_unauthorized_hosts_are_rejected_before_network(self, downloader):
        with TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                download_video("https://youtube.com.evil.invalid/watch?v=x", directory)
        downloader.assert_not_called()
