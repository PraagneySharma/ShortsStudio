"""Dependency-boundary tests for the modular Shorts Studio."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_builder.config import AnalysisSettings, EncodingSettings
from shorts_builder.processing import clips, preview
from shorts_builder.services.discovery import download_video
from shorts_builder.services.publishing import upload_video
from shorts_builder.workflows.pipeline import StudioWorkflow


class PackageLayoutTests(unittest.TestCase):
    def test_renderer_and_workflow_live_in_package(self):
        from shorts_builder.rendering.top_five import render_top_five
        from shorts_builder.workflows.pipeline import StudioWorkflow
        self.assertTrue(callable(render_top_five))
        self.assertTrue(callable(StudioWorkflow))

    def test_application_entry_point_exists(self):
        from shorts_builder.ui.app import Studio
        from shorts_builder import __main__
        self.assertTrue(callable(Studio))
        self.assertTrue(callable(__main__.main))

    def test_renderer_sources_and_licensed_fonts_are_packaged_together(self):
        from shorts_builder.config import ROOT
        from shorts_builder.rendering.compiler import SimpleVideoCompiler, FONT_ROOT
        self.assertTrue(callable(SimpleVideoCompiler))
        self.assertEqual(FONT_ROOT, ROOT / "assets" / "fonts")
        self.assertTrue((FONT_ROOT / "OFL.txt").is_file())
        self.assertTrue((FONT_ROOT / "static" / "Montserrat-Black.ttf").is_file())

    def test_no_obsolete_launch_scripts_in_active_root(self):
        from shorts_builder.config import ROOT
        for old_name in ("studio_gui.py", "studio_services.py",
                         "youtube_publisher.py", "TheYoutubeShortsBuilder_gui.py"):
            self.assertFalse((ROOT / old_name).exists(), old_name)


class SettingsTests(unittest.TestCase):
    def test_valid_defaults(self):
        AnalysisSettings().validate()
        EncodingSettings().validate()

    def test_invalid_detection_ranges(self):
        for values in ((1, 5, 10), (10, 9, 20), (5, 15, 10)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                AnalysisSettings(*values).validate()

    def test_encoding_rejects_bad_values(self):
        with self.assertRaises(ValueError):
            EncodingSettings(crf=60).validate()
        with self.assertRaises(ValueError):
            EncodingSettings(preset="invalid").validate()


class PackagedPathsTests(unittest.TestCase):
    def test_built_app_uses_project_folders_not_dist(self):
        from shorts_builder import config
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "docs").mkdir()
            (project / "docs" / "USER_GUIDE.md").write_text("project", encoding="utf-8")
            executable = project / "dist" / "ShortsStudio" / "Shorts Studio.exe"
            with patch.object(config.sys, "frozen", True, create=True):
                with patch.object(config.sys, "executable", str(executable)):
                    self.assertEqual(config._data_root(), project.resolve())

    def test_portable_app_uses_user_videos_folder(self):
        from shorts_builder import config
        with tempfile.TemporaryDirectory() as tmp:
            executable = Path(tmp) / "Portable Studio" / "Shorts Studio.exe"
            with patch.object(config.sys, "frozen", True, create=True):
                with patch.object(config.sys, "executable", str(executable)):
                    self.assertEqual(
                        config._data_root(),
                        Path.home() / "Videos" / "Shorts Studio")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = StudioWorkflow(Path("fixture_workspace"))

    @patch("shorts_builder.workflows.pipeline.search_youtube")
    def test_search_delegates(self, mocked):
        mocked.return_value = [{"title": "test"}]
        self.assertEqual(len(self.workflow.search("funny clips")), 1)
        mocked.assert_called_once_with("funny clips", limit=12)

    @patch("shorts_builder.workflows.pipeline.download_video")
    def test_download_uses_workspace_source_directory(self, mocked):
        self.workflow.download("https://www.youtube.com/watch?v=test")
        args, _ = mocked.call_args
        self.assertEqual(args[1], Path("fixture_workspace/source_videos"))

    @patch("shorts_builder.workflows.pipeline.analyze_video")
    def test_invalid_analysis_never_invokes_ffmpeg(self, mocked):
        with self.assertRaises(ValueError):
            self.workflow.analyze("input.mp4", minimum=30, target=10, maximum=20)
        mocked.assert_not_called()

    @patch("shorts_builder.workflows.pipeline.analyze_video")
    def test_valid_analysis_delegates(self, mocked):
        mocked.return_value = (25.0, [], [])
        self.assertEqual(self.workflow.analyze("input.mp4", 5, 10, 20),
                         (25.0, [], []))
        mocked.assert_called_once()

    @patch("shorts_builder.workflows.pipeline.split_video")
    def test_export_infers_safe_project_output(self, mocked):
        self.workflow.export("folder/clip.mp4", [12.5])
        self.assertEqual(mocked.call_args.args[2],
                         Path("fixture_workspace/studio_output/clip"))

    @patch("shorts_builder.workflows.pipeline.render_top_five")
    def test_render_delegates_to_existing_compiler(self, mocked):
        self.workflow.render("clips", "output")
        mocked.assert_called_once_with("clips", "output", None)

    @patch("shorts_builder.workflows.pipeline.upload_video")
    def test_upload_is_explicit_and_delegated(self, mocked):
        self.workflow.publish("video.mp4", "Title", "Description",
                              "client.json", "private", False)
        mocked.assert_called_once_with(
            "video.mp4", "Title", "Description", "client.json",
            privacy="private", made_for_kids=False, progress=None)

    def test_rejects_unapproved_host(self):
        with self.assertRaises(ValueError):
            download_video("https://example.com/123", ".")


class PublisherValidationTests(unittest.TestCase):
    def test_upload_rejects_wrong_visibility_without_login(self):
        with self.assertRaises(ValueError):
            upload_video("not-there.mp4", "Title", "", "not-there.json",
                         privacy="everyone")

    def test_upload_requires_existing_files_without_login(self):
        with self.assertRaises(FileNotFoundError):
            upload_video("not-there.mp4", "Title", "", "not-there.json")


class ClipCommandTests(unittest.TestCase):
    def test_custom_settings_propagate_to_ffmpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("shorts_builder.processing.clips.probe_video",
                       return_value=(10.0, False)):
                with patch("shorts_builder.processing.clips.run") as run:
                    run.return_value.returncode = 0
                    clips.split_video("not-required.mp4", [], tmp,
                                      encoding=EncodingSettings(preset="fast", crf=18))
                    command = run.call_args.args[0]
                    self.assertEqual(command[command.index("-preset") + 1], "fast")
                    self.assertEqual(command[command.index("-crf") + 1], "18")

    def test_invalid_encoding_does_not_create_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                clips.split_video("missing.mp4", [], tmp,
                                  encoding=EncodingSettings(crf=99))
            self.assertFalse(list(Path(tmp).iterdir()))


class LocalImportPickerTests(unittest.TestCase):
    def test_import_defaults_to_download_folder(self):
        from shorts_builder.ui.pages.discover import DiscoverPage

        with tempfile.TemporaryDirectory() as temporary:
            downloads = Path(temporary) / "source_videos"
            with patch("shorts_builder.ui.pages.discover.SOURCE_DIRECTORY", downloads):
                with patch("shorts_builder.ui.pages.discover.filedialog.askopenfilename",
                           return_value="") as picker:
                    DiscoverPage.open_local_video(object())

            self.assertTrue(downloads.is_dir())
            self.assertEqual(picker.call_args.kwargs["initialdir"], str(downloads))
            self.assertEqual(picker.call_args.kwargs["title"], "Choose video")


class GuiSmokeTests(unittest.TestCase):
    def test_navigation_and_publish_draft(self):
        try:
            from tkinter import TclError
            from shorts_builder.ui.app import Studio
            app = Studio()
        except (ImportError, TclError) as exc:
            self.skipTest("Graphical display is not available: " + str(exc))
        try:
            app.results = [{"title": "Test Source", "channel": "Demo",
                            "duration": 42,
                            "url": "https://www.youtube.com/watch?v=example"}]
            app.show_page("Discover")
            app.show_page("Review")
            app.show_page("Create")
            app.show_page("Publish")
            app.title_input.delete(0, "end")
            app.title_input.insert(0, "My draft title")
            app.show_page("Review")
            app.show_page("Publish")
            self.assertEqual(app.title_input.get(), "My draft title")
            app.update()
        finally:
            app.destroy()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg and FFprobe are needed")
class PreviewIntegrationTests(unittest.TestCase):
    def test_preview_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.mp4"
            output = Path(tmp) / "preview.jpg"
            subprocess.run([
                "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi",
                "-i", "color=c=green:s=120x80:r=10:d=2", "-c:v",
                "libx264", "-pix_fmt", "yuv420p", str(source)
            ], check=True, capture_output=True)
            self.assertEqual(preview.capture_frame(source, 1, output), output)
            self.assertGreater(output.stat().st_size, 100)


if __name__ == "__main__":
    unittest.main()
