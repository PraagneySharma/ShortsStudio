"""Tests for the weekly review: numbers in, report and daily-run changes out."""
import random
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from shorts_builder.services import analytics, publishing
from shorts_builder.workflows import daily, review

TODAY = date(2026, 12, 7)


class FakeClient:
    """Stands in for the YouTube APIs."""

    def __init__(self, public, metrics=None, curves=None, unavailable=None):
        self.public, self.metrics, self.curves = public, metrics or {}, curves or {}
        self.unavailable = unavailable
        self.queries = []

    def public_stats(self, ids):
        return {i: dict(self.public[i]) for i in ids if i in self.public}

    def video_metrics(self, vid, start, end):
        if self.unavailable:
            raise analytics.AnalyticsUnavailable(self.unavailable)
        self.queries.append((vid, start, end))
        return dict(self.metrics.get(vid, {}))

    def retention(self, vid, start, end):
        return list(self.curves.get(vid, []))


def make_history(folder, shorts):
    """shorts: [(yt_id, creator, kind, source, clip_seconds, views, stay, days_old, hook)]"""
    history = daily.History(Path(folder) / "history.json")
    public, metrics, curves = {}, {}, {}
    for n, (yt, creator, kind, source, clip, views, stay, age, hook) in enumerate(shorts):
        published = datetime(2026, 12, 7, 15) - timedelta(days=age)
        history.videos[f"src{n}"] = {
            "status": "uploaded", "youtube_url": f"https://www.youtube.com/watch?v={yt}",
            "uploaded_at": published.isoformat(), "rendered_at": published.isoformat(),
            "short_title": f"Top 5 {creator} {kind} Moments", "channel": f"{creator} Clips",
            "source": source, "clip_seconds": clip,
            "captions": ["One", "Two", hook, "Four", "Five"],
            "clips": [{"rank": r, "seconds": clip, "heat": 0.5} for r in range(1, 6)],
        }
        public[yt] = {"title": "t", "published_at": published.isoformat() + "Z",
                      "privacy": "public", "public_views": views, "public_likes": 3,
                      "public_comments": 1, "length_seconds": clip * 5}
        metrics[yt] = {"views": views, "engagedViews": int(views * stay),
                       "averageViewPercentage": 40.0 + stay * 20, "likes": views // 50,
                       "subscribersGained": views // 500}
        curves[yt] = [(i / 100, max(0.1, 1 - i / 100 * (1.5 - stay))) for i in range(0, 101, 5)]
    return history, FakeClient(public, metrics, curves)


GOOD, BAD = "search:kai cenat funny moments", "search:xqc funny moments"


def channel(n_good=6, n_bad=6, age=5):
    rows = []
    for i in range(n_good):
        rows.append((f"g{i}", "Kai Cenat", "CRAZIEST", GOOD, 12, 20000 + i * 1000, 0.7, age,
                     f"He Did WHAT {i}"))
    for i in range(n_bad):
        rows.append((f"b{i}", "xQc", "FUNNIEST", BAD, 24, 400 + i * 50, 0.35, age,
                     f"Nobody Expected THIS {i}"))
    return rows


class AnalyticsHelpersTests(unittest.TestCase):
    def test_ids_and_durations(self):
        self.assertEqual(analytics.video_id("https://www.youtube.com/watch?v=abc&t=1"), "abc")
        self.assertEqual(analytics.video_id("https://youtube.com/shorts/xyz"), "xyz")
        self.assertEqual(analytics.iso_seconds("PT1M58S"), 118)
        self.assertEqual(analytics.iso_seconds("PT45S"), 45)
        self.assertIsNone(analytics.iso_seconds("nonsense"))

    def test_has_scope(self):
        creds = SimpleNamespace(scopes=publishing.SCOPES[:2])
        self.assertFalse(publishing.has_scope(creds, publishing.ANALYTICS_SCOPE))
        creds.scopes = publishing.SCOPES
        self.assertTrue(publishing.has_scope(creds, publishing.ANALYTICS_SCOPE))
        self.assertIn(publishing.ANALYTICS_SCOPE, publishing.SCOPES)

    def test_collect_uses_first_week_and_skips_too_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            history, client = make_history(tmp, [
                ("old", "A", "FUNNIEST", GOOD, 18, 100, 0.5, 20, "h"),
                ("new", "A", "FUNNIEST", GOOD, 18, 100, 0.5, 0, "h")])
            entries = {analytics.video_id(e["youtube_url"]): e for e in history.videos.values()}
            stats, warning = analytics.collect(entries, client, today=TODAY, log=lambda m: None)
        self.assertIsNone(warning)
        vid, start, end = client.queries[0]
        self.assertEqual((vid, (end - start).days), ("old", analytics.WINDOW_DAYS - 1))
        self.assertEqual(len(client.queries), 1)  # today's upload has no analytics yet
        self.assertIn("retention", stats["old"])

    def test_collect_without_analytics_permission_keeps_public_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            history, client = make_history(tmp, channel(2, 2))
            client.unavailable = "Run daily auth"
            entries = {analytics.video_id(e["youtube_url"]): e for e in history.videos.values()}
            stats, warning = analytics.collect(entries, client, today=TODAY, log=lambda m: None)
        self.assertEqual(warning, "Run daily auth")
        self.assertEqual(stats["g0"]["public_views"], 20000)
        rows = review.build_rows(history.videos, stats)
        self.assertEqual(rows[0]["measured_by"], "public count")
        self.assertIsNone(rows[0]["stay"])


class AnalysisTests(unittest.TestCase):
    def rows(self, shorts):
        with tempfile.TemporaryDirectory() as tmp:
            history, client = make_history(tmp, shorts)
            entries = {analytics.video_id(e["youtube_url"]): e for e in history.videos.values()}
            stats, _ = analytics.collect(entries, client, today=TODAY, log=lambda m: None)
            return review.build_rows(history.videos, stats)

    def test_rows_carry_choices_and_results(self):
        row = self.rows(channel(1, 0))[0]
        self.assertEqual((row["creator"], row["kind"], row["clip_seconds"]),
                         ("Kai Cenat", "CRAZIEST", 12))
        self.assertAlmostEqual(row["stay"], 0.7, places=2)
        self.assertEqual(review.first_hook(row), "He Did WHAT 0")  # rank 3 plays first

    def test_parse_title_and_old_entries(self):
        self.assertEqual(review.parse_title("Top 5 Kai Cenat And Duke Dennis FUNNIEST Moments"),
                         ("Kai Cenat And Duke Dennis", "FUNNIEST"))
        self.assertEqual(review.parse_title("He Should NOT Have Said That"), (None, None))
        self.assertEqual(review.captions_of({"description": "#1 A\n#2 B\n\nClips from x"}),
                         ["A", "B"])

    def test_compare_shrinks_small_groups(self):
        rows = self.rows(channel(6, 6))
        table = review.compare(rows, "creator")
        self.assertEqual(table[0]["value"], "Kai Cenat")
        self.assertGreater(table[0]["lift"], 1.5)
        self.assertLess(table[-1]["lift"], 0.7)
        one = self.rows(channel(1, 6))
        small = {t["value"]: t for t in review.compare(one, "creator")}["Kai Cenat"]
        self.assertLess(small["lift"], table[0]["lift"])  # one Short can't prove much

    def test_learn_needs_enough_judged_shorts(self):
        rows = review.judged(self.rows(channel(2, 2)))
        learned = review.learn(rows, previous={"source_weights": {GOOD: 1.5}})
        self.assertFalse(learned["applied"])
        self.assertEqual(learned["source_weights"], {GOOD: 1.5})  # earlier lessons kept
        young = review.judged(self.rows(channel(6, 6, age=1)))
        self.assertEqual(young, [])

    def test_learn_rewards_winners(self):
        learned = review.learn(review.judged(self.rows(channel(6, 6))))
        self.assertTrue(learned["applied"])
        self.assertGreater(learned["source_weights"][GOOD], 1.5)
        self.assertEqual(learned["source_weights"][BAD], review.MIN_WEIGHT)
        self.assertEqual(learned["kinds"], {"best": ["CRAZIEST"], "worst": ["FUNNIEST"]})
        self.assertTrue(learned["hooks"]["best"][0].startswith("He Did WHAT"))
        self.assertEqual(learned["clip_seconds"]["best"], 12)
        guidance = review.caption_guidance(learned)
        self.assertIn("CRAZIEST", guidance)
        self.assertIn("avoid this style", guidance)

    def test_retention_by_clip(self):
        rows = self.rows(channel(3, 3))
        drops = review.retention_by_clip(rows)
        self.assertEqual([d[1] for d in drops], [f"#{r}" for r in review.PLAY_ORDER])
        self.assertTrue(all(0 <= d[2] <= 1 for d in drops))
        self.assertAlmostEqual(review.watch_at([(0, 1.0), (1, 0.0)], 0.25), 0.75)

    def test_report_names_winners_and_changes(self):
        rows = review.judged(self.rows(channel(6, 6)))
        learned = review.learn(rows)
        text = review.write_report(rows, rows, learned, today=TODAY)
        self.assertIn("## Winners", text)
        self.assertIn("Top 5 Kai Cenat CRAZIEST Moments", text.split("## Weakest")[0])
        self.assertIn("Top 5 xQc FUNNIEST Moments", text.split("## Weakest")[1])
        self.assertIn("More Shorts from: kai cenat funny moments", text)
        self.assertIn("Clip length: 12s clips", text)
        empty = review.write_report([], [], {"applied": False}, warning="Run auth", today=TODAY)
        self.assertIn("nothing can be judged", empty)
        self.assertIn("Run auth", empty)


class FeedbackTests(unittest.TestCase):
    def test_clip_lengths_take_turns_then_favour_the_winner(self):
        self.assertEqual(review.choose_clip_seconds({}, []), 12)
        self.assertEqual(review.choose_clip_seconds({}, [12, 18]), 24)
        learned = {"clip_seconds": {"best": 18}}
        rng = random.Random(1)
        picks = [review.choose_clip_seconds(learned, [], rng) for _ in range(200)]
        self.assertGreater(picks.count(18), 100)
        self.assertGreater(picks.count(12) + picks.count(24), 40)

    def test_review_due(self):
        self.assertTrue(review.review_due({}))
        now = datetime(2026, 12, 7, 10)
        self.assertFalse(review.review_due({"reviewed_at": "2026-12-03T10:00:00"}, now))
        self.assertTrue(review.review_due({"reviewed_at": "2026-11-30T10:00:00"}, now))

    def test_weights_change_source_share_and_used_sources_step_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = daily.History(Path(tmp) / "h.json")
            lists = {"ytsearch15:good": [{"id": f"g{i}", "duration": 600} for i in range(6)],
                     "ytsearch15:bad": [{"id": f"b{i}", "duration": 600} for i in range(6)]}
            cfg = {**daily.DEFAULT_CONFIG, "trending": {"enabled": False},
                   "sources": [{"search": "bad"}, {"search": "good"}]}
            learned = {"source_weights": {"search:good": 2.0, "search:bad": 0.5}}
            found = daily.discover(cfg, history, lister=lambda t, n: lists[t],
                                   log=lambda m: None, learned=learned)
            first_six = [c["id"][0] for c in found[:6]]
            self.assertEqual(first_six.count("g"), 5)
            self.assertEqual(found[0]["source"], "search:good")
            # Without weights, a source used in the last few days goes behind the others.
            history.videos["x"] = {"source": "search:bad", "rendered_at": datetime.now().isoformat()}
            found = daily.discover(cfg, history, lister=lambda t, n: lists[t], log=lambda m: None)
            self.assertEqual(found[0]["id"], "g0")


class ChannelTests(unittest.TestCase):
    def test_one_clip_formats_test_their_own_lengths_and_use_titles_as_hooks(self):
        self.assertEqual(review.clip_arms("speech"), (30, 42, 55))
        self.assertEqual(review.choose_clip_seconds({}, [], arms=review.clip_arms("split")), 15)
        row = {"layout": "speech", "title": "Discipline Is EVERYTHING", "captions": [""]}
        self.assertEqual(review.first_hook(row), "Discipline Is EVERYTHING")
        self.assertEqual(review.clip_edges({"layout": "split", "clips": []})[0], 0.2)

    def test_extra_channel_review_uses_its_own_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            history, client = make_history(tmp, channel(6, 6))
            for e in history.videos.values():
                e["uploaded_at"] = datetime.now().isoformat()
            path = review.run_review(history, client=client, log=lambda m: None,
                                     learned_file=tmp / "core_learned.json",
                                     report_dir=tmp / "reports", snapshot_dir=tmp / "snap",
                                     today=TODAY, use_ai=False, channel="Core_P", layout="split")
            self.assertEqual(path.name, "weekly_review_2026-12-07_Core_P.md")
            self.assertIn("Weekly review of Core_P", path.read_text())
        self.assertTrue(str(review.learned_path("Core_P")).endswith(
            str(Path("channels") / "Core_P" / "learned.json")))


class EndToEndTests(unittest.TestCase):
    def test_run_review_writes_report_learned_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            history, client = make_history(tmp, channel(6, 6))
            for e in history.videos.values():
                e["uploaded_at"] = datetime.now().isoformat()
            path = review.run_review(history, client=client, log=lambda m: None,
                                     learned_file=tmp / "learned.json", report_dir=tmp / "reports",
                                     snapshot_dir=tmp / "snap", today=TODAY, use_ai=False)
            self.assertTrue(path.is_file())
            learned = review.load_learned(tmp / "learned.json")
            self.assertTrue(learned["applied"])
            self.assertTrue(list((tmp / "snap").glob("stats_*.json")))
            saved = daily.History(tmp / "history.json")
            self.assertEqual(saved.videos["src0"]["stats"]["views"], 20000)

    def test_daily_run_reviews_weekly_and_uses_the_plan(self):
        from tests.test_daily import FakeUploader, FakeWorkflow, config, entry
        import unittest.mock
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            history = daily.History(folder / "h.json")
            history.videos["old"] = {"status": "uploaded", "youtube_url": "u", "uploaded_at": "2026-01-01T00:00:00"}
            calls = []
            learned = {"clip_seconds": {"best": 18}, "kinds": {"best": ["CRAZIEST"]}}

            def reviewer(h, log):
                calls.append(h)
                return folder / "report.md"
            workflow = FakeWorkflow(folder)
            with unittest.mock.patch.object(daily, "_flat_entries",
                                            lambda t, n: [entry("v1"), entry("v2")]), \
                    unittest.mock.patch.object(review, "load_learned", lambda *a: learned):
                runner = daily.Runner(config(sources=[{"search": "x"}], weekly_review={"enabled": True}),
                                      history, workflow, log=lambda m: None, uploader=FakeUploader(),
                                      learned={}, reviewer=reviewer, rng=random.Random(0))
                runner.run(count=1)
            self.assertEqual(len(calls), 1)
            self.assertIn("CRAZIEST", workflow.plans[0]["guidance"])
            self.assertIn(workflow.plans[0]["clip_seconds"], review.CLIP_ARMS)
            made = history.videos["v1"]
            self.assertEqual((made["creator"], made["kind"], made["source"]),
                             ("X", None, "search:x"))  # the searched name
            self.assertEqual(len(made["clips"]), 5)
            self.assertEqual(made["captions"][0], "Hook 1")


if __name__ == "__main__":
    unittest.main()
