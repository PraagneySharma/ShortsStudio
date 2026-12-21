"""Tests for the extra channels: settings, sign-ins, one-clip formats and animations."""
import json
import math
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
import wave
from pathlib import Path
from types import SimpleNamespace

from shorts_builder.models import Moment
from shorts_builder.rendering import sims
from shorts_builder.services import ai_text
from shorts_builder.workflows import channels, daily, formats

from tests.test_daily import FakeUploader, FakeWorkflow, config


class ChannelTempDirs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [unittest.mock.patch.object(channels, "CHANNEL_DIRECTORY", root / "channels"),
                        unittest.mock.patch.object(channels, "PRIVATE_CHANNELS",
                                                   root / ".private" / "channels")]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.tmp.cleanup()

    def sign_in(self, name):
        channels.token_file(name).parent.mkdir(parents=True, exist_ok=True)
        channels.token_file(name).write_text("{}", encoding="utf-8")


class ChannelSettingsTests(ChannelTempDirs):
    def test_presets_cover_the_three_channels_with_their_formats(self):
        self.assertEqual(channels.known_channels()[:3],
                         ["PhilosophicalFreeSpeech", "Core_P", "Core_A"])
        speech = channels.load_config("PhilosophicalFreeSpeech", daily.DEFAULT_CONFIG)
        self.assertEqual(speech["format"], "speech")
        self.assertFalse(any("tate" in json.dumps(s).lower() for s in speech["sources"]))
        self.assertEqual(channels.load_config("Core_P", daily.DEFAULT_CONFIG)["animation"],
                         "ring_escape")
        self.assertEqual(channels.load_config("Core_A", daily.DEFAULT_CONFIG)["animation"],
                         "marble_race")
        # Defaults the preset doesn't set still come from the main settings.
        self.assertEqual(speech["privacy"], daily.DEFAULT_CONFIG["privacy"])

    def test_user_file_overrides_preset_and_adds_channels(self):
        path, created = channels.write_config("Core_P", daily.DEFAULT_CONFIG)
        self.assertTrue(created)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["videos_per_day"] = 5
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(channels.load_config("Core_P", daily.DEFAULT_CONFIG)["videos_per_day"], 5)
        (path.parent / "My_New.json").write_text('{"format": "split"}', encoding="utf-8")
        self.assertIn("My_New", channels.known_channels())
        self.assertEqual(channels.resolve("core_p"), "Core_P")
        with self.assertRaises(ValueError):
            channels.resolve("nope")
        with self.assertRaises(ValueError):
            channels.token_file("../escape")

    def test_each_channel_has_its_own_token_and_history(self):
        files = {channels.token_file(n) for n in channels.PRESETS}
        files |= {channels.history_file(n) for n in channels.PRESETS}
        self.assertEqual(len(files), 6)

    def test_title_matches(self):
        self.assertTrue(channels.title_matches("Core_P", "Core P"))
        self.assertTrue(channels.title_matches("PhilosophicalFreeSpeech", "philosophicalfreespeech"))
        self.assertFalse(channels.title_matches("Core_P", "Top5_P"))
        self.assertFalse(channels.title_matches("Core_P", ""))


class RunAllTests(ChannelTempDirs):
    def args(self, **kw):
        return SimpleNamespace(**{"channel": None, "main": False, "count": None,
                                  "dry_run": False, "no_upload": False, **kw})

    def fake_runner(self, calls, broken=()):
        class Runner:
            def __init__(self, config, history=None, workflow=None, log=print, token_file=None,
                         **_):
                self.config, self.workflow, self.token_file = config, workflow, token_file

            def run(self, count=None, dry_run=False):
                calls.append(self)
                if self.config.get("format") in broken:
                    raise RuntimeError("boom")
                return {}
        return Runner

    def test_runs_main_then_only_signed_in_channels(self):
        self.sign_in("Core_P")
        calls, lines = [], []
        with unittest.mock.patch.object(daily, "load_config", return_value=config()):
            daily.run_all(self.args(), lines.append, self.fake_runner(calls))
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[0].token_file)
        self.assertEqual(calls[1].token_file, channels.token_file("Core_P"))
        self.assertIsInstance(calls[1].workflow, formats.SplitScreenWorkflow)
        self.assertEqual(calls[1].workflow.sim, "ring_escape")
        self.assertTrue(any("[Core_A] Not signed in" in l for l in lines))

    def test_one_channel_failing_does_not_stop_the_rest(self):
        for name in channels.PRESETS:
            self.sign_in(name)
        calls, lines = [], []
        with unittest.mock.patch.object(daily, "load_config", return_value=config()):
            daily.run_all(self.args(), lines.append, self.fake_runner(calls, broken={"speech"}))
        self.assertEqual(len(calls), 4)
        self.assertTrue(any("[PhilosophicalFreeSpeech] Stopped: RuntimeError" in l for l in lines))

    def test_channel_flag_and_disabled_channels(self):
        self.sign_in("Core_A")
        calls = []
        daily.run_all(self.args(channel="core_a"), lambda m: None, self.fake_runner(calls))
        self.assertEqual([c.config["animation"] for c in calls], ["marble_race"])
        path, _ = channels.write_config("Core_A", daily.DEFAULT_CONFIG)
        path.write_text('{"enabled": false}', encoding="utf-8")
        calls.clear()
        daily.run_all(self.args(channel="Core_A"), lambda m: None, self.fake_runner(calls))
        self.assertEqual(calls, [])

    def test_dry_run_works_before_sign_in(self):
        calls = []
        daily.run_all(self.args(channel="Core_P", dry_run=True), lambda m: None,
                      self.fake_runner(calls))
        self.assertEqual(len(calls), 1)


