"""Search speed and precision: ranking before the result cap, every engine at
once, and a deadline so a hung engine cannot hold the search."""
import time
import unittest
from unittest import mock

import search


def tagged(title, link, engine="E1", pos=0):
    return {"title": title, "link": link, "_engine": engine, "_pos": pos}


class Ranking(unittest.TestCase):
    def test_a_result_on_topic_outranks_one_that_merely_arrived_first(self):
        ranked = search._rank_results([
            tagged("Cheap VPN deals", "http://a.onion/", pos=0),
            tagged("Acme Corp data leak dump", "http://b.onion/", pos=7),
        ], "acme data leak")
        self.assertEqual([r["link"] for r in ranked], ["http://b.onion/", "http://a.onion/"])

    def test_the_name_outweighs_the_word_leak(self):
        ranked = search._rank_results([
            tagged("Data Leak - Digital Shop", "http://generic.onion/", pos=0),
            tagged("Nestle internal files", "http://named.onion/", pos=9),
        ], "nestle leak")
        self.assertEqual(ranked[0]["link"], "http://named.onion/")

    def test_engines_agreeing_on_a_page_lift_it(self):
        ranked = search._rank_results([
            tagged("Leak forum one", "http://solo.onion/", engine="E1"),
            tagged("Leak forum two", "http://shared.onion/", engine="E1"),
            tagged("Leak forum two", "http://shared.onion/", engine="E2"),
            tagged("Leak forum two", "http://shared.onion/", engine="E3"),
        ], "leak forum")
        self.assertEqual(ranked[0]["link"], "http://shared.onion/")
        self.assertEqual(len(ranked), 2)

    def test_word_forms_match_and_the_address_counts(self):
        ranked = search._rank_results([
            tagged("Untitled", "http://x.onion/"),
            tagged("Untitled", "http://y.onion/ransomware-leaks/"),
        ], "ransomware leaked")
        self.assertEqual(ranked[0]["link"], "http://y.onion/ransomware-leaks/")

    def test_output_is_plain_results_without_internal_tags(self):
        ranked = search._rank_results([tagged("Acme leak", "http://a.onion/")], "acme")
        self.assertEqual(ranked, [{"title": "Acme leak", "link": "http://a.onion/"}])

    def test_ties_keep_engine_order(self):
        ranked = search._rank_results([
            tagged("same words", "http://first.onion/", engine="E1", pos=0),
            tagged("same words", "http://second.onion/", engine="E2", pos=0),
        ], "nothing in common")
        self.assertEqual([r["link"] for r in ranked], ["http://first.onion/", "http://second.onion/"])


def fake_engine(delays, links_for=None):
    """A fetch_search_results_detailed stand-in: sleeps per endpoint, then answers."""
    def fetch(endpoint, query):
        time.sleep(delays.get(endpoint, 0.05))
        links = (links_for or {}).get(endpoint, [{"title": "Acme leak page", "link": "http://r.onion/"}])
        return search._engine_record(endpoint, search.ENGINE_OK, links, http_status=200)
    return fetch


class Concurrency(unittest.TestCase):
    def test_every_engine_runs_at_once_whatever_the_thread_setting(self):
        delays = {e: 0.4 for e in search.DEFAULT_SEARCH_ENGINES}
        with mock.patch.object(search, "fetch_search_results_detailed", fake_engine(delays)):
            start = time.monotonic()
            out = search.get_search_results_detailed("acme leak", max_workers=1)
            elapsed = time.monotonic() - start
        # One at a time would take 0.4 s x the number of engines.
        self.assertLess(elapsed, 1.5)
        self.assertEqual(out["stats"]["engines_answered"], len(search.DEFAULT_SEARCH_ENGINES))

    def test_a_hung_engine_is_cut_off_at_the_deadline(self):
        slow = search.DEFAULT_SEARCH_ENGINES[0]
        delays = {slow: 5}
        with mock.patch.object(search, "fetch_search_results_detailed", fake_engine(delays)):
            start = time.monotonic()
            out = search.get_search_results_detailed("acme leak", deadline=0.5)
            elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2)
        engines = out["stats"]["engines"]
        self.assertEqual(engines[0]["status"], search.ENGINE_FAILED)
        self.assertIn("no answer within", engines[0]["error"])
        self.assertEqual(out["stats"]["engines_answered"], len(search.DEFAULT_SEARCH_ENGINES) - 1)
        # Engine records stay in SEARCH_ENGINES order even with a straggler.
        self.assertEqual([e["engine"] for e in engines], [e["name"] for e in search.SEARCH_ENGINES])

    def test_the_cap_keeps_the_best_results_not_the_fastest(self):
        fast, slow = search.DEFAULT_SEARCH_ENGINES[0], search.DEFAULT_SEARCH_ENGINES[1]
        links = {e: [] for e in search.DEFAULT_SEARCH_ENGINES}
        links[fast] = [{"title": "Unrelated market %d" % i, "link": "http://m%d.onion/" % i} for i in range(5)]
        links[slow] = [{"title": "Acme Corp leak archive", "link": "http://acme.onion/"}]
        delays = {e: 0.01 for e in search.DEFAULT_SEARCH_ENGINES}
        delays[slow] = 0.3
        with mock.patch.object(search, "fetch_search_results_detailed", fake_engine(delays, links)):
            out = search.get_search_results_detailed("acme leak")
        self.assertEqual(out["results"][0]["link"], "http://acme.onion/")


if __name__ == "__main__":
    unittest.main()
