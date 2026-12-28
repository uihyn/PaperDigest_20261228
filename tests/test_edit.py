"""메일 창구: 관심사.md 고치기 (모양은 그대로, 줄만 더하고 뺀다)."""

import unittest

from paperdigest import interests
from paperdigest.edit import EditError, InterestsDoc

from helpers import INTERESTS

SMALL = """# 내 관심사

## 연구 요약

PIWI-piRNA.

## 키워드

> 설명 줄
- piRNA, 21U-RNA
- PIWI (함께: piRNA, germline)
- 핵 RNAi: NRDE-2, HRDE-1 (함께: elegans)

## 주목 저자

- Craig C. Mello
- Hae-Chan Lee (함께: piRNA)
"""

THEMED = """# 공통

## 주목 저자

- Craig C. Mello

# 테마: piRNA 경로

## 키워드

- piRNA

# 테마: 미토파지

## 키워드

- mitophagy
"""


class AddTest(unittest.TestCase):
    def test_add_after_last_item(self):
        doc = InterestsDoc(SMALL)
        edit = doc.add("keywords", ["CSR-1", "piRNA", "HRDE-1 (함께: elegans)", "WAGO-1, WAGO-4"])
        self.assertEqual(edit.added, {"keywords": ["CSR-1", "WAGO-1, WAGO-4"]})
        self.assertEqual(edit.duplicates, {"keywords": ["piRNA", "HRDE-1 (함께: elegans)"]})   # 묶음 줄에 이미 있음
        lines = doc.text.splitlines()
        i = lines.index("- 핵 RNAi: NRDE-2, HRDE-1 (함께: elegans)")
        self.assertEqual(lines[i + 1:i + 3], ["- CSR-1", "- WAGO-1, WAGO-4"])
        self.assertEqual(lines[i + 3], "")                     # 다음 제목 앞 빈 줄은 그대로
        self.assertTrue(doc.text.endswith("(함께: piRNA)\n"))
        p = interests.parse(doc.text).profiles[0]
        self.assertIn("CSR-1", [t for k in p.keywords for t in k.terms])

    def test_authors_same_person(self):
        doc = InterestsDoc(SMALL)
        edit = doc.add("authors", ["Mello CC", "Julie M. Claycomb", "Hyun Lee"])
        self.assertEqual(edit.duplicates, {"authors": ["Mello CC"]})
        self.assertEqual(edit.added, {"authors": ["Julie M. Claycomb", "Hyun Lee"]})   # 이름이 다르면 다른 사람

    def test_new_section(self):
        doc = InterestsDoc(SMALL)
        doc.add("claims", ["piRNAs recognize targets through imperfect base-pairing"])
        self.assertIn("## 연구 주장\n- piRNAs recognize targets", doc.text)
        p = interests.parse(doc.text).profiles[0]
        self.assertEqual(p.claims, ["piRNAs recognize targets through imperfect base-pairing"])

    def test_group_goes_to_keywords(self):
        doc = InterestsDoc(SMALL)
        edit = doc.add("groups", ["생식과립: PGL-1, MEG-3 (함께: elegans)", "핵 RNAi: NRDE-3"])
        self.assertEqual(edit.added, {"keywords": ["생식과립: PGL-1, MEG-3 (함께: elegans)"]})
        self.assertEqual(edit.duplicates, {"keywords": ["핵 RNAi: NRDE-3"]})   # 같은 이름의 줄이 있음


class RemoveTest(unittest.TestCase):
    def test_remove_term_from_line(self):
        doc = InterestsDoc(SMALL)
        edit = doc.remove(["21U-RNA", "HRDE-1", "PIWI", "없는말"])
        text = doc.text
        self.assertIn("- piRNA\n", text)
        self.assertIn("- 핵 RNAi: NRDE-2 (함께: elegans)", text)     # 이름과 꼬리는 남김
        self.assertNotIn("- PIWI", text)
        self.assertEqual(edit.not_found, ["없는말"])
        self.assertEqual(edit.removed["keywords"], ["21U-RNA", "HRDE-1", "PIWI (함께: piRNA, germline)"])
        interests.parse(text)

    def test_remove_author_any_form(self):
        doc = InterestsDoc(SMALL)
        edit = doc.remove(["Mello CC", "Lee HC"])
        self.assertEqual(edit.removed, {"authors": ["Craig C. Mello", "Hae-Chan Lee (함께: piRNA)"]})
        self.assertNotIn("Mello", doc.text)

    def test_remove_only_in_section(self):
        doc = InterestsDoc(SMALL)
        edit = doc.remove(["piRNA"], section="authors")
        self.assertEqual(edit.not_found, ["piRNA"])
        self.assertIn("- piRNA, 21U-RNA", doc.text)


