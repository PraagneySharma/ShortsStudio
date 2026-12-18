"""Tests for the daily autopilot: discovery, history, render/upload queue."""
import json
import sys
import tempfile
import unittest
import unittest.mock
import xml.dom.minidom
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from shorts_builder.models import Moment
from shorts_builder.services import publishing
from shorts_builder.services.heatmap import NoHeatmapError
from shorts_builder.workflows import daily


def entry(vid, duration=600, **extra):
    return {"id": vid, "title": f"Video {vid}", "channel": "StableRonaldo",
            "duration": duration, **extra}


def config(**overrides):
    return {**daily.DEFAULT_CONFIG,
            "sources": [{"channel": "@StableRonaldo"}, {"search": "stable ronaldo"}],
            "trending": {"enabled": False},
            **overrides}


class FakeWorkflow:
    def __init__(self, folder, no_heatmap=(), broken=()):
        self.folder, self.no_heatmap, self.broken = Path(folder), set(no_heatmap), set(broken)
        self.prepared = []

    def auto_prepare(self, url):
        vid = url.rsplit("=", 1)[1]
        self.prepared.append(vid)
        if vid in self.no_heatmap:
            raise NoHeatmapError("no heatmap")
        if vid in self.broken:
            raise RuntimeError("download blew up")
        clip = self.folder / f"{vid}_clip.mp4"
        clip.write_bytes(b"x")
        moments = [Moment(i * 30, i * 30 + 20, 1 - i / 10, rank=i + 1, caption=f"Hook {i + 1}",
                          file=clip if i == 0 else None) for i in range(5)]
        return SimpleNamespace(url=url, video_id=vid, video_title=f"Video {vid}",
                               channel="StableRonaldo", title="Top 5 StableRonaldo Funniest Moments",
                               selected=moments, candidates=moments)

    def auto_render(self, project):
        out = self.folder / project.video_id / "short.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"video")
        return out


