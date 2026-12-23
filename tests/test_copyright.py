"""Tests for the source blocklist, the music swap and the claim check."""
import json
import random
import re
import subprocess
import tempfile
import unittest
import unittest.mock
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from shorts_builder.models import Moment
from shorts_builder.rendering import fast_render, formats
from shorts_builder.services import heatmap
from shorts_builder.workflows import copyright, daily, review
from shorts_builder.workflows.pipeline import StudioWorkflow


def talk(start, end, step=0.5):
    count = int((end - start) / step)
    return [{"start": start + i * step, "end": start + i * step + 0.3, "text": "word"}
            for i in range(count)]


class BlocklistTests(unittest.TestCase):
    def test_matches_whole_names_only(self):
        for name in ("NBA", "NBA Highlights", "ESPN", "KendrickLamarVEVO", "Drake - Topic",
                     "Warner Bros. Pictures"):
            self.assertIsNotNone(copyright.block_reason(name), name)
        for name in ("Kai Cenat Live", "Dunbar Clips", "Netflixer", "", None):
            self.assertIsNone(copyright.block_reason(name), name)

    def test_settings_and_claimed_channels(self):
        self.assertIsNotNone(copyright.block_reason("Laugh Lobby", {"channels": ["laugh lobby"]}))
        self.assertIsNotNone(copyright.block_reason("Laugh Lobby", claimed=["Laugh Lobby"]))
        self.assertIsNone(copyright.block_reason("Laugh Lobby 2", claimed=["Laugh Lobby"]))
        self.assertIsNone(copyright.block_reason("Laugh Lobby", {"skip_claimed_channels": False},
                                                 claimed=["Laugh Lobby"]))
        self.assertIsNone(copyright.block_reason("NBA", {"enabled": False}))

    def test_discovery_skips_blocked_channels(self):
        def item(vid, channel):
            return {"id": vid, "title": vid, "channel": channel, "duration": 600}
        config = {**daily.DEFAULT_CONFIG, "sources": [{"search": "x"}],
                  "trending": {"enabled": False}}
        logged = []
        with tempfile.TemporaryDirectory() as tmp:
            found = daily.discover(
                config, daily.History(Path(tmp) / "h.json"), log=logged.append, claimed=["Bad Clips"],
                lister=lambda t, n: [item("a", "NBA"), item("b", "Fine"), item("c", "Bad Clips")])
        self.assertEqual([c["id"] for c in found], ["b"])
        self.assertTrue(any("skipping NBA" in line for line in logged))


class AudioChoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def project(self, *moments, spans=()):
        return SimpleNamespace(selected=list(moments), music_spans=list(spans))

    def add_track(self):
        (self.root / "music").mkdir()
        track = self.root / "music" / "Song.mp3"
        track.write_bytes(b"x")
        track.with_suffix(".txt").write_text("Song by Someone\n(CC BY 4.0)", encoding="utf-8")
        return track

    def choose(self, project, **settings):
        self.logged = []
        return copyright.choose_audio(project, settings, self.root, random.Random(1),
                                      self.logged.append)

    def test_auto_swaps_music_and_silent_clips_only(self):
        track = self.add_track()
        talking = Moment(0, 20, 1, words=talk(0, 20))
        singing = Moment(30, 50, 1, words=talk(30, 50))
        silent = Moment(60, 80, 1)
        project = self.project(talking, singing, silent, spans=[(35, 40)])
        self.assertEqual(self.choose(project), "mixed")
        self.assertEqual([m.music for m in project.selected], [None, track, track])
        self.assertEqual(project.music_credit, "Song by Someone (CC BY 4.0)")

    def test_modes(self):
        self.add_track()
        self.assertEqual(self.choose(self.project(Moment(0, 9, 1)), mode="original"), "original")
        self.assertEqual(self.choose(self.project(Moment(0, 9, 1, words=talk(0, 9))),
                                     mode="replace"), "music")
        with self.assertRaises(ValueError):
            self.choose(self.project(), mode="duck")

    def test_no_tracks_keeps_the_original_sound(self):
        project = self.project(Moment(0, 9, 1))
        self.assertEqual(self.choose(project), "original")
        self.assertIsNone(project.selected[0].music)
        self.assertIn("no tracks", self.logged[0])

    def test_captions_mark_music(self):
        data = json.dumps({"events": [
            {"tStartMs": 1000, "dDurationMs": 4000, "segs": [{"utf8": "[Music]"}]},
            {"tStartMs": 6000, "dDurationMs": 2000, "segs": [{"utf8": "[Applause]"}]},
            {"tStartMs": 9000, "dDurationMs": 1000, "segs": [{"utf8": "♪ la la ♪"}]}]})
        self.assertEqual(heatmap.parse_music(data), [(1.0, 5.0), (9.0, 10.0)])