class ThemeTest(unittest.TestCase):
    def test_theme_required(self):
        doc = InterestsDoc(THEMED)
        with self.assertRaises(EditError):
            doc.add("keywords", ["PRG-1"])
        with self.assertRaises(EditError):
            doc.add("keywords", ["PRG-1"], theme="없는 테마")
        edit = doc.add("keywords", ["PRG-1"], theme="piRNA  경로".replace("  ", " "))
        self.assertEqual(edit.themes, ["piRNA 경로"])
        ints = interests.parse(doc.text)
        self.assertIn("PRG-1", [t for k in ints.get("piRNA 경로").keywords for t in k.terms])
        self.assertNotIn("PRG-1", [t for k in ints.get("미토파지").keywords for t in k.terms])

    def test_common(self):
        doc = InterestsDoc(THEMED)
        doc.add("authors", ["Julie M. Claycomb"], theme="공통")
        ints = interests.parse(doc.text)
        for p in ints.profiles:
            self.assertIn("Julie M. Claycomb", [a.name for a in p.authors])

    def test_unthemed_rejects_theme(self):
        with self.assertRaises(EditError):
            InterestsDoc(SMALL).add("keywords", ["x"], theme="piRNA")

    def test_overview(self):
        ov = InterestsDoc(THEMED).overview()
        self.assertEqual([name for name, _ in ov], ["", "piRNA 경로", "미토파지"])
        self.assertEqual(ov[1][1], {"keywords": ["piRNA"]})


class BlankSlotTest(unittest.TestCase):
    """빈칸 예시처럼 '- ' 만 있는 줄이 남은 관심사.md 에 메일 창구로 더하고 뺀다."""

    TEXT = ("# 내 관심사\n\n> 설명\n\n## 키워드\n\n> 같은 뜻의 말은 쉼표로 한 줄에.\n"
            "> 앞에 '이름:' 을 붙이면 묶어 보여 줍니다.\n\n- \n- \n\n## 제외어\n\n> 이 말이 있는 논문은 뺍니다.\n\n- \n")

    def test_add_before_blank_slots_and_hide_them(self):
        doc = InterestsDoc(self.TEXT)
        doc.add("keywords", ["mitophagy"])
        doc.add("exclude", ["cancer (예외: mitophagy)"])
        lines = doc.text.splitlines()
        i = lines.index("- mitophagy")
        self.assertTrue(lines[i - 1].startswith("> 앞에 '이름:'"))     # 설명 줄 바로 다음, 빈칸 줄보다 앞
        self.assertEqual(lines[i + 1:i + 3], ["", "- "])
        self.assertEqual(InterestsDoc(doc.text).overview(),
                         [("", {"keywords": ["mitophagy"], "exclude": ["cancer (예외: mitophagy)"]})])
        p = interests.parse(doc.text).profiles[0]
        self.assertEqual([k.terms for k in p.keywords], [["mitophagy"]])
        edit = doc.remove(["mitophagy"])
        self.assertEqual(edit.removed, {"keywords": ["mitophagy"]})


class WholeFileTest(unittest.TestCase):
    def test_round_trip(self):
        text = INTERESTS.read_text(encoding="utf-8")
        doc = InterestsDoc(text)
        doc.add("keywords", ["CSR-1", "SIMR-1 (함께: elegans)"])
        doc.add("authors", ["Craig C. Mello", "Alla Grishok"])
        doc.remove(["SIMR-1 (함께: elegans)", "Alla Grishok"])
        self.assertEqual(doc.text, text)          # 더했다 뺀 것은 처음과 같다 (CSR-1·Mello 는 이미 있음)
        doc.add("exclude", ["plant (예외: elegans)"])
        ints = interests.parse(doc.text)
        self.assertIn(["plant"], [x.terms for x in ints.profiles[0].exclude])


if __name__ == "__main__":
    unittest.main()
