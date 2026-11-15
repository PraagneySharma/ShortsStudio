"""Regression tests for context-aware moment detection and review learning."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from shorts_builder.models import Boundary
from shorts_builder.processing.feedback import FeedbackStore, cue_tags
from shorts_builder.processing.smart import (
    analyze_smart, choose_moments, score_smart_candidate, _candidate_pool)
from shorts_builder.processing.transcript import (
    speech_context, speech_gap_candidates, transcribe_video)
from shorts_builder.processing.visual_context import FrameSampler
from shorts_builder.processing.vlm import judge_boundary
from shorts_builder.workflows.pipeline import StudioWorkflow


def fake_context(**overrides):
    data = {"topic_shift": None, "crossing": False,
            "unfinished": False, "sentence_end": False,
            "speech_gap": 0.0, "left": "", "right": ""}
    data.update(overrides)
    return data


class SmartScoringTests(unittest.TestCase):
    def test_rejects_camera_cut_during_unfinished_speech(self):
        shot = Boundary(15, 43, "visual change")
        ongoing = score_smart_candidate(
            shot, fake_context(topic_shift=.9, unfinished=True), .05)
        finished = score_smart_candidate(
            shot, fake_context(topic_shift=.9, sentence_end=True), .8)
        self.assertGreater(finished.score, ongoing.score+35)
        self.assertIn("speech continues", ongoing.evidence)

    def test_black_transition_stays_a_candidate(self):
        scene = Boundary(32, 70, "visual change + black frame")
        proposal = score_smart_candidate(scene, fake_context(), 0.15)
        self.assertGreaterEqual(proposal.score, 56)
        self.assertIn("black frame", proposal.evidence)

    def test_strong_visual_shift_without_speech(self):
        scene = Boundary(20, 52, "visual change")
        score = score_smart_candidate(scene, fake_context(), .95)
        self.assertGreaterEqual(score.score, 56)

    def test_long_moment_not_split_by_timing_fallback(self):
        low = [Boundary(12, 44, "visual change"),
               Boundary(20, 38, "visual change"),
               Boundary(42, 39, "visual change")]
        self.assertEqual(choose_moments(low, 65, 5, 15, 35), [])

    def test_suppresses_nearby_high_scoring_camera_cuts(self):
        proposals = [Boundary(17, 70, "topic shift"),
                     Boundary(19, 60, "topic shift"),
                     Boundary(46, 67, "topic shift")]
        self.assertEqual(
            [p.seconds for p in choose_moments(proposals, 80, 5, 15, 35)],
            [17, 46])

    def test_speech_pauses_added_without_visual_cut(self):
        words = [
            {"start": 0, "end": 5, "text": "first."},
            {"start": 8, "end": 10, "text": "second"},
        ]
        pool = _candidate_pool([], words, 40)
        self.assertEqual(len(pool), 1)
        self.assertAlmostEqual(pool[0].seconds, 6.5)

    def test_speech_context_avoids_cutting_in_middle_of_word(self):
        words = [
            {"start": 1, "end": 2, "text": "First"},
            {"start": 2, "end": 3.5, "text": "continuation"},
            {"start": 3.5, "end": 5, "text": "here."}
        ]
        self.assertTrue(speech_context(words, 2.5)["crossing"])

    def test_audio_pause_inferred_from_words(self):
        words = [{"start": 1, "end": 2, "text": "done."},
                 {"start": 4, "end": 5, "text": "new"}]
        self.assertEqual(speech_gap_candidates(words), [3.0])


class FeedbackTests(unittest.TestCase):
    def test_learning_from_explicit_rejections_changes_future_score(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "original.mp4"
            source.write_bytes(b"fake footage")
            store = FeedbackStore(root)
            assert store.learned_bias("visual change + audio pause") == 0
            for _ in range(7):
                store.record(source, 10, "visual change + audio pause", False)
            self.assertLess(store.learned_bias("visual change + audio pause"), 0)
            self.assertEqual(len(store.entries()), 7)
            text = store.path.read_text(encoding="utf-8")
            self.assertNotIn(str(source), text)
            self.assertNotIn("fake footage", text)
            self.assertIn("visual change", cue_tags("visual change + speech continues"))

    def test_explicit_edits_remembered_for_same_source(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "source.mp4"
            source.write_bytes(b"footage")
            history = FeedbackStore(root)
            history.record(source, 13.0, "visual change", True)
            history.record(source, 23.0, "audio pause", False)
            history.record(source, 13.0, "visual change", False)
            self.assertEqual(history.overrides(source), {13.0: False, 23.0: False})
            source.write_bytes(b"changed footage")
            self.assertEqual(history.overrides(source), {})

    def test_feedback_changes_scoring_not_raw_events(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "input.mp4"
            source.write_bytes(b"x")
            store = FeedbackStore(root)
            for _ in range(8):
                store.record(source, 15, "visual change", False)
            regular = score_smart_candidate(
                Boundary(20, 45, "visual change"), fake_context(), .5)
            adjusted = score_smart_candidate(
                Boundary(20, 45, "visual change"), fake_context(), .5, store)
            self.assertLess(adjusted.score, regular.score)


class TranscriptCacheTests(unittest.TestCase):
    def test_local_cache_avoids_transcribing_twice(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "source.mp4"
            source.write_bytes(b"dummy")
            mock_segment = SimpleNamespace(
                words=[SimpleNamespace(start=1.0, end=1.4, word="Hello")])
            with patch("faster_whisper.WhisperModel") as constructor:
                constructor.return_value.transcribe.return_value = (
                    [mock_segment], SimpleNamespace(language="en"))
                first = transcribe_video(source, model="tiny", cache_root=root)
                second = transcribe_video(source, model="tiny", cache_root=root)
            self.assertEqual(first, second)
            self.assertEqual(first["words"][0]["text"], "Hello")
            constructor.assert_called_once()


class OptionalCloudReviewTests(unittest.TestCase):
    def test_api_request_contains_only_two_frames_and_excerpt(self):
        seen = []
        def mock_request(request):
            data = json.loads(request.data)
            seen.append(data)
            return json.dumps({
                "choices": [{"message": {
                    "content": '{"same_moment":false,"confidence":0.91,"reason":"new topic"}'
                }}]
            }).encode()
        result = judge_boundary(
            b"jpeg1", b"jpeg2",
            "He finished the story.", "A new story started.",
            api_key="test-only", request_fn=mock_request)
        self.assertEqual(result, (True, .91, "new topic"))
        parts = seen[0]["messages"][1]["content"]
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(x["type"] == "image_url" for x in parts[1:]))
        self.assertNotIn("video_path", json.dumps(seen))

    def test_cloud_review_requires_explicit_key(self):
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": ""}):
            with self.assertRaises(ValueError):
                judge_boundary(b"x", b"y", "", "")


class WorkflowSmartModeTests(unittest.TestCase):
    @patch("shorts_builder.workflows.pipeline.analyze_smart")
    def test_smart_route_passes_config(self, mocked):
        mocked.return_value = (100, [], [])
        workflow = StudioWorkflow(Path("test-workspace"))
        workflow.analyze("sample.mp4", 5, 15, 35,
                         mode="smart", whisper_model="base", use_cloud=False)
        self.assertEqual(mocked.call_args.kwargs["cache_root"],
                         Path("test-workspace"))
        self.assertEqual(mocked.call_args.kwargs["whisper_model"], "base")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg is required")
class SmartIntegrationTests(unittest.TestCase):
    def test_video_with_strong_visual_change_and_no_audio(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "two_moments.mp4"
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "color=c=red:s=320x180:r=10:d=10",
                 "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=10:d=10",
                 "-filter_complex",
                 "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                 "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 str(source)], check=True, capture_output=True)
            with FrameSampler(source) as sampler:
                change = sampler.visual_shift(10, 20)
                self.assertGreater(change, .5)
            duration, selected, candidates = analyze_smart(
                source, 3, 7, 18, cache_root=root)
            self.assertAlmostEqual(duration, 20.0, delta=.2)
            self.assertTrue(any(8.5 < c.seconds < 11.5 for c in candidates))
            self.assertTrue(any(8.5 < c.seconds < 11.5 for c in selected),
                            "Strong, sustained context change should be selected.")
            # Explicit review feedback must suppress the same cut on reanalysis.
            known = next(c for c in selected if 8.5 < c.seconds < 11.5)
            history = FeedbackStore(root)
            history.record(source, known.seconds, known.evidence, False)
            _, later, _ = analyze_smart(source, 3, 7, 18, cache_root=root)
            self.assertFalse(any(abs(c.seconds-known.seconds) < .65 for c in later))
            history.record(source, known.seconds, known.evidence, True)
            _, corrected, _ = analyze_smart(source, 3, 7, 18, cache_root=root)
            self.assertTrue(any(abs(c.seconds-known.seconds) < .65 for c in corrected))


if __name__ == "__main__":
    unittest.main()
