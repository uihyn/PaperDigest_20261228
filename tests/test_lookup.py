"""메일 창구: '찾기' (Europe PMC 바로 찾기)."""

import datetime as dt
import unittest

from paperdigest import lookup

from helpers import FakeSearcher, sample_interests, sample_records

TODAY = dt.date(2026, 12, 15)


class QueryTest(unittest.TestCase):
    def test_words_are_all_required(self):
        q = lookup.build_query(["piRNA", "aging"], TODAY - dt.timedelta(days=30), TODAY)
        self.assertIn('(TITLE:"piRNA" OR ABSTRACT:"piRNA" OR TITLE:"piRNAs" OR ABSTRACT:"piRNAs") AND (', q)
        self.assertIn('TITLE:"aging"', q)
        self.assertTrue(q.endswith("AND (SRC:MED OR SRC:PPR) AND FIRST_PDATE:[2026-11-15 TO 2026-12-15]"))

    def test_sentence_becomes_any_word(self):
        s = "piRNAs silence transposons through imperfect pairing"
        self.assertTrue(lookup.is_sentence(s))
        self.assertEqual(lookup.content_words(s), ["pirna", "silence", "transposon", "imperfect", "pairing"])
        q = lookup.build_query([s], TODAY, TODAY)
        self.assertIn(' OR TITLE:"silence"', q)
        self.assertNotIn(" AND (TITLE:\"silence\"", q)
        self.assertFalse(lookup.is_sentence("small RNA"))

    def test_raw_query(self):
        q = lookup.build_query(['AUTH:"Mello CC"'], TODAY, TODAY, preprints=False)
        self.assertTrue(q.startswith('(AUTH:"Mello CC") AND SRC:MED AND'))


class FindTest(unittest.TestCase):
    def setUp(self):
        self.profile = sample_interests().profiles[0]

    def test_rank(self):
        s = FakeSearcher()
        found = lookup.find(["PRG-1"], 30, self.profile, TODAY, searcher=s)
        self.assertEqual(len(s.queries), 1)
        self.assertEqual(found.total, 4)
        keys = [p.key for p in found.papers]
        self.assertEqual(keys[0], "MED:41500001")                    # 제목에 PRG-1 + 주목 저자
        self.assertEqual(len(keys), 3)                               # 정정(erratum)은 뺌
        top = found.papers[0].match(self.profile.name)
        self.assertIn("주목 저자 Craig C. Mello", top.labels)
        self.assertIn("europepmc.org/search?query=", found.url)
        self.assertEqual(found.problem, "")

    def test_no_exclusion_for_direct_search(self):
        cancer = [r for r in sample_records() if "hepatocellular" in r["title"]]
        found = lookup.find(["hepatocellular carcinoma"], 30, self.profile, TODAY, searcher=FakeSearcher(cancer))
        self.assertEqual([p.key for p in found.papers], ["MED:41500002"])     # 직접 찾은 것은 제외어로 빼지 않음
        self.assertIn("hepatocellular carcinoma (제목)", found.papers[0].match(self.profile.name).labels)

    def test_failure(self):
        found = lookup.find(["piRNA"], 30, self.profile, TODAY, searcher=FakeSearcher(fail=True))
        self.assertIn("시험용 실패", found.problem)
        self.assertEqual(found.papers, [])


if __name__ == "__main__":
    unittest.main()