class RenderTests(unittest.TestCase):
    """Real renders: the clip's own 440 Hz tone must be gone, the track's 1500 Hz heard."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        cls.clip, cls.track = root / "clip.mp4", root / "track.wav"
        run = lambda *a: subprocess.run(["ffmpeg", "-v", "error", "-y", *a], check=True)
        run("-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=3", "-f", "lavfi", "-i",
            "sine=f=440:d=3", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-shortest", str(cls.clip))
        run("-f", "lavfi", "-i", "sine=f=1500:d=1", str(cls.track))   # shorter than the clip

    def level(self, path, hz):
        out = subprocess.run(["ffmpeg", "-hide_banner", "-ss", "1.2", "-i", str(path), "-af",
                              f"bandpass=f={hz}:width_type=h:w=40,bandpass=f={hz}:width_type=h:w=40,"
                              "volumedetect", "-vn", "-f", "null", "-"], capture_output=True, text=True)
        return float(re.search(r"mean_volume: (-?[\d.]+|-inf)", out.stderr).group(1))

    def test_top5_clip_and_split_screen(self):
        def moment(music):
            return Moment(0, 2.5, 1, file=self.clip, music=music)
        root = Path(self.tmp.name)
        overlay = fast_render.draw_static_overlay(root / "o.png", "Top 5", {}, set())
        encoder = fast_render.best_encoder(False)
        for name, music in (("kept", None), ("swapped", self.track)):
            work = root / name
            work.mkdir()
            top5 = fast_render.render_clip(moment(music), overlay, work, work / "out.mp4",
                                           encoder, lambda f: None)
            split = formats.render_split(moment(music), "A title", work / "split",
                                         allow_hardware=False)
            for path in (top5, split):
                own, track = self.level(path, 440), self.level(path, 1500)
                if music:
                    self.assertGreater(track, own + 20, path)
                else:
                    self.assertGreater(own, track + 20, path)


class ClaimTests(unittest.TestCase):
    def test_restriction(self):
        check = copyright.restriction
        self.assertIsNone(check({"rejection": None, "blocked_in": None, "allowed_in": None}))
        self.assertIsNone(check({"rejection": "duplicate"}))
        self.assertEqual(check({"rejection": "claim"}), "removed for copyright")
        self.assertEqual(check({"blocked_in": ["X"] * 249}), "blocked worldwide")
        self.assertEqual(check({"allowed_in": []}), "blocked worldwide")
        self.assertEqual(check({"blocked_in": ["DE", "FR"]}), "blocked in 2 countries")

    def test_api_claims_clear_but_reported_ones_stay(self):
        entry, today = {}, date(2026, 12, 23)
        copyright.update_claim(entry, {"blocked_in": ["DE"]}, today)
        self.assertEqual(entry["claim"]["by"], "api")
        copyright.update_claim(entry, {}, today)
        self.assertNotIn("claim", entry)
        entry["claim"] = {"state": "claimed", "by": "you"}
        copyright.update_claim(entry, {}, today)
        self.assertEqual(entry["claim"]["state"], "claimed")

    def test_claim_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "h.json"
            history = daily.History(path)
            history.set("src", status="uploaded", channel="Laugh Lobby",
                        youtube_url="https://www.youtube.com/watch?v=abc")
            files = [path, Path(tmp) / "missing.json"]
            with unittest.mock.patch.object(daily, "history_files", return_value=files):
                self.assertEqual(daily.main(["claim", "https://youtube.com/shorts/abc"]), 0)
                self.assertEqual(daily.main(["claim", "https://youtube.com/shorts/nope"]), 1)
                histories = copyright.load_histories(files)
                self.assertEqual(copyright.claimed_channels(histories), ["Laugh Lobby"])
                daily.main(["claim", "--clear", "https://youtube.com/shorts/abc"])
            self.assertEqual(copyright.claimed_channels(copyright.load_histories(files)), [])

    def test_weekly_review_lists_and_remembers_claims(self):
        from tests.test_review import channel, make_history
        with tempfile.TemporaryDirectory() as tmp:
            history, client = make_history(tmp, channel())
            client.public["g0"]["blocked_in"] = ["X"] * 249
            client.public["g0"]["length_seconds"] = 90
            path = review.run_review(history, client=client, log=lambda m: None, use_ai=False,
                                     learned_file=Path(tmp) / "l.json", report_dir=tmp,
                                     snapshot_dir=tmp, today=date(2026, 12, 7))
            text = path.read_text(encoding="utf-8")
            self.assertEqual(history.videos["src0"]["claim"]["state"], "blocked worldwide")
        self.assertIn("1 of 12 Shorts have a copyright problem", text)
        self.assertIn("over 60 seconds", text)


class FourClipTests(unittest.TestCase):
    """The daily Top 5 Short: four clips ranked 5 to 2, under 60 seconds in all."""

    def prepare(self, clip_seconds, words):
        info = {"id": "vid", "title": "Kai Cenat stream", "channel": "Kai", "duration": 900,
                "heatmap": [{"start_time": s, "end_time": s + 5, "value": (s * 7 % 100) / 100}
                            for s in range(0, 900, 5)]}
        flow = StudioWorkflow(Path("."))

        def download(info, moments, *a, **k):
            for m in moments:
                m.file_offset = max(0.0, m.start - 3)
        with unittest.mock.patch.object(heatmap, "fetch_info", return_value=info), \
                unittest.mock.patch.object(heatmap, "fetch_transcript", return_value=(words, "x")), \
                unittest.mock.patch.object(heatmap, "download_sections", side_effect=download), \
                unittest.mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": ""}):
            return flow, flow.auto_prepare("u", clip_seconds=clip_seconds, clips=4)

    def test_ranks_and_length(self):
        # A pause every 4 seconds or so, so clip ends really do move.
        words = [w for w in talk(0, 900) if int(w["start"]) % 4]
        for arm in review.CLIP_ARMS:
            flow, project = self.prepare(arm, words)
            self.assertEqual([m.rank for m in project.selected], [2, 3, 4, 5])
            self.assertTrue(all(m.caption for m in project.selected))
            self.assertLessEqual(sum(m.duration for m in project.selected), 58.01)
            self.assertGreater(sum(m.duration for m in project.selected), 30)

    def test_render_caps_length(self):
        flow, project = self.prepare(14, talk(0, 900))
        project.selected[0].end += 8
        with unittest.mock.patch.object(fast_render, "render_short") as render:
            flow.auto_render(project)
        self.assertLess(sum(m.duration for m in render.call_args.args[0]), 58.01)

    def test_daily_run_asks_for_four_only_in_top5(self):
        with tempfile.TemporaryDirectory() as tmp:
            def plan(layout):
                runner = daily.Runner({**daily.DEFAULT_CONFIG, "format": layout}, learned={},
                                      history=daily.History(Path(tmp) / "h.json"), workflow=object())
                return runner.plan({})
            self.assertEqual(plan("top5")["clips"], 4)
            self.assertNotIn("clips", plan("speech"))

    def test_review_understands_four_clips(self):
        row = {"layout": "top5", "title": "t", "captions": ["two", "three", "four", "five"],
               "clips": [{"rank": r, "seconds": 10} for r in (2, 3, 4, 5)],
               "retention": [(0.0, 1.0), (1.0, 0.2)]}
        self.assertEqual(review.first_hook(row), "three")
        self.assertEqual(review.clip_edges(row), [0.25, 0.5, 0.75, 1.0])
        self.assertEqual([d[1] for d in review.retention_by_clip([row])], ["#3", "#5", "#2", "#4"])


if __name__ == "__main__":
    unittest.main()
