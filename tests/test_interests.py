import unittest

from paperdigest import config, interests
from paperdigest.interests import InterestsError

from helpers import ROOT, sample_interests


class OwnerFilesTest(unittest.TestCase):
    """저장소 주인이 고치는 두 파일. 무엇을 적었는지는 시험하지 않고 읽히는지만 본다."""

    def test_interests(self):
        try:
            self.assertTrue(interests.load(ROOT / "관심사.md").profiles)
        except InterestsError as e:                  # 아직 채우지 않은 빈칸 그대로라면 괜찮다
            self.assertEqual([p for p in e.problems if "키워드나 주목 저자를 하나 이상" not in p], [])

    def test_config(self):
        self.assertTrue(config.load(ROOT / "config.toml").send_time)


class ReadTest(unittest.TestCase):
    def test_whole_file(self):
        ints = sample_interests()
        self.assertEqual(len(ints.profiles), 1)
        self.assertFalse(ints.themed)
        self.assertEqual(ints.warnings, [])
        p = ints.profiles[0]
        self.assertEqual(p.name, "")
        self.assertEqual(len(p.keywords), 11)
        self.assertEqual(len(p.authors), 4)
        self.assertEqual(len(p.exclude), 2)
        self.assertEqual(p.mails, {"daily", "weekly", "monthly", "quarterly"})
        self.assertIn("PIWI-piRNA", p.summary)
        piwi = next(k for k in p.keywords if k.terms == ["PIWI"])
        self.assertIn("germline", piwi.context)
        prg = next(k for k in p.keywords if k.label == "PRG-1 (C. elegans PIWI)")
        self.assertTrue(prg.named)
        self.assertEqual(prg.terms, ["PRG-1", "piwi-related gene"])
        cancer = p.exclude[1]
        self.assertIn("carcinoma", cancer.terms)
        self.assertIn("germline", cancer.unless)
        lee = next(a for a in p.authors if a.name == "Hae-Chan Lee")
        self.assertEqual(lee.context, ["elegans", "piRNA", "small RNA"])
        text = p.research_text()
        self.assertIn("[연구 요약]", text)
        self.assertIn("[연구 주장·가설]", text)


THEMED = """# 내 관심사
> 설명 줄은 읽지 않음
## 연구 요약
공통 요약 문장.
## 주목 저자
- Mello CC
## 제외어
- cancer (예외: germline)

# 테마: piRNA 경로
## 키워드
- piRNA, 21U-RNA
- 핵 RNAi: NRDE-2, HRDE-1 (함께: elegans)
## 받을 메일
- 일일 새 논문, 주간 주목 논문

# 테마: 미토파지
## 연구 요약
미토파지 연구.
## 키워드
- mitophagy
- PINK1 / 함께: Parkin
## 주목 저자
- Richard J. Youle
## 받을 메일
- 전부
"""


