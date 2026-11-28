"""Most-replayed picking, captions, AI text and the fast renderer."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shorts_builder.models import Moment, Progress
from shorts_builder.services import ai_text, heatmap
from shorts_builder.rendering import fast_render
from shorts_builder.rendering.profanity import censor, mute_intervals


def buckets_with_peaks(duration=600, peaks=(100, 200, 300, 400, 500, 50, 550)):
    step = duration / 100
    out = []
    for i in range(100):
        a = i * step
        value = 0.1 + sum(max(0.0, 1 - abs(a - p) / 15) * (1 - n * 0.1)
                          for n, p in enumerate(peaks))
        out.append((a, a + step, value))
    return out


class PickTests(unittest.TestCase):
    def test_heatmap_parsing_skips_bad_entries(self):
        info = {"heatmap": [{"start_time": 0, "end_time": 6, "value": 0.5},
                            {"start_time": "x"}, {"start_time": 6, "end_time": 6, "value": 1}]}
        self.assertEqual(heatmap.heatmap_of(info), [(0.0, 6.0, 0.5)])
        self.assertEqual(heatmap.heatmap_of({}), [])

    def test_picks_hottest_non_overlapping_windows_ranked(self):
        moments = heatmap.pick_moments(buckets_with_peaks(), 600, count=5)
        self.assertEqual(len(moments), 5)
        self.assertEqual([m.rank for m in moments], [1, 2, 3, 4, 5])
        self.assertEqual(sorted(moments, key=lambda m: -m.heat), moments)
        for a in moments:
            self.assertLessEqual(a.duration, heatmap.MAX_CLIP_SECONDS)
            for b in moments:
                if a is not b:
                    self.assertTrue(a.end <= b.start or b.end <= a.start)
        # the strongest peak (100s) is rank 1
        self.assertLess(moments[0].start, 100)
        self.assertGreater(moments[0].end, 100)

    def test_intro_is_skipped(self):
        moments = heatmap.pick_moments([(0, 6, 1.0)] + [(i, i + 6, 0.2) for i in range(6, 600, 6)],
                                       600, count=5)
        self.assertTrue(all(m.start >= 18 for m in moments))

    def test_snap_moves_edges_to_pauses_and_stays_under_30s(self):
        words = []
        t = 90.0
        for n in range(80):
            words.append({"start": t, "end": t + 0.3, "text": "end." if n % 10 == 9 else "word"})
            t += 0.4 if n % 10 != 9 else 1.2
        moment = Moment(100.0, 124.0, 1.0)
        heatmap.snap_to_speech(moment, words, 600)
        self.assertLess(moment.duration, 30)
        for edge in (moment.start, moment.end):
            self.assertFalse(any(w["start"] < edge < w["end"] for w in words))


    def test_snap_never_cuts_mid_word_without_pauses(self):
        # Continuous speech, no pause >= 0.35 s and no full stops near either edge.
        words = [{"start": 100 + i * 0.3, "end": 100 + i * 0.3 + 0.28, "text": f"w{i}"}
                 for i in range(200)]
        moment = Moment(110.05, 120.05, 1.0)
        heatmap.snap_to_speech(moment, words, 600)
        for edge in (moment.start, moment.end):
            self.assertFalse(any(w["start"] < edge < w["end"] for w in words), edge)
        self.assertGreaterEqual(moment.end - moment.start, heatmap.MIN_CLIP_SECONDS - 0.01)


    def test_overlapping_neighbours_share_one_cut(self):
        a, b = Moment(10, 23, 1.0), Moment(22.5, 35, 0.9)
        heatmap.resolve_overlaps([b, a])
        self.assertEqual(a.end, b.start)


class CaptionTrackTests(unittest.TestCase):
    def test_json3_auto_captions_give_word_timings(self):
        data = json.dumps({"events": [
            {"tStartMs": 1000, "dDurationMs": 2000, "segs": [
                {"utf8": "hello"}, {"utf8": " there", "tOffsetMs": 500}, {"utf8": " friend", "tOffsetMs": 900}]},
            {"tStartMs": 2000, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 4000, "dDurationMs": 1000, "segs": [{"utf8": "two words"}]},
        ]})
        words = heatmap.parse_json3(data)
        self.assertEqual([w["text"] for w in words], ["hello", "there", "friend", "two", "words"])
        self.assertEqual(words[1]["start"], 1.5)
        self.assertEqual(words[3]["start"], 4.0)
        self.assertEqual(words[4]["start"], 4.5)

    def test_json3_drops_speaker_markers_and_sound_tags(self):
        data = json.dumps({"events": [
            {"tStartMs": 0, "dDurationMs": 2000, "segs": [
                {"utf8": ">> yell."}, {"utf8": " [Music]", "tOffsetMs": 400},
                {"utf8": " is he", "tOffsetMs": 800}, {"utf8": " -", "tOffsetMs": 1200}]},
            {"tStartMs": 3000, "dDurationMs": 1000, "segs": [{"utf8": "[Applause] >>okay [Background noise]"}]},
            {"tStartMs": 5000, "dDurationMs": 1000, "segs": [{"utf8": "[Laughter]"}]},
        ]})
        words = heatmap.parse_json3(data)
        self.assertEqual([w["text"] for w in words], ["yell.", "is", "he", "okay"])
        self.assertEqual(words[0]["start"], 0.0)
        self.assertEqual(words[1]["start"], 0.8)

    def test_json3_youtube_bleep_becomes_a_muted_word(self):
        data = json.dumps({"events": [
            {"tStartMs": 1000, "dDurationMs": 2000, "segs": [
                {"utf8": "what"}, {"utf8": " the", "tOffsetMs": 300},
                {"utf8": " [ __ ]", "tOffsetMs": 600}, {"utf8": " bro", "tOffsetMs": 1000}]},
            {"tStartMs": 4000, "dDurationMs": 1000, "segs": [{"utf8": "[__] off"}]},
        ]})
        words = heatmap.parse_json3(data)
        self.assertEqual([w["text"] for w in words], ["what", "the", "****", "bro", "****", "off"])
        bleep = words[2]
        self.assertEqual((bleep["start"], bleep["end"]), (1.6, 2.0))
        self.assertEqual(censor(bleep["text"]), "****")
        self.assertEqual(len(mute_intervals(words)), 2)
        a, b = mute_intervals(words)[0]
        self.assertTrue(a < 1.6 and b > 2.0)

    def test_prefers_original_language_auto_track(self):
        info = {"language": "en", "automatic_captions": {
            "en": [{"ext": "vtt", "url": "a"}, {"ext": "json3", "url": "translated"}],
            "en-orig": [{"ext": "json3", "url": "orig"}]}}
        self.assertEqual(heatmap._caption_track(info), ("orig", True))
        self.assertEqual(heatmap._caption_track({}), (None, False))


class SceneCutTests(unittest.TestCase):
    @staticmethod
    def scenes(*parts, fps=10):
        """Synthetic frames: each part is (seconds, kind)."""
        import numpy as np
        rng = np.random.default_rng(1)
        frames = []
        for seconds, kind in parts:
            for i in range(int(seconds * fps)):
                if kind == "red":
                    f = np.zeros((36, 64, 3), np.uint8)
                    f[..., 0] = 200
                    f[:18, :, 1] = 40 + i % 5          # a little motion
                elif kind == "blue":
                    f = np.zeros((36, 64, 3), np.uint8)
                    f[..., 2] = 180
                    f[:, :32, 1] = 120
                else:                                  # red room seen from another angle
                    f = np.zeros((36, 64, 3), np.uint8)
                    f[..., 0] = 190
                    f[18:, :, 1] = 45
                f = np.clip(f.astype(int) + rng.integers(-6, 7, f.shape), 0, 255)
                frames.append(f.astype(np.uint8))
        return np.stack(frames)

    def test_finds_cut_between_unrelated_scenes_only(self):
        from shorts_builder.processing.scene_cuts import find_cuts
        cuts = find_cuts(self.scenes((6, "red"), (4, "red2"), (6, "blue")))
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0], 10.0, delta=0.2)

    def test_trim_keeps_hottest_long_scene_and_steps_off_words(self):
        m = Moment(100.0, 124.0, 0.5, file=Path("x.mp4"), file_offset=97.0,
                   words=[{"start": 105.8, "end": 106.3, "text": "split"},
                          {"start": 110.0, "end": 110.4, "text": "ok"}])
        buckets = [(90, 106, 0.2), (106, 130, 0.9)]
        self.assertTrue(heatmap.trim_to_scene(m, [95.0, 106.0, 140.0], buckets, 127.0))
        self.assertEqual((m.start, m.end), (106.3, 124.0))   # after the split word
        self.assertEqual(m.scene, (106.0, 127.0))
        self.assertAlmostEqual(m.heat, 0.9)
        m.end = 129.0                                         # a later re-snap ...
        heatmap.keep_in_scene(m)
        self.assertEqual(m.end, 127.0)                        # ... stays in the scene

    def test_short_edge_piece_grows_into_rest_of_its_scene(self):
        # The window starts 2s into a scene that began at 97 (the padding).
        m = Moment(100.0, 124.0, 0.5, file=Path("x.mp4"), file_offset=97.0,
                   words=[{"start": 96.5, "end": 97.4, "text": "hey"}])
        self.assertTrue(heatmap.trim_to_scene(m, [109.0, 117.0], (), 127.0, min_len=8))
        # 100-109 is 9s; 3s more of the same scene, moved off the word that ends at 97.4.
        self.assertEqual((m.start, m.end), (97.4, 109.0))

    def test_trim_rejects_clip_made_of_short_scenes(self):
        m = Moment(0.0, 20.0, 0.5)
        self.assertFalse(heatmap.trim_to_scene(m, [5.0, 11.0, 17.0], file_end=21.0))
        self.assertEqual((m.start, m.end), (0.0, 20.0))
        clean = Moment(0.0, 20.0, 0.5)
        self.assertTrue(heatmap.trim_to_scene(clean, [30.0]))
        self.assertEqual((clean.start, clean.end, clean.scene), (0.0, 20.0, (0.0, 30.0)))


class AiTextTests(unittest.TestCase):
    def moments(self):
        return [Moment(i * 30, i * 30 + 20, 1 - i / 10, rank=i + 1,
                       words=[{"start": i * 30 + 1, "end": i * 30 + 2, "text": "hi"}])
                for i in range(5)]

    def test_without_key_uses_editable_fallback(self):
        with patch.dict("os.environ", {}, clear=True):
            title, captions, model = ai_text.write_hooks("Some Video", self.moments(),
                                                         channel="StableRonaldo")
        self.assertIsNone(model)
        self.assertEqual(title, "Top 5 StableRonaldo FUNNIEST Moments")
        self.assertEqual(len(captions), 5)
        self.assertEqual(captions[0], "He NEVER Saw This Coming")

    def test_title_lines_keep_name_together(self):
        self.assertEqual(fast_render.title_lines("Top 5 Stable Ronaldo FUNNIEST Moments"),
                         [["Top", "5", "Stable", "Ronaldo"], ["FUNNIEST", "Moments"]])

    def test_parses_model_json_and_tries_next_free_model(self):
        calls = []

        def fake(request):
            if request.full_url.endswith("/models"):
                return json.dumps({"data": [{"id": "x/a:free"}, {"id": "meta-llama/llama-3.3-70b-instruct:free"},
                                            {"id": "paid/model"}]})
            body = json.loads(request.data)
            calls.append(body["model"])
            if len(calls) == 1:
                raise RuntimeError("rate limited")
            answer = {"creator": "Stable Ronaldo", "kind": "funniest 🔥", "captions": [
                "Was He Wrong Here?", "Nobody Expected This", "Who Is Right?",
                "This Changed Everything For Them Forever And Ever", "Wait For It"]}
            return json.dumps({"choices": [{"message": {"content": "```json\n" + json.dumps(answer) + "\n```"}}]})

        title, captions, model = ai_text.write_hooks(
            "Stable Ronaldo Being THE CLIP For 1 Hour", self.moments(), channel="Clips Daily",
            key="k", request_fn=fake)
        self.assertEqual(calls[0], "meta-llama/llama-3.3-70b-instruct:free")
        self.assertEqual(model, "x/a:free")
        self.assertEqual(title, "Top 5 Stable Ronaldo FUNNIEST Moments")
        self.assertTrue(all(len(c) <= ai_text.CAPTION_MAX_CHARS for c in captions))

    def test_empty_reasoning_answer_moves_to_next_model(self):
        bodies = []

        def fake(request):
            if request.full_url.endswith("/models"):
                return json.dumps({"data": [{"id": "x/thinker:free"}, {"id": "y/other:free"}]})
            body = json.loads(request.data)
            bodies.append(body)
            if len(bodies) == 1:  # reasoning model ran out of tokens before answering
                return json.dumps({"choices": [{"finish_reason": "length",
                                                "message": {"content": "", "reasoning": "..."}}]})
            answer = {"creator": "Made Up Person", "kind": "WILDEST",
                      "captions": ["He NEVER Saw It", "B?", "C?", "D?", "E?"]}
            return json.dumps({"choices": [{"message": {"content": json.dumps(answer)}}]})

        notes = []
        title, captions, model = ai_text.write_hooks("V", self.moments(), channel="StableRonaldo",
                                                     key="k", request_fn=fake,
                                                     progress=notes.append)
        self.assertEqual(model, "y/other:free")
        # A creator name that isn't in the title or channel falls back to the channel.
        self.assertEqual(title, "Top 5 StableRonaldo WILDEST Moments")
        self.assertEqual(captions[0], "He NEVER Saw It")
        # Leave room for models that reason before they answer.
        self.assertGreaterEqual(bodies[0]["max_tokens"], 2000)


class ProfanityTests(unittest.TestCase):
    def test_censor_and_mute(self):
        self.assertEqual(censor("shit"), "sh*t")
        self.assertEqual(censor("hello"), "hello")
        words = [{"start": 1, "end": 1.5, "text": "fuck"}, {"start": 1.5, "end": 2, "text": "shit!"},
                 {"start": 3, "end": 3.2, "text": "ok"}]
        self.assertEqual(mute_intervals(words, 0, 0), [(1, 2)])
        # Default pads the span so the onset of the word isn't heard.
        (a, b), = mute_intervals(words)
        self.assertLess(a, 1)
        self.assertGreater(b, 2)


class LayoutTests(unittest.TestCase):
    def test_play_order_and_caption_timeline(self):
        self.assertEqual(fast_render.PLAY_ORDER, (3, 5, 2, 4, 1))
        words = [{"start": i * 0.5, "end": i * 0.5 + 0.4, "text": f"w{i}"} for i in range(6)]
        states = fast_render.caption_timeline(words, 10)
        self.assertEqual(len(states), 6)
        self.assertEqual(states[0][2], ["W0", "W1", "W2", "W3"])
        self.assertTrue(all(a[1] <= b[0] + 1e-9 for a, b in zip(states, states[1:])))

    def test_captions_go_below_widescreen_footage(self):
        fx, fy, fw, fh = fast_render.foreground_rect(1920, 1080)
        self.assertEqual((fw, fh), (1080, 608))
        self.assertGreaterEqual(fast_render.caption_y(fy, fh), fy + fh)

    def test_progress_text(self):
        self.assertEqual(str(Progress(0.5, "Rendering")), "Rendering  ·  50%")


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is required")
class RenderTests(unittest.TestCase):
    def test_renders_five_clips_in_play_order(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            source = temp / "src.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=s=640x360:r=30:d=20", "-f", "lavfi", "-i",
                            "sine=f=440:d=20", "-c:v", "libx264", "-preset", "ultrafast",
                            "-c:a", "aac", "-shortest", str(source)], check=True)
            moments = [Moment(i * 4, i * 4 + 2, 1 - i / 10, rank=i + 1, file=source,
                              caption=f"Caption {i + 1}",
                              words=[{"start": i * 4 + 0.2, "end": i * 4 + 0.6, "text": "hey"}])
                       for i in range(5)]
            updates = []
            out = fast_render.render_short(moments, "The SECRET Test", temp / "out",
                                           updates.append, allow_hardware=False)
            self.assertTrue(out.is_file())
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                    "format=duration:stream=width,height", "-of", "json",
                                    str(out)], capture_output=True, text=True)
            data = json.loads(probe.stdout)
            self.assertAlmostEqual(float(data["format"]["duration"]), 10, delta=0.5)
            self.assertEqual(data["streams"][0]["width"], 1080)
            self.assertEqual(updates[-1].fraction, 1.0)
            manifest = json.loads((temp / "out" / "short.json").read_text())
            self.assertEqual(manifest["play_order"], [3, 5, 2, 4, 1])


if __name__ == "__main__":
    unittest.main()
