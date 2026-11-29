"""Tests for picking trending people out of Google Trends."""
import json
import unittest
from unittest.mock import patch

from shorts_builder.services import trends

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>
<item><title>thunder vs bucks</title><ht:approx_traffic>500+</ht:approx_traffic></item>
<item><title>kai cenat</title><ht:approx_traffic>200,000+</ht:approx_traffic>
  <ht:news_item><ht:news_item_title>Kai Cenat responds to drama</ht:news_item_title></ht:news_item></item>
<item><title>weather tomorrow</title><ht:approx_traffic>100,000+</ht:approx_traffic></item>
<item><title>donald trump</title><ht:approx_traffic>50,000+</ht:approx_traffic>
  <ht:news_item><ht:news_item_title>Trump speech with IShowSpeed cameo</ht:news_item_title></ht:news_item></item>
</channel></rss>"""


class TrendsTests(unittest.TestCase):
    def setUp(self):
        self.items = trends.fetch_trends(fetch=lambda url: RSS)

    def test_parses_and_sorts_by_traffic(self):
        self.assertEqual([i["term"] for i in self.items],
                         ["kai cenat", "weather tomorrow", "donald trump", "thunder vs bucks"])
        self.assertEqual(self.items[0]["traffic"], 200000)
        self.assertEqual(self.items[0]["news"], ["Kai Cenat responds to drama"])

    @patch.dict("os.environ", {"OPENROUTER_API_KEY": ""})
    def test_heuristic_without_ai_skips_non_people(self):
        self.assertEqual(trends.pick_people(self.items, 4), ["Kai Cenat", "Donald Trump"])

    @patch.dict("os.environ", {"OPENROUTER_API_KEY": ""})
    def test_watchlist_names_in_the_news_come_first(self):
        people = trends.pick_people(self.items, 2, watchlist=["IShowSpeed"])
        self.assertEqual(people, ["IShowSpeed", "Kai Cenat"])

    def test_ai_answer_is_used_when_available(self):
        def request_fn(request):
            if request.full_url.endswith("/models"):
                return json.dumps({"data": [{"id": "x/llama-3.3-70b:free"}]})
            return json.dumps({"choices": [{"message": {"content":
                '[{"name": "GTA 6", "angle": "rage"}, {"name": "Kai Cenat", "angle": "nope"}]'}}]})
        topics = trends.pick_topics(self.items, 3, key="k", request_fn=request_fn)
        self.assertEqual(topics, [{"name": "GTA 6", "angle": "RAGE"},
                                  {"name": "Kai Cenat", "angle": "FUNNIEST"}])

    @patch.dict("os.environ", {"OPENROUTER_API_KEY": ""})
    def test_sad_news_is_skipped(self):
        items = self.items + [{"term": "dylan dreyer", "traffic": 900000,
                               "news": ["SAD UPDATE: Dylan Dreyer's painful moment"]},
                              {"term": "steph curry", "traffic": 10,
                               "news": ["Curry hits game-winning shot"]}]
        self.assertEqual(trends.pick_people(items, 5),
                         ["Kai Cenat", "Donald Trump", "Steph Curry"])
        self.assertNotIn("SADDEST", trends.ANGLES)


if __name__ == "__main__":
    unittest.main()
