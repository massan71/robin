"""Plain-language questions: the AI plans the searches, reviews what came back,
searches again when it should, and the question reaches every later step."""
import unittest
from tempfile import TemporaryDirectory
from unittest import mock

from langchain_core.language_models.fake_chat_models import FakeListChatModel

import llm
import llm_utils
import pipeline
import search


def model(*replies):
    return FakeListChatModel(responses=list(replies))


class Planning(unittest.TestCase):
    def test_a_question_becomes_keyword_queries_a_domain_and_a_focus(self):
        plan = llm.plan_query(model(
            '{"queries": ["acme.com leak", "Acme.com passwords", "acme combolist"], '
            '"domain": "corporate_espionage", "focus": "staff passwords", '
            '"question": "Are acme.com credentials leaked?"}'),
            "is my company acme.com on the dark web?")
        self.assertEqual(plan.queries, ["acme.com leak", "acme.com passwords", "acme combolist"])
        self.assertEqual(plan.domain, "corporate_espionage")
        self.assertEqual(plan.focus, "staff passwords")
        self.assertEqual(plan.question, "Are acme.com credentials leaked?")

    def test_fences_quotes_operators_and_long_queries_are_cleaned(self):
        plan = llm.plan_query(model(
            '```json\n{"queries": ["\\"lockbit\\" AND victims", "lockbit victims", '
            '"a very long query with far too many words in it"], "domain": "nonsense"}\n```'),
            "lockbit victims")
        self.assertEqual(plan.queries[0], "lockbit victims")
        self.assertEqual(len(plan.queries), 2, "the duplicate is dropped")
        self.assertLessEqual(len(plan.queries[1].split()), llm.MAX_QUERY_WORDS)
        self.assertIsNone(plan.domain, "an unknown domain is not trusted")

    def test_a_model_that_answers_with_a_bare_query_still_works(self):
        plan = llm.plan_query(model("lockbit leak site"), "lockbit new victims")
        self.assertEqual(plan.queries, ["lockbit leak site"])
        self.assertEqual(plan.question, "lockbit new victims")

    def test_a_useless_reply_falls_back_to_the_question_s_keywords(self):
        plan = llm.plan_query(model(""), "is my company acme.com on the dark web?")
        self.assertEqual(plan.queries, ["company acme.com"])

    def test_an_identifier_the_model_dropped_comes_back(self):
        plan = llm.plan_query(model('{"queries": ["gmail leak"]}'),
                              "where is john.doe@gmail.com exposed")
        self.assertTrue(any("john.doe@gmail.com" in q for q in plan.queries))
        self.assertEqual(plan.queries[0], "john.doe@gmail.com")


class Review(unittest.TestCase):
    RESULTS = [{"title": "LockBit 3.0 blog mirror", "link": "http://a.onion/"}]

    def test_enough_means_no_second_round(self):
        self.assertEqual(llm.review_search(model('{"enough": true, "queries": []}'),
                                           "lockbit victims", ["lockbit victims"],
                                           self.RESULTS), [])

    def test_new_queries_are_cleaned_and_never_repeat_a_search(self):
        more = llm.review_search(
            model('{"enough": false, "queries": ["LockBit Victims", "lockbit 3.0 blog", "x y"]}'),
            "lockbit victims", ["lockbit victims"], self.RESULTS)
        self.assertEqual(more, ["lockbit 3.0 blog", "x y"])

    def test_a_broken_model_or_no_results_means_no_second_round(self):
        class Broken:
            pass
        self.assertEqual(llm.review_search(Broken(), "q", ["q"], self.RESULTS), [])
        self.assertEqual(llm.review_search(model('{"enough": false, "queries": ["x"]}'),
                                           "q", ["q"], []), [])