class OneClipRunnerTests(unittest.TestCase):
    def test_workflow_title_and_channel_token_are_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow = FakeWorkflow(tmp)
            workflow.title_for = lambda project, candidate: f"{candidate['name']} Says THIS"
            uploader = FakeUploader()
            history = daily.History(Path(tmp) / "h.json")
            runner = daily.Runner(config(), history, workflow, log=lambda m: None,
                                  uploader=uploader, token_file=Path(tmp) / "token.json")
            entry = runner.make_short({"id": "v1", "title": "Speech", "channel": "C",
                                       "url": "https://www.youtube.com/watch?v=v1",
                                       "name": "David Goggins"})
            self.assertEqual(entry["short_title"], "David Goggins Says THIS")
            self.assertTrue(runner.upload("v1", entry))
            self.assertEqual(uploader.calls[0][3]["token_file"], Path(tmp) / "token.json")

    def test_main_channel_upload_keeps_default_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploader = FakeUploader()
            runner = daily.Runner(config(), daily.History(Path(tmp) / "h.json"),
                                  FakeWorkflow(tmp), log=lambda m: None, uploader=uploader)
            short = Path(tmp) / "s.mp4"
            short.write_bytes(b"x")
            runner.upload("v", {"short": str(short), "upload_title": "T", "description": "D"})
            self.assertNotIn("token_file", uploader.calls[0][3])

    def test_workflow_for(self):
        self.assertIsInstance(formats.workflow_for({"format": "speech"}, "."), formats.SpeechWorkflow)
        self.assertIsInstance(formats.workflow_for({}, "."), formats.StudioWorkflow)
        with self.assertRaises(ValueError):
            formats.workflow_for({"format": "gif"}, ".")


class OneClipPrepareTests(unittest.TestCase):
    def test_speech_clip_is_one_long_moment_cut_at_sentences(self):
        words = []
        t = 0.0
        for i in range(600):
            text = "word." if i % 12 == 11 else "word"
            words.append({"start": t, "end": t + 0.3, "text": text})
            t += 0.4 if i % 12 != 11 else 0.9
        info = {"id": "abc", "title": "Talk", "duration": 300, "channel": "Ch",
                "heatmap": [{"start_time": s, "end_time": s + 5,
                             "value": 1.0 if 100 <= s < 140 else 0.1} for s in range(0, 300, 5)]}

        def download(info, moments, folder, progress=None, padding=0):
            for m in moments:
                m.file, m.file_offset = Path("x.mp4"), m.start - padding
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch("shorts_builder.services.heatmap.fetch_info", return_value=info), \
                unittest.mock.patch("shorts_builder.services.heatmap.fetch_transcript",
                                    return_value=(words, "YouTube")), \
                unittest.mock.patch("shorts_builder.services.heatmap.download_sections",
                                    side_effect=download):
            workflow = formats.SpeechWorkflow(Path(tmp))
            project = workflow.auto_prepare("https://www.youtube.com/watch?v=abc", clip_seconds=20)
            moment = project.selected[0]
            self.assertEqual(len(project.selected), 1)
            self.assertTrue(25 <= moment.duration <= 58, moment.duration)
            self.assertLess(abs(moment.start - 110), 20)
            title = workflow.title_for(project, {"name": "Alan Watts"})
            self.assertTrue(title)
            self.assertEqual(project.speaker, "Alan Watts")

    def test_no_heatmap_is_skipped(self):
        from shorts_builder.services.heatmap import NoHeatmapError
        with unittest.mock.patch("shorts_builder.services.heatmap.fetch_info",
                                 return_value={"id": "x", "duration": 300}):
            with self.assertRaises(NoHeatmapError):
                formats.SplitScreenWorkflow(Path(".")).auto_prepare("u")


