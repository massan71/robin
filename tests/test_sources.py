"""Sources beside the engines: leak-site claims from a victim tracker and
public news, matched to the subject and fed to the report."""
import io
import json
import unittest
from tempfile import TemporaryDirectory
from unittest import mock

import llm
import pipeline
import sources


class FakeResponse:
    def __init__(self, body, status=200):
        self.status_code = status
        self.raw = io.BytesIO(body.encode())
        self.raw.read = (lambda read: lambda n, decode_content=True: read(n))(self.raw.read)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def serve(body, status=200):
    return mock.patch.object(sources, "get_over_tor",
                             return_value=(FakeResponse(body, status), "x"))


CLAIMS = [
    {"victim": "Nestlé", "group": "Onslaught", "attackdate": "2026-12-08T00:00:00+00:00",
     "claim_url": "http://onslaught.onion/nestle", "domain": "nestle.com", "data_size": "1.4 TB",
     "description": "employee and payroll data"},
    {"victim": "Brentwood Country Club", "group": "akira", "attackdate": "2026-09-08",
     "claim_url": "http://akira.onion/b"},
    {"victim": "Nestle - Partial", "group": "TheCabal", "attackdate": "2026-12-07",
     "url": "https://www.ransomware.live/id/x"},
]

FEED = """<rss><channel>
<item><title>Nestl&#233; confirms data breach - The Record</title><link>https://news.example/a</link>
<pubDate>Thu, 10 Dec 2026 10:00:00 GMT</pubDate><source url="x">The Record</source></item>
<item><title>Unrelated cereal news</title><link>https://news.example/b</link></item>
<item><title>Nestle hack</title><link>javascript:alert(1)</link></item>
</channel></rss>"""


class VictimTracker(unittest.TestCase):
    def test_only_claims_that_name_the_subject_newest_first(self):
        with serve(json.dumps(CLAIMS)):
            found = sources.ransomware_victims(["nestle"], session=object())
        self.assertEqual([r["link"] for r in found],
                         ["http://onslaught.onion/nestle", "https://www.ransomware.live/id/x"])
        self.assertIn("Onslaught", found[0]["title"])
        self.assertIn("1.4 TB", found[0]["source_text"])
        self.assertIn("payroll", found[0]["source_text"])

    def test_rate_limits_and_bad_bodies_mean_nothing(self):
        for body, status in (("[]", 429), ("not json", 200), ('{"a": 1}', 200)):
            with self.subTest(status=status, body=body), serve(body, status):
                self.assertEqual(sources.ransomware_victims(["nestle"], session=object()), [])
        self.assertEqual(sources.ransomware_victims([]), [])


class PublicNews(unittest.TestCase):
    def test_headlines_on_subject_with_https_links_only(self):
        with serve(FEED):
            found = sources.public_reports(["nestle"], session=object())
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["title"],
                         "Public report: Nestlé confirms data breach (The Record, 2026-12-10)")
        self.assertEqual(found[0]["cite_as"], "The Record, 2026-12-10")
        self.assertEqual(found[0]["link"], "https://news.example/a")
        self.assertFalse(found[0]["fetch"])
        self.assertIn("open internet", found[0]["source_text"])


    def test_two_reports_from_one_outlet_on_one_day_get_distinct_labels(self):
        item = ("<item><title>Nestle breach {} - WSJ</title><link>https://n/{}</link>"
                "<pubDate>Thu, 10 Dec 2026 10:00:00 GMT</pubDate><source>WSJ</source></item>")
        with serve("<rss>" + item.format("a", 1) + item.format("b", 2) + "</rss>"):
            found = sources.public_reports(["nestle"], session=object())
        self.assertEqual([r["cite_as"] for r in found], ["WSJ, 2026-12-10", "WSJ, 2026-12-10 (2)"])


class InTheRun(unittest.TestCase):
    def test_claims_and_headlines_reach_the_report_without_fetching_headlines(self):
        claim = {"title": "Ransomware claim: Nestlé by Onslaught", "link": "http://ons.onion/n",
                 "source_text": "Victim: Nestlé\nClaimed by ransomware group: Onslaught"}
        news = {"title": "Public report: Nestlé confirms breach", "link": "https://news/a",
                "cite_as": "The Record, 2026-12-10",
                "fetch": False, "source_text": "Headline: Nestlé confirms breach"}
        fetched, summarized = [], []
        patches = [
            mock.patch.object(pipeline, "plan_query", return_value=llm.SearchPlan(
                queries=["nestle leak", "nestle breach"], question="q")),
            mock.patch.object(pipeline, "review_search", return_value=[]),
            mock.patch.object(pipeline, "filter_results", side_effect=lambda m, q, rs, **k: []),
            mock.patch.object(pipeline, "generate_summary",
                              side_effect=lambda m, q, pages, **k: summarized.append(pages) or "## Answer\n- x"),
            mock.patch.object(pipeline, "suggest_pivots", return_value=[]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with TemporaryDirectory() as tmp:
            inv = pipeline.run_investigation(
                None, "nestle", "m",
                search_fn=lambda q, t: {"results": [{"title": "Data leak shop", "link": "http://x.onion/"}],
                                        "stats": {"engines": [{"status": "ok"}]}},
                scrape_fn=lambda rs, *a: fetched.extend(r["link"] for r in rs) or {},
                extra_sources=lambda subject: [claim, news],
                llm_factory=lambda: mock.Mock(), investigations_dir=tmp)
        self.assertEqual(inv.status, pipeline.STATUS_OK)
        self.assertEqual(fetched, ["http://ons.onion/n"], "the headline is never fetched")
        pages = summarized[0]
        self.assertIn("could not be read over Tor", pages["http://ons.onion/n"])
        self.assertEqual(pages["The Record, 2026-12-10"], "Headline: Nestlé confirms breach")
        self.assertNotIn("https://news/a", pages, "the report cites the short label")
        self.assertIn("https://news/a", [r["link"] for r in inv.filtered],
                      "the Sources panel keeps the link")
        self.assertNotIn("source_text", json.dumps(inv.to_record()))


if __name__ == "__main__":
    unittest.main()