class SeveralQueriesOneSearch(unittest.TestCase):
    def test_every_query_goes_to_every_engine_and_each_engine_reports_once(self):
        engines = list(search.DEFAULT_SEARCH_ENGINES)[:2]
        seen = []

        def fetch(endpoint, query):
            seen.append((endpoint, query))
            word = query.split("+")[0]
            links = [{"title": "%s page" % word, "link": "http://%s%d.onion/" % (word, engines.index(endpoint))}]
            return search._engine_record(endpoint, search.ENGINE_OK, links)

        with mock.patch.object(search, "DEFAULT_SEARCH_ENGINES", engines), \
                mock.patch.object(search, "fetch_search_results_detailed", side_effect=fetch):
            out = search.get_search_results_detailed(["alpha", "beta"], max_workers=2)
        self.assertEqual(len(seen), 4)
        self.assertEqual(len(out["stats"]["engines"]), 2)
        self.assertEqual({r["link"] for r in out["results"]},
                         {"http://alpha0.onion/", "http://alpha1.onion/",
                          "http://beta0.onion/", "http://beta1.onion/"})

    def test_a_page_both_rounds_found_ranks_first(self):
        first = [{"title": "Misc", "link": "http://a.onion/"},
                 {"title": "Acme dump", "link": "http://b.onion/"}]
        second = [{"title": "Acme dump", "link": "http://b.onion/"}]
        merged = search.merge_result_lists([first, second], ["acme dump"])
        self.assertEqual([r["link"] for r in merged], ["http://b.onion/", "http://a.onion/"])
        self.assertFalse(any(k.startswith("_") for r in merged for k in r))


