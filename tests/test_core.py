"""Fast automated checks for Shorts Studio (run python -m unittest test_studio_services)."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from shorts_builder.models import Boundary
from shorts_builder.processing.boundaries import (
    analyze_video, parse_scene_log, parse_silences, score_candidates, select_boundaries,
)
from shorts_builder.processing.media import probe_video
from shorts_builder.processing.clips import split_video


class BoundaryTests(unittest.TestCase):
    def test_scene_metadata_parsing(self):
        text = "frame:0 pts:100 pts_time:10.0\nlavfi.scene_score=0.5320\n"
        self.assertEqual(parse_scene_log(text), [(10.0, 0.532)])

    def test_audio_pause_parsing(self):
        text = "[silencedetect] silence_start: 8.9\n[silencedetect] silence_end: 9.4 | silence_duration: 0.5"
        self.assertEqual(parse_silences(text), [(8.9, 9.4)])

    def test_multisignal_priority(self):
        c = score_candidates([(10, .5), (20, .5)], [(9.7, 10.2)],
                             [(9.9, 10.1)], 30)
        self.assertGreater(c[0].score, c[1].score)
        self.assertIn("black frame", c[0].evidence)

    def test_grouping_not_every_camera_change(self):
        cuts = [Boundary(x, 45, "visual") for x in (3, 6, 12, 15, 25, 29, 41)]
        selected = select_boundaries(cuts, 52, minimum=5, target=13, maximum=24)
        self.assertLess(len(selected), len(cuts))
        self.assertTrue(all(b.seconds > 0 for b in selected))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg and FFprobe required")
class FfmpegIntegrationTests(unittest.TestCase):
    def test_detect_split_preserve_prior_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "two_scenes.mp4"
            command = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=red:s=160x120:r=10:d=7",
                "-f", "lavfi", "-i", "color=c=blue:s=160x120:r=10:d=7",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
            ]
            subprocess.run(command, check=True, capture_output=True)
            duration, suggestions, candidates = analyze_video(
                path, minimum=4, target=7, maximum=11)
            self.assertAlmostEqual(duration, 14, delta=.2)
            self.assertTrue(any(abs(c.seconds-7) < .3 for c in candidates))
            self.assertTrue(any(abs(c.seconds-7) < .3 for c in suggestions))
            parent = Path(temp) / "results"
            first = split_video(path, [7], parent)
            second = split_video(path, [7], parent)
            self.assertNotEqual(first, second)
            self.assertEqual(len(list(first.glob("clip_*.mp4"))), 2)
            self.assertEqual(len(list(second.glob("clip_*.mp4"))), 2)
            self.assertTrue((first / "cuts.csv").exists())
            clip_duration, _ = probe_video(first / "clip_0000.mp4")
            self.assertAlmostEqual(clip_duration, 7, delta=.5)


if __name__ == "__main__":
    unittest.main()