class SingleTitleTests(unittest.TestCase):
    def test_fallback_without_key(self):
        with unittest.mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": ""}):
            title, used = ai_text.write_single_title("speech", "Talk", "some words",
                                                     name="Jocko Willink", seed="a")
        self.assertIsNone(used)
        self.assertTrue(title)
        self.assertNotIn("{name}", title)
        self.assertNotIn("{name}", ai_text.fallback_single_title("speech", "", "zz"))

    def test_model_title_is_cleaned_and_capped(self):
        def fake(request):
            if request.full_url.endswith("/models"):
                return json.dumps({"data": [{"id": "m:free"}]})
            answer = {"title": '"Discipline Is FREEDOM" 🔥 ' + "x" * 80}
            return json.dumps({"choices": [{"message": {"content": json.dumps(answer)}}]})
        title, used = ai_text.write_single_title("speech", "T", "text", key="k", request_fn=fake)
        self.assertEqual(used, "m:free")
        self.assertTrue(title.startswith("Discipline Is FREEDOM"))
        self.assertLessEqual(len(title), ai_text.SINGLE_TITLE_MAX_CHARS)


class AnimationTests(unittest.TestCase):
    def test_ring_escape_ball_stays_inside_its_ring_and_escapes(self):
        sim = sims.make_sim("ring_escape", 540, 480, seed=1)
        sim.trail = []
        dt = 1 / 240
        for i in range(240 * 25):
            sim.step(i * dt, dt)
            if sim.rings:
                ring = sim.rings[0]
                dist = math.hypot(sim.x - sim.cx, sim.y - sim.cy)
                self.assertLess(dist - sim.ball_r, ring["r"] + 40)
        self.assertGreaterEqual(sim.escaped_total, 2)
        self.assertTrue(any(p == 1.0 for _, p in sim.events))

    def test_marble_race_finishes_rounds(self):
        sim = sims.make_sim("marble_race", 540, 480, seed=2)
        dt = 1 / 180
        for i in range(180 * 20):
            sim.step(i * dt, dt)
        self.assertGreaterEqual(sum(sim.wins.values()), 2)
        for m in sim.marbles:
            self.assertTrue(sim.left <= m["x"] <= sim.right)

    def test_same_seed_same_animation(self):
        a, b = (sims.make_sim("marble_race", 300, 300, seed=5) for _ in range(2))
        for i in range(300):
            a.step(i / 120, 1 / 120)
            b.step(i / 120, 1 / 120)
        self.assertEqual([m["x"] for m in a.marbles], [m["x"] for m in b.marbles])
        with self.assertRaises(ValueError):
            sims.make_sim("pinball", 10, 10)

    def test_pings_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = sims.write_pings([(0.1, 0.2), (0.5, 1.0)], 2.0, Path(tmp) / "p.wav")
            with wave.open(str(path)) as f:
                self.assertEqual(f.getframerate(), 48000)
                self.assertAlmostEqual(f.getnframes() / 48000, 2.5, places=1)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name) / "src.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=640x360:r=30:d=8", "-f", "lavfi", "-i", "sine=d=8",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
                        str(self.src)], check=True)
        words = [{"start": 1 + i * 0.4, "end": 1.3 + i * 0.4, "text": w}
                 for i, w in enumerate("stay hard nobody is coming to save you".split())]
        self.moment = Moment(1, 4, 0.9, rank=1, file=self.src, file_offset=0, words=words)

    def tearDown(self):
        self.tmp.cleanup()

    def probe(self, path):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "stream=codec_type,width,height", "-of", "json", str(path)],
                             capture_output=True, text=True).stdout
        return json.loads(out)["streams"]

    def test_split_and_speech_render_vertical_with_audio(self):
        from shorts_builder.rendering import formats as layouts
        out = Path(self.tmp.name)
        for path in (layouts.render_split(self.moment, "Wait For The ENDING", out / "a",
                                          sim="ring_escape", allow_hardware=False),
                     layouts.render_split(self.moment, "Wait", out / "b", sim="marble_race",
                                          allow_hardware=False),
                     layouts.render_speech(self.moment, "Stay HARD", out / "c",
                                           speaker="David Goggins", allow_hardware=False)):
            streams = self.probe(path)
            video = next(s for s in streams if s["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (1080, 1920))
            self.assertTrue(any(s["codec_type"] == "audio" for s in streams))
            self.assertTrue((path.parent / "short.json").is_file())


if __name__ == "__main__":
    unittest.main()