class ThePipeline(unittest.TestCase):
    def run_it(self, plan, more, preset="threat_intel"):
        calls = {"search": [], "filter": [], "summary": [], "pivots": []}

        def fake_search(queries, threads):
            calls["search"].append(queries)
            n = len(calls["search"])
            return {"results": [{"title": "Acme leak %d" % n, "link": "http://r%d.onion/" % n}],
                    "stats": {"engines": [{"status": "ok"}]}}

        patches = [
            mock.patch.object(pipeline, "plan_query", return_value=plan),
            mock.patch.object(pipeline, "review_search", return_value=more),
            mock.patch.object(pipeline, "filter_results",
                              side_effect=lambda *a, **k: calls["filter"].append(k) or a[2][:1]),
            mock.patch.object(pipeline, "generate_summary",
                              side_effect=lambda *a, **k: calls["summary"].append(k) or "## Answer\n- x"),
            mock.patch.object(pipeline, "suggest_pivots",
                              side_effect=lambda *a, **k: calls["pivots"].append(k) or []),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with TemporaryDirectory() as tmp:
            inv = pipeline.run_investigation(
                None, "is acme.com leaked?", "m", preset=preset,
                custom_instructions="name the sellers",
                search_fn=fake_search, scrape_fn=lambda r, *a: {r[0]["link"]: "acme text"},
                llm_factory=lambda: mock.Mock(), investigations_dir=tmp)
        return inv, calls

    def test_auto_takes_the_domain_and_the_question_reaches_every_step(self):
        plan = llm.SearchPlan(queries=["acme.com leak", "acme passwords"],
                              domain="corporate_espionage", focus="staff passwords",
                              question="Are acme.com credentials leaked?")
        inv, calls = self.run_it(plan, [], preset=pipeline.PRESET_AUTO)
        self.assertEqual(inv.preset, "corporate_espionage")
        self.assertIn("(auto)", inv.preset_label)
        self.assertEqual(calls["search"], [("acme.com leak", "acme passwords")])
        self.assertEqual(calls["filter"][0]["question"], "Are acme.com credentials leaked?")
        self.assertEqual(calls["filter"][0]["focus"], "staff passwords; name the sellers")
        self.assertEqual(calls["summary"][0]["preset"], "corporate_espionage")
        self.assertEqual(calls["pivots"][0]["searched"], ["acme.com leak", "acme passwords"])
        self.assertEqual(inv.to_record()["search_queries"], ["acme.com leak", "acme passwords"])

    def test_the_review_round_searches_again_and_merges(self):
        plan = llm.SearchPlan(queries=["acme.com leak"], question="q")
        inv, calls = self.run_it(plan, ["acme dump"])
        self.assertEqual(calls["search"], ["acme.com leak", "acme dump"])
        self.assertEqual(inv.search_queries, ["acme.com leak", "acme dump"])
        self.assertEqual({r["link"] for r in inv.results}, {"http://r1.onion/", "http://r2.onion/"})

    def test_a_chosen_domain_is_kept(self):
        plan = llm.SearchPlan(queries=["x"], domain="ransomware_malware", question="q")
        inv, _ = self.run_it(plan, [], preset="personal_identity")
        self.assertEqual(inv.preset, "personal_identity")


class StayingOnSubject(unittest.TestCase):
    def test_the_subject_is_the_name_every_search_shares(self):
        self.assertEqual(search.subject_terms(["nestle leak", "nestle breach", "nestle hacked"]),
                         ["nestle"])
        self.assertEqual(search.subject_terms(["carding shop", "cvv dumps", "credit card dumps"]), [])

    def run_it(self, results, pages):
        filtered_from = []
        patches = [
            mock.patch.object(pipeline, "plan_query", return_value=llm.SearchPlan(
                queries=["nestle leak", "nestle breach"], question="q")),
            mock.patch.object(pipeline, "review_search", return_value=[]),
            mock.patch.object(pipeline, "filter_results",
                              side_effect=lambda m, q, rs, **k: filtered_from.append(rs) or rs),
            mock.patch.object(pipeline, "generate_summary", return_value="## Answer\n- x"),
            mock.patch.object(pipeline, "suggest_pivots", return_value=[]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with TemporaryDirectory() as tmp:
            inv = pipeline.run_investigation(
                None, "nestle", "m",
                search_fn=lambda q, t: {"results": results, "stats": {"engines": [{"status": "ok"}]}},
                scrape_fn=lambda rs, *a: {r["link"]: pages.get(r["link"], "") for r in rs},
                llm_factory=lambda: mock.Mock(), investigations_dir=tmp)
        return inv, filtered_from

    def test_results_that_name_the_subject_are_the_only_ones_offered(self):
        results = [{"title": "Data Leak shop", "link": "http://a.onion/"},
                   {"title": "Nestle employee dump", "link": "http://b.onion/"}]
        inv, offered = self.run_it(results, {"http://b.onion/": "nestle staff emails"})
        self.assertEqual([r["link"] for r in offered[0]], ["http://b.onion/"])
        self.assertEqual(inv.status, pipeline.STATUS_OK)

    def test_pages_that_never_name_it_are_dropped_and_none_means_stop(self):
        results = [{"title": "Data Leak shop", "link": "http://a.onion/"},
                   {"title": "Hacked databases", "link": "http://c.onion/"}]
        inv, _ = self.run_it(results, {"http://a.onion/": "brightstar lottery 100m rows",
                                       "http://c.onion/": "liverpool university"})
        self.assertEqual(inv.status, pipeline.STATUS_NOTHING_RELEVANT)
        self.assertEqual(inv.summary, "")
        inv, _ = self.run_it(results, {"http://a.onion/": "victims: nestle sa, 2026",
                                       "http://c.onion/": "liverpool university"})
        self.assertEqual(list(inv.scraped), ["http://a.onion/"])
        self.assertEqual([r["link"] for r in inv.filtered], ["http://a.onion/"])


class ModelSuggestion(unittest.TestCase):
    CHOICES = ["deepseek-v4.1-flash", "glm-5.3", "gpt-oss:120b", "qwen3-coder:480b",
               "nomic-embed-text", "llama3.2:3b"]

    def test_a_lookup_gets_a_fast_model(self):
        name, reason = llm_utils.suggest_model(self.CHOICES, "acme.com leak")
        self.assertEqual(name, "deepseek-v4.1-flash")
        self.assertIn("lookup", reason)

    def test_an_analysis_gets_the_strongest_general_model(self):
        name, _ = llm_utils.suggest_model(
            self.CHOICES, "who is behind the lockbit leak site and how are they linked to blackcat?")
        self.assertEqual(name, "glm-5.3", "not the coder, however large")

    def test_a_question_about_a_person_prefers_a_model_on_this_machine(self):
        name, reason = llm_utils.suggest_model(self.CHOICES, "is my email a@b.com leaked",
                                               local={"llama3.2:3b"})
        self.assertEqual(name, "llama3.2:3b")
        self.assertIn("local", reason)
        name, _ = llm_utils.suggest_model(self.CHOICES, "is my email a@b.com leaked")
        self.assertNotEqual(name, "nomic-embed-text")

    def test_embedding_models_are_never_suggested(self):
        self.assertEqual(llm_utils.suggest_model(["nomic-embed-text", "llama3.2:3b"], "x")[0],
                         "llama3.2:3b")

    def test_local_models_needs_a_loopback_server_and_no_cloud_name(self):
        cfg = mock.Mock(ollama_base_url="http://127.0.0.1:11434", ollama_api_key=None,
                        llama_cpp_base_url=None)
        with mock.patch.object(llm_utils, "fetch_ollama_models",
                               return_value=["llama3.2:3b", "glm-5.3:cloud"]):
            self.assertEqual(llm_utils.local_models(cfg), {"llama3.2:3b"})
            cfg.ollama_base_url = "https://ollama.com"
            self.assertEqual(llm_utils.local_models(cfg), set())


if __name__ == "__main__":
    unittest.main()