class ThemeTest(unittest.TestCase):
    def test_themes_merge_common_part(self):
        ints = interests.parse(THEMED)
        self.assertTrue(ints.themed)
        self.assertEqual([p.name for p in ints.profiles], ["piRNA 경로", "미토파지"])
        a, b = ints.profiles
        self.assertEqual(a.mails, {"daily", "weekly"})       # 메일 이름 그대로 적어도 됨
        self.assertEqual(ints.warnings, [])
        self.assertEqual(b.mails, {"daily", "weekly", "monthly", "quarterly"})
        self.assertEqual([x.name for x in a.authors], ["Mello CC"])
        self.assertEqual([x.name for x in b.authors], ["Mello CC", "Richard J. Youle"])
        self.assertIn("공통 요약", a.summary)
        self.assertIn("공통 요약", b.summary)
        self.assertIn("미토파지 연구", b.summary)
        self.assertEqual(len(a.exclude), 1)
        nuclear = a.keywords[1]
        self.assertEqual((nuclear.label, nuclear.terms, nuclear.context, nuclear.named),
                         ("핵 RNAi", ["NRDE-2", "HRDE-1"], ["elegans"], True))
        pink = b.keywords[1]   # 예전 ' / 함께:' 표기도 받는다
        self.assertEqual((pink.terms, pink.context), (["PINK1"], ["Parkin"]))
        self.assertEqual(interests.parse(THEMED).get("미토파지").name, "미토파지")

    def test_errors_have_line_numbers(self):
        text = "# 테마: A\n## 키워드\n- x\n# 테마: A\n## 키워드\n- y\n# 테마: B\n## 연구 요약\n글만 있음\n"
        with self.assertRaises(InterestsError) as cm:
            interests.parse(text)
        msg = str(cm.exception)
        self.assertIn("4", msg)        # 같은 이름의 테마가 4번째 줄
        self.assertIn("B", msg)        # 찾을 말이 없는 테마

    def test_no_terms_is_error(self):
        with self.assertRaises(InterestsError):
            interests.parse("## 연구 요약\n글만 있음\n")

    def test_comments_and_numbered_items(self):
        ints = interests.parse("<!-- 숨김\n- hidden -->\n## 키워드\n1. piRNA\n2) PIWI\n* Argonaute\n")
        self.assertEqual([k.terms for k in ints.profiles[0].keywords], [["piRNA"], ["PIWI"], ["Argonaute"]])

    def test_blank_slots_are_skipped(self):
        # 빈칸 줄: '- ' (편집기가 끝 빈칸을 지우면 '-'), '* ', '1.' — 항목이 아니다
        text = "## 키워드\n- \n-\n- piRNA\n* \n1.\n## 주목 저자\n-\n## 연구 주장\n- \n"
        ints = interests.parse(text)
        p = ints.profiles[0]
        self.assertEqual([k.terms for k in p.keywords], [["piRNA"]])
        self.assertEqual((p.authors, p.claims, ints.warnings), ([], [], []))


def fill_slot(text: str, section: str, value: str) -> str:
    """빈 양식의 그 제목 아래 첫 빈칸 줄('- ')에 값을 적는다 (사람이 GitHub 에서 하는 일)."""
    lines, cur = text.split("\n"), None
    for i, line in enumerate(lines):
        if line.startswith("## "):
            cur = line[3:].strip()
        elif cur == section and line.strip() == "-":
            lines[i] = f"- {value}"
            return "\n".join(lines)
    raise AssertionError(f"{section} 에 빈칸이 없습니다")


class BlankFormTest(unittest.TestCase):
    """공유용 저장소의 관심사.md (빈 양식): 처음 쓰는 사람이 아는 것만 적고 나머지는 Claude 가 채운다. 빈칸이 남아도 읽혀야 한다."""

    def setUp(self):
        self.text = (ROOT / "tests/fixtures/관심사-빈칸.md").read_text(encoding="utf-8")

    def test_blank_form_only_asks_for_terms(self):
        with self.assertRaises(InterestsError) as cm:
            interests.parse(self.text)
        self.assertEqual(len(cm.exception.problems), 1)
        self.assertIn("키워드나 주목 저자를 하나 이상", cm.exception.problems[0])
        self.assertIn("Claude 에게 채워 달라고", cm.exception.problems[0])

    def test_partly_filled_form_reads(self):
        text = fill_slot(self.text, "키워드", "mitophagy, mitochondrial autophagy")
        text = fill_slot(text, "주목 저자", "Richard J. Youle")
        text = text.replace("미토콘드리아를 골라 없애는 원리를 연구한다.\n\n",
                            "미토콘드리아를 골라 없애는 원리를 연구한다.\n\n파킨슨병 모델에서 미토파지를 연구한다.\n", 1)
        ints = interests.parse(text)
        p = ints.profiles[0]
        self.assertEqual(ints.warnings, [])
        self.assertEqual([k.terms for k in p.keywords], [["mitophagy", "mitochondrial autophagy"]])
        self.assertEqual([a.name for a in p.authors], ["Richard J. Youle"])
        self.assertEqual((p.topics, p.claims, p.exclude), ([], [], []))   # 남은 빈칸과 '예)' 설명 줄은 읽지 않음
        self.assertEqual(p.summary, "파킨슨병 모델에서 미토파지를 연구한다.")

    def test_form_has_every_section(self):
        heads = [line[3:].strip() for line in self.text.splitlines() if line.startswith("## ")]
        self.assertEqual(heads, ["연구 요약", "연구 주제", "연구 주장", "키워드", "주목 저자", "제외어"])


if __name__ == "__main__":
    unittest.main()
