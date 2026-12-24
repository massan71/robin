"""What an investigation starts from, and which text counts as being about it."""
import unittest
from unittest import mock

import links
import search
from entities import (ACCOUNT, ARTIFACT, DOMAIN, EMAIL, NAME, ORGANISATION, PERSON, PHONE, Entity,
                      about_any, find_identifiers, plan_queries, starting_points)

ANNA = Entity(PERSON, "Anna Verdi")
TILES = Entity(ORGANISATION, "Topps Tiles plc")
PHONE_NUMBER = Entity(PHONE, "+39 333 123 4567")


class StartingPoints(unittest.TestCase):
    def test_each_kind_is_read_from_plain_words(self):
        cases = {
            "is a.b@example.com leaked?": (EMAIL, "a.b@example.com"),
            "who has +39 333 123 4567": (PHONE, "+39 333 123 4567"),
            "https://www.instagram.com/some.user/": (ACCOUNT, "some.user"),
            "posts by @some_user": (ACCOUNT, "some_user"),
            "is acme.co.uk for sale": (DOMAIN, "acme.co.uk"),
            "CVE-2026-12345": (ARTIFACT, "CVE-2026-12345"),
        }
        for text, wanted in cases.items():
            with self.subTest(text):
                self.assertEqual([(e.kind, e.value) for e in find_identifiers(text)], [wanted])

    def test_dates_addresses_and_site_pages_are_not_people(self):
        for text in ("leaks from 2026-12-17", "host 192.168.100.200", "x.com/home", "john.doe"):
            with self.subTest(text):
                self.assertEqual(find_identifiers(text), [])

    def test_a_name_the_model_made_up_is_ignored(self):
        self.assertIsNone(starting_points("nestle leak", [{"type": "person", "value": "Anna Verdi"}]))
        self.assertEqual(starting_points("stolen cards", [{"type": "topic", "value": ""}]), [])
        self.assertEqual(starting_points("ana verdi", [{"type": "person", "value": "Anna Verdi"}]), [ANNA])


class Matching(unittest.TestCase):
    def check(self, entity, yes, no):
        for text in yes:
            with self.subTest(text, expected=True):
                self.assertTrue(entity.names(text))
        for text in no:
            with self.subTest(text, expected=False):
                self.assertFalse(entity.names(text))

    def test_a_person_needs_the_whole_name_in_one_place(self):
        self.check(ANNA, ["VERDI;ANNA;1980", "Anna Maria Verdi", "annaverdi@x.it"],
                   ["Anna Rossi", "Anna Rossi, Luca Bianchi, Paolo Verdi", "Anna Verdini"])

    def test_a_company_needs_its_whole_name(self):
        self.check(TILES, ["Topps Tiles breached", "toppstiles.co.uk dump", "topps-tiles"],
                   ["New Tiles S.L.", "Intel compute tiles", "Topps trading cards"])
        self.check(Entity(NAME, "nestle"), ["Nestl\u00e9 confirms"], ["nest egg"])

    def test_a_phone_number_matches_however_it_is_written(self):
        self.check(PHONE_NUMBER, ["0039 333-1234567", "(+39)3331234567", "333 1234567"],
                   ["333 123 4568", "order 12"])

    def test_addresses_and_handles_match_exactly(self):
        self.check(Entity(EMAIL, "a.b@acme.com"), ["A.B@acme.com:pw"], ["xa.b@acme.com", "a.b@acme.com.br"])
        self.check(Entity(ACCOUNT, "some_user"), ["by @some_user."], ["some_user2", "awesome_user"])
        self.assertTrue(about_any([], "anything"))


class Queries(unittest.TestCase):
    def test_half_a_name_is_never_searched(self):
        self.assertEqual(plan_queries([ANNA], ["anna verdi leak", "verdi", "anna"], 3),
                         ["anna verdi", "anna verdi leak"])

    def test_a_name_guessed_from_an_address_is_not_searched(self):
        who = Entity(EMAIL, "anna@verdi.it")
        self.assertEqual(plan_queries([who], ["verdi.it leak", "anna verdi", "verdi breach"], 5),
                         ["anna@verdi.it", "verdi.it leak"])
        self.assertIn("anna verdi leak", plan_queries([ANNA, who], ["anna verdi leak"], 5))
        self.assertIn("john.doe", plan_queries([Entity(EMAIL, "john.doe@example.com")], ["john.doe"], 5))

    def test_every_identifier_is_searched_once(self):
        who = Entity(EMAIL, "max@example.com")
        self.assertEqual(plan_queries([who], ["breach list"], 3), ["max@example.com", "breach list"])
        self.assertEqual(plan_queries([who], ["CVE-2026-12345 max@example.com"], 3),
                         ["CVE-2026-12345 max@example.com"])


class LinkView(unittest.TestCase):
    SOURCES = [{"title": "Ransomware claim: Topps Tiles by akira", "link": "http://a.onion/",
                "links": [{"relation": "claimed by", "kind": "group", "value": "akira"}]},
               {"title": "Topps Tiles files", "link": "http://b.onion/x"}]

    def test_a_company_is_mapped_and_a_person_is_not(self):
        rows = links.build_links([TILES], self.SOURCES)
        self.assertEqual([(r["relation"], r["to"]) for r in rows],
                         [("claimed by", "akira"), ("named on", "b.onion")])
        for subjects in ([ANNA], [Entity(EMAIL, "a@b.com")], [TILES, ANNA]):
            self.assertEqual(links.build_links(subjects, self.SOURCES), [])

    def test_third_party_names_cannot_break_out_of_the_graph_or_the_csv(self):
        rows = [{"from": "x", "relation": "r", "to": '"]; evil [label="', "kind": "group", "source": ""},
                {"from": "x", "relation": "r", "to": "=HYPERLINK(1)", "kind": "group", "source": ""}]
        self.assertIn('label="\\"]; evil [label=\\""', links.links_dot(rows))
        self.assertIn("'=HYPERLINK(1)", links.links_csv(rows))


class EnginesThatComeBack(unittest.TestCase):
    def test_a_standby_engine_is_used_only_while_it_answers_properly(self):
        back, stuck = search.STANDBY_ENGINES[0]["url"], search.STANDBY_ENGINES[1]["url"]

        def fetch(endpoint, query):
            tag = query if endpoint == back else "same"
            found = [{"title": "t", "link": "http://%s%d.onion/" % (tag, i)} for i in range(3)]
            return search._engine_record(endpoint, search.ENGINE_OK,
                                         found if endpoint in (back, stuck) else [])

        with mock.patch.dict(search._standby, {"live": []}), \
                mock.patch.object(search, "fetch_search_results_detailed", fetch):
            self.assertEqual(search.refresh_engines(deadline=5), [search.STANDBY_ENGINES[0]["name"]])
            self.assertEqual(search.active_engines(), search.DEFAULT_SEARCH_ENGINES + [back])
        self.assertEqual(search.active_engines(), search.DEFAULT_SEARCH_ENGINES)


if __name__ == "__main__":
    unittest.main()
