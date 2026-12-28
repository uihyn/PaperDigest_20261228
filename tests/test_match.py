import unittest

from paperdigest.match import SCORE_MAX, AuthorPattern, Matcher, compile_term, points, score_text
from paperdigest.models import Author, Paper

from helpers import sample_interests, sample_papers


class TermTest(unittest.TestCase):
    def test_case_hyphen_plural(self):
        p = compile_term("piRNA")
        self.assertTrue(p.search("Piwi-interacting RNAs (piRNAs) guide"))
        self.assertTrue(p.search("PIRNA"))
        self.assertFalse(p.search("pre-piRNAse"))
        self.assertTrue(compile_term("21U-RNA").search("21U RNAs"))
        self.assertTrue(compile_term("germ granule").search("germ-granules"))
        self.assertFalse(compile_term("PRG-1").search("PRG-10"))

    def test_prefix(self):
        p = compile_term("siRNA*")
        self.assertTrue(p.search("endogenous siRNAs"))
        self.assertTrue(p.search("siRNA-mediated"))
        self.assertFalse(p.search("endo-xsiRNA"))

    def test_prefix_mark_stops_before_korean(self):
        # 메일에서 굵게 할 때는 '…RNAs를' 의 조사까지 잡지 않는다
        self.assertEqual(compile_term("siRNA*", ascii_tail=True).search("endo-siRNAs를 만든다").group(), "siRNAs")


class AuthorTest(unittest.TestCase):
    def test_forms(self):
        a = Author(last="Mello", initials="CC", fore="Craig C")
        for raw in ("Craig C. Mello", "Mello CC", "Mello, Craig C.", "Mello C"):
            self.assertTrue(AuthorPattern.parse(raw).matches(a), raw)
        self.assertFalse(AuthorPattern.parse("Craig C. Mello").matches(Author(last="Mello", initials="AB")))
        self.assertTrue(AuthorPattern.parse("René F. Ketting").matches(Author(last="Ketting", initials="RF")))
        self.assertTrue(AuthorPattern.parse("Hae-Chan Lee").matches(Author(last="Lee", initials="HC")))
        self.assertFalse(AuthorPattern.parse("Hae-Chan Lee").matches(Author(last="Lee", initials="HS")))
        self.assertEqual(AuthorPattern.parse("Craig C. Mello").query_names(), ["Mello C", "Mello CC"])

    def test_homonyms(self):
        mello = AuthorPattern.parse("Craig C. Mello")
        self.assertFalse(mello.matches(Author(last="Mello", initials="C", fore="Carlota")))
        self.assertTrue(mello.matches(Author(last="Mello", initials="C", fore="Craig")))
        self.assertTrue(mello.matches(Author(last="Mello", initials="C")))          # 이름이 없으면 머리글자로
        lee = AuthorPattern.parse("Hae-Chan Lee")
        self.assertFalse(lee.matches(Author(last="Lee", initials="H", fore="Hyun")))
        self.assertTrue(lee.matches(Author(last="Lee", initials="H", fore="Hae-Chan")))   # 프리프린트는 머리글자 하나
        self.assertTrue(lee.matches(Author(last="Lee", initials="HC", fore="Hae Chan")))
        self.assertTrue(AuthorPattern.parse("Lee HC").matches(Author(last="Lee", initials="H", fore="Hyun")))
        self.assertTrue(AuthorPattern.parse("Julie M. Claycomb").matches(Author(last="Claycomb", initials="JM", fore="Julie M")))
        self.assertTrue(AuthorPattern.parse("René F. Ketting").matches(Author(last="Ketting", initials="RF", fore="Rene F")))


class MatcherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = Matcher(sample_interests().profiles[0])
        cls.papers = {p.key: p for p in sample_papers()}

    def test_noted_authors_and_groups(self):
        tm = self.m.evaluate(self.papers["MED:41500001"])
        self.assertIsNotNone(tm)
        self.assertIn("Craig C. Mello", tm.noted)
        self.assertIn("Hae-Chan Lee", tm.noted)
        self.assertIn("PRG-1 (C. elegans PIWI)", tm.groups)
        self.assertIn("PRG-1 (C. elegans PIWI) (제목)", tm.labels)
        self.assertIn("piRNA", tm.labels)
        self.assertGreater(tm.score, 15)
        self.assertLessEqual(tm.score, SCORE_MAX)      # 주목 저자가 둘이어도 저자 점수는 5
        self.assertGreater(tm.similarity, 0)

    def test_score_is_out_of_20(self):
        p = Paper(key="MED:9", source="MED",
                  title="piRNA, 22G-RNA, HRDE-1, CSR-1 and WAGO in C. elegans P granules",
                  abstract="Mutator foci, 26G-RNA, nuclear RNAi, PRG-1 and MUT-16 shape the C. elegans germline.",
                  authors=[Author(last="Mello", initials="CC", fore="Craig C"), Author(last="Miska", initials="EA")])
        tm = self.m.evaluate(p)
        self.assertEqual(len(tm.noted), 2)
        self.assertGreaterEqual(tm.score, 15)          # 키워드 10 (상한) + 주목 저자 5 + 연구 요약 유사도
        self.assertLessEqual(tm.score, SCORE_MAX)
        self.assertEqual(SCORE_MAX, 20)
        self.assertEqual((points(16.2), points(2.5), points(23.4), points(-1)), (16, 3, 20, 0))   # 예전 기록은 20 으로
        self.assertEqual(score_text(16.2), "16/20")

    def test_marks(self):
        worm = Paper(key="MED:3", source="MED", title="Argonaute proteins in C. elegans", abstract="",
                     authors=[Author(last="Mello", initials="CC", fore="Craig C")])
        liver = Paper(key="MED:2", source="MED", title="Argonaute 2 in human liver", abstract="AGO2 binds miRNAs.")

        def hits(paper, text):
            return [x.group() for pat in self.m.marks(paper) for x in pat.finditer(text)]

        self.assertIn("Argonautes", hits(worm, "Argonautes 가 자리를 옮겼다"))
        self.assertNotIn("Argonautes", hits(liver, "Argonautes 가 자리를 옮겼다"))   # (함께: elegans) 가 안 맞으면 그대로
        self.assertIn("piRNA", hits(liver, "piRNA가 표적을 찾는다"))                 # 조건 없는 키워드는 언제나
        self.assertIn("Mello", hits(worm, "Mello 연구실의 앞선 결과"))               # 이 논문에 있는 주목 저자의 성
        self.assertNotIn("Mello", hits(liver, "Mello 연구실의 앞선 결과"))
        self.assertIn("Argonautes", [x.group() for pat in self.m.marks(liver, worm)
                                     for x in pat.finditer("Argonautes")])          # 여러 논문 가운데 하나라도 맞으면

    def test_preprint_matches(self):
        tm = self.m.evaluate(self.papers["PPR:PPR1100001"])
        self.assertIsNotNone(tm)
        self.assertIn("Julie M. Claycomb", tm.noted)

    def test_cancer_noise_is_excluded(self):
        p = self.papers["MED:41500002"]
        self.assertEqual(self.m.excluded_by(p), "cancer")
        self.assertIsNone(self.m.evaluate(p))

    def test_exception_keeps_germline_paper(self):
        p = Paper(key="MED:1", source="MED", title="piRNA loss causes germline tumors in mice",
                  abstract="PIWI mutant germ cells form tumors.")
        self.assertEqual(self.m.excluded_by(p), "")
        self.assertIsNotNone(self.m.evaluate(p))

    def test_context_required(self):
        p = Paper(key="MED:2", source="MED", title="Argonaute 2 in human liver", abstract="AGO2 binds miRNAs.")
        self.assertIsNone(self.m.evaluate(p))
        p2 = Paper(key="MED:3", source="MED", title="Argonaute proteins in C. elegans", abstract="")
        tm = self.m.evaluate(p2)
        self.assertIn("선충 Argonaute", tm.groups)

    def test_noted_author_never_excluded(self):
        p = Paper(key="MED:4", source="MED", title="piRNA pathway and cancer", abstract="cancer patients",
                  authors=[Author(last="Miska", initials="EA")])
        tm = self.m.evaluate(p)
        self.assertIsNotNone(tm)
        self.assertEqual(tm.noted, ["Eric A. Miska"])


if __name__ == "__main__":
    unittest.main()