class FakeUploader:
    def __init__(self, limit_after=None):
        self.calls, self.limit_after = [], limit_after

    def __call__(self, filename, title, description, client_file, **kwargs):
        if self.limit_after is not None and len(self.calls) >= self.limit_after:
            raise publishing.UploadLimitReached("quotaExceeded")
        self.calls.append((filename, title, description, kwargs))
        return f"https://www.youtube.com/watch?v=up{len(self.calls)}"


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.history = daily.History(Path(self.tmp.name) / "history.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_search_results_keep_only_videos(self):
        info = {"entries": [{"id": "dQw4w9WgXcQ", "title": "a video"},
                            {"id": "UCGmOuk25_FgwkH2HRAJIfqQ", "title": "xQc Clips",
                             "ie_key": "YoutubeTab"},
                            {"id": "PLabcdefghijklmnop", "title": "a playlist"}]}

        class FakeDL:
            def __init__(self, options): pass
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def extract_info(self, target, download): return info
        fake = SimpleNamespace(YoutubeDL=FakeDL)
        with unittest.mock.patch.dict("sys.modules", {"yt_dlp": fake}):
            entries = daily._flat_entries("ytsearch3:xqc", 3)
        self.assertEqual([e["id"] for e in entries], ["dQw4w9WgXcQ"])

    def test_source_targets(self):
        self.assertEqual(daily._source_target({"channel": "@StableRonaldo"}),
                         ("https://www.youtube.com/@StableRonaldo/videos", 30))
        self.assertEqual(daily._source_target({"search": "funny", "limit": 5}),
                         ("ytsearch5:funny", 5))
        self.assertEqual(daily._source_target({"search": "funny", "limit": 5, "newest": True}),
                         ("https://www.youtube.com/results?search_query=funny&sp=CAI%3D", 5))
        with self.assertRaises(ValueError):
            daily._source_target({})

    def test_interleaves_sources_filters_and_skips_history(self):
        lists = {
            "https://www.youtube.com/@StableRonaldo/videos":
                [entry("a1"), entry("short", 40), entry("a2"), entry("done")],
            "ytsearch15:stable ronaldo":
                [entry("b1"), entry("a1"), entry("live", live_status="is_live"), entry("b2")],
        }
        self.history.set("done", status="uploaded")
        found = daily.discover(config(), self.history, lister=lambda t, n: lists[t],
                               log=lambda m: None)
        self.assertEqual([c["id"] for c in found], ["a1", "b1", "a2", "b2"])
        self.assertTrue(found[0]["url"].endswith("v=a1"))

    def test_channel_without_videos_tab_falls_back_to_streams(self):
        lists = {"https://www.youtube.com/@StableRonaldo/streams": [entry("s1")]}
        found = daily.discover(config(sources=[{"channel": "@StableRonaldo"}]), self.history,
                               lister=lambda t, n: lists.get(t, []), log=lambda m: None)
        self.assertEqual([c["id"] for c in found], ["s1"])

    def test_trending_people_go_first(self):
        lists = {"ytsearch8:GTA 6 rage moments": [entry("t1"), entry("t2")],
                 "https://www.youtube.com/@StableRonaldo/videos": [entry("a1")],
                 "ytsearch15:stable ronaldo": [entry("b1")]}
        cfg = config(trending={"enabled": True, "max_topics": 2})
        found = daily.discover(cfg, self.history, lister=lambda t, n: lists.get(t, []),
                               log=lambda m: None,
                               trend_finder=lambda geo, n, watchlist: [
                                   {"name": "GTA 6", "angle": "RAGE"}])
        self.assertEqual([c["id"] for c in found], ["t1", "a1", "b1", "t2"])
        self.assertEqual((found[0]["topic"], found[0]["angle"]), ("GTA 6", "RAGE"))

    def test_trends_failure_falls_back_to_regular_sources(self):
        def broken(*args, **kwargs):
            raise OSError("offline")
        found = daily.discover(config(trending={"enabled": True},
                                      sources=[{"search": "stable ronaldo"}]),
                               self.history, lister=lambda t, n: [entry("b1")],
                               log=lambda m: None, trend_finder=broken)
        self.assertEqual([c["id"] for c in found], ["b1"])

    def test_failing_source_does_not_stop_others(self):
        def lister(target, limit):
            if "videos" in target:
                raise RuntimeError("offline")
            return [entry("b1")]
        found = daily.discover(config(), self.history, lister=lister, log=lambda m: None)
        self.assertEqual([c["id"] for c in found], ["b1"])

    def test_skipped_videos_are_retried_after_a_while(self):
        self.history.set("old", status="skipped")
        self.assertFalse(self.history.usable("old", 7))
        self.history.videos["old"]["updated"] = (datetime.now() - timedelta(days=8)).isoformat()
        self.assertTrue(self.history.usable("old", 7))
        self.history.set("bad", status="failed")
        self.assertFalse(self.history.usable("bad", 0))


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.history = daily.History(self.folder / "history.json")
        self.listing = [entry(f"v{i}") for i in range(8)]
        self.lister_patch = unittest.mock.patch.object(
            daily, "_flat_entries", lambda target, limit: self.listing)
        self.lister_patch.start()

    def tearDown(self):
        self.lister_patch.stop()
        self.tmp.cleanup()

    def runner(self, uploader, workflow=None, **cfg):
        return daily.Runner(config(sources=[{"search": "x"}], **cfg), self.history,
                            workflow or FakeWorkflow(self.folder), log=lambda m: None,
                            uploader=uploader)

    def test_makes_and_uploads_count_and_skips_bad_videos(self):
        uploader = FakeUploader()
        workflow = FakeWorkflow(self.folder, no_heatmap={"v0"}, broken={"v2"})
        summary = self.runner(uploader, workflow).run(count=3)
        self.assertEqual(summary["uploaded"], ["v1", "v3", "v4"])
        self.assertEqual((summary["skipped"], summary["failed"]), (1, 1))
        self.assertEqual(workflow.prepared, ["v0", "v1", "v2", "v3", "v4"])
        _, title, description, kwargs = uploader.calls[0]
        self.assertEqual(title, "Top 5 StableRonaldo Funniest Moments #shorts")
        self.assertIn("#1 Hook 1", description)
        self.assertIn("by StableRonaldo: https://www.youtube.com/watch?v=v1", description)
        self.assertFalse(kwargs["interactive"])
        self.assertEqual(self.history.videos["v1"]["status"], "uploaded")
        self.assertFalse((self.folder / "v1_clip.mp4").exists())  # source clips cleaned
        # A second run never reuses a source video.
        summary = self.runner(FakeUploader()).run(count=2)
        self.assertEqual(summary["uploaded"], ["v5", "v6"])

    def test_trending_candidate_names_the_short_after_the_topic(self):
        uploader = FakeUploader()
        runner = self.runner(uploader)
        runner.make_short({"id": "g1", "title": "GTA 6 rage", "channel": "x",
                           "url": "https://www.youtube.com/watch?v=g1",
                           "topic": "GTA 6", "angle": "RAGE"})
        self.assertEqual(self.history.videos["g1"]["upload_title"],
                         "Top 5 GTA 6 RAGE Moments #shorts")

    def test_quota_stop_queues_rendered_shorts_for_next_run(self):
        summary = self.runner(FakeUploader(limit_after=2)).run(count=4)
        self.assertEqual(summary["uploaded"], ["v0", "v1"])
        self.assertEqual(summary["rendered"], ["v0", "v1", "v2", "v3"])
        self.assertEqual([v for v, _ in self.history.pending_uploads()], ["v2", "v3"])
        uploader = FakeUploader()
        summary = self.runner(uploader).run(count=1)
        self.assertEqual(summary["uploaded"], ["v2", "v3", "v4"])

    def test_queue_is_capped_while_uploads_are_blocked(self):
        summary = self.runner(FakeUploader(limit_after=0)).run(count=3)
        self.assertEqual(len(summary["rendered"]), 3)
        summary = self.runner(FakeUploader(limit_after=0)).run(count=3)
        self.assertEqual(summary["rendered"], [])  # three already waiting

    def test_no_upload_and_dry_run(self):
        uploader = FakeUploader()
        summary = self.runner(uploader, upload=False).run(count=2)
        self.assertEqual((len(summary["rendered"]), uploader.calls), (2, []))
        workflow = FakeWorkflow(self.folder)
        self.runner(uploader, workflow).run(count=2, dry_run=True)
        self.assertEqual((workflow.prepared, uploader.calls), ([], []))

    def test_publish_interval_schedules_uploads(self):
        uploader = FakeUploader()
        now = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
        runner = self.runner(uploader, publish_interval_minutes=60)
        runner.now = lambda: now
        runner.run(count=2)
        times = [c[3]["publish_at"] for c in uploader.calls]
        self.assertEqual(times, [now + timedelta(hours=1), now + timedelta(hours=2)])


class TextAndTaskTests(unittest.TestCase):
    def test_creator_comes_from_the_search_not_the_clip_channel(self):
        self.assertEqual(daily.search_name("kai cenat funny moments"), "Kai Cenat")
        self.assertEqual(daily.search_name("StableRonaldo funniest moments 2025"), "StableRonaldo")
        title = daily.creator_title("Top 5 Laugh Lobby WILDEST Moments", "Kai Cenat",
                                    "Kai Cenat FUNNY Moments | 1 Hour Compilation")
        self.assertEqual(title, "Top 5 Kai Cenat WILDEST Moments")
        # The searched name isn't in this video's title, so keep the model's choice.
        self.assertEqual(daily.creator_title("Top 5 Sketch FUNNIEST Moments", "Kai Cenat",
                                             "Sketch best of 2025"),
                         "Top 5 Sketch FUNNIEST Moments")

    def test_search_candidates_are_titled_after_the_searched_person(self):
        runner = daily.Runner(config(), daily.History(Path(tempfile.mkdtemp()) / "h.json"),
                              FakeWorkflow(tempfile.mkdtemp()), log=lambda m: None,
                              uploader=FakeUploader())
        runner.make_short({"id": "k1", "title": "Stableronaldo FUNNY Moments Compilation",
                           "channel": "Laugh Lobby", "url": "https://www.youtube.com/watch?v=k1",
                           "name": "StableRonaldo"})
        self.assertEqual(runner.history.videos["k1"]["upload_title"],
                         "Top 5 StableRonaldo FUNNIEST Moments #shorts")

    def test_hiding_console_windows_is_safe_to_call(self):
        import subprocess
        daily.hide_console_windows()
        daily.hide_console_windows()
        self.assertEqual(subprocess.run([sys.executable, "-c", "pass"]).returncode, 0)

    def test_upload_title_fits_youtube_limit(self):
        self.assertEqual(daily.upload_title("  Top 5   Funny "), "Top 5 Funny #shorts")
        self.assertEqual(len(daily.upload_title("x" * 120)), 100)

    def test_task_xml_is_valid(self):
        text = daily.task_xml(r"C:\Python313\pythonw.exe", "-m shorts_builder daily run",
                              r"D:\Shorts & Co", "09:30")
        dom = xml.dom.minidom.parseString(text.replace('encoding="UTF-16"', ""))
        self.assertEqual(dom.getElementsByTagName("WorkingDirectory")[0].firstChild.data,
                         r"D:\Shorts & Co")
        self.assertIn("T09:30:00", text)

    def test_quota_reason(self):
        body = json.dumps({"error": {"errors": [{"reason": "uploadLimitExceeded"}]}})
        self.assertEqual(publishing._quota_reason(SimpleNamespace(content=body.encode())),
                         "uploadLimitExceeded")
        other = json.dumps({"error": {"errors": [{"reason": "invalidTitle"}]}})
        self.assertIsNone(publishing._quota_reason(SimpleNamespace(content=other.encode())))

    def test_non_interactive_without_token_asks_to_sign_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(publishing.AuthorizationRequired):
                publishing.get_credentials(token_file=Path(tmp) / "none.json", interactive=False)

    def test_scheduled_uploads_never_open_a_browser(self):
        """The daily run passes interactive=False, so a lapsed sign-in can't pop up a tab."""
        seen = {}

        def uploader(*args, **kwargs):
            seen.update(kwargs)
            raise publishing.AuthorizationRequired("signed out")
        runner = daily.Runner(config(), history=daily.History(Path(tempfile.mkdtemp()) / "h.json"),
                              workflow=FakeWorkflow(tempfile.mkdtemp()), log=lambda m: None,
                              uploader=uploader)
        self.assertFalse(runner.upload("v1", {"short": "x.mp4", "upload_title": "t",
                                              "description": "d"}))
        self.assertIs(seen["interactive"], False)
        self.assertIn("signed out", runner.upload_blocked)

    def test_auth_no_browser_prints_link_instead_of_opening_a_tab(self):
        with unittest.mock.patch.object(publishing, "get_credentials") as get, \
                unittest.mock.patch.object(publishing, "channel_title", return_value="Top5_P"):
            self.assertEqual(daily.main(["auth", "--no-browser"]), 0)
        self.assertIs(get.call_args.kwargs["open_browser"], False)
        with unittest.mock.patch.object(publishing, "get_credentials") as get, \
                unittest.mock.patch.object(publishing, "channel_title", return_value="Top5_P"):
            daily.main(["auth"])
        self.assertIs(get.call_args.kwargs["open_browser"], True)


if __name__ == "__main__":
    unittest.main()
