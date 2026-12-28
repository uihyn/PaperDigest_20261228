"""메일 모양: 제목(메일 이름 먼저), 관심사 점수(20점 만점 분수), 관심사 키워드·주목 저자 강조."""

import copy
import datetime as dt
import re
import unittest

from paperdigest import periods, render
from paperdigest.match import Matcher
from paperdigest.models import Author, Impact, Paper

from helpers import sample_config, sample_interests, sample_papers


class MarkedTest(unittest.TestCase):
    def test_escape_and_merge(self):
        pats = [re.compile("PRG-1"), re.compile("PRG"), re.compile("piRNA")]
        out = render.marked("<x> PRG-1 & piRNA", pats)
        self.assertEqual(out, f"&lt;x&gt; {render.BOLD}PRG-1</b> &amp; {render.BOLD}piRNA</b>")   # 겹친 곳은 한 번만
        self.assertEqual(render.marked("a < b", []), "a &lt; b")
        self.assertEqual(render.marked("PRG-1 은", pats, on_bold=True), f"{render.MARK}PRG-1</span> 은")   # 굵은 글엔 형광펜

    def test_subject_line(self):
        self.assertEqual(render.subject_line("일일 새 논문", 4, "12월 18일"), "일일 새 논문 4편 · 12월 18일")
        self.assertEqual(render.subject_line("일일 새 논문", 0, "12월 18일", test=True), "[시험] 일일 새 논문 없음 · 12월 18일")
        self.assertEqual(render.subject_line("주간 주목 논문", 3, "12월 14~20일", "미토파지"),
                         "주간 주목 논문 3편 · 12월 14~20일 · 미토파지")


class AuthorsTest(unittest.TestCase):
    """저자 이름 옆 번호와 그 아래 소속 줄."""

    @staticmethod
    def paper(n: int, places: dict[int, list[int]], texts: list[str]) -> Paper:
        return Paper(key="MED:1", affiliations=texts,
                     authors=[Author(last=f"A{i}", initials="X", places=places.get(i, [])) for i in range(n)])

    @staticmethod
    def plain(html: str) -> str:
        html = re.sub(r"<sup[^>]*>([^<]*)</sup>", r"^\1", html.replace("</div>", "\n"))
        return re.sub(r"<[^>]+>", "", html).strip()

    def test_numbers(self):
        p = self.paper(3, {0: [0], 1: [0, 1], 2: [1]}, ["Yale University, USA", "Lab of <b>, Kyoto University, Japan"])
        self.assertEqual(self.plain(render.authors_html(p, [])),
                         "A0 X^1, A1 X^1,2, A2 X^2\n^1 Yale University, USA · ^2 Kyoto University, Japan")
        self.assertEqual(render.authors_text(p), ["저자: A0 X [1], A1 X [1,2], A2 X [2]",
                                                  "소속: [1] Yale University, USA; [2] Kyoto University, Japan"])

    def test_one_place_and_none(self):
        one = self.paper(2, {0: [0], 1: [0]}, ["Yale University, USA"])
        self.assertEqual(self.plain(render.authors_html(one, [])), "A0 X, A1 X\nYale University, USA")      # 모두 같으면 번호 없이
        some = self.paper(2, {1: [0]}, ["Yale University, USA"])
        self.assertEqual(self.plain(render.authors_html(some, [])), "A0 X, A1 X^1\n^1 Yale University, USA")
        self.assertEqual(self.plain(render.authors_html(self.paper(2, {}, []), [])), "A0 X, A1 X")
        self.assertEqual((render.authors_html(self.paper(0, {}, []), []), render.authors_text(self.paper(0, {}, []))), ("", []))

    def test_long_list_shows_places_of_shown_authors(self):
        texts = [f"{n} University, USA" for n in ("Yale", "Duke", "Brown")]
        p = self.paper(12, {**{i: [0] for i in range(11)}, 5: [1], 7: [2], 11: [1, 0]}, texts)
        hits = [i == 7 for i in range(12)]                                    # 주목 저자는 가운데에 있어도 보인다
        self.assertEqual(self.plain(render.authors_html(p, hits)),
                         "A0 X^1, A1 X^1, A2 X^1 … A7 X^2 … A10 X^1, A11 X^3,1 (12명)\n"
                         "^1 Yale University, USA · ^2 Brown University, USA · ^3 Duke University, USA")
        self.assertIn('<b style="color:#b4235a;">A7 X</b>', render.authors_html(p, hits))
        many = self.paper(8, {i: [i] for i in range(8)}, [f"University of Place{chr(65 + i)}, USA" for i in range(8)])
        self.assertTrue(self.plain(render.authors_html(many, [])).endswith("· 외 2곳"))


class ImpactTest(unittest.TestCase):
    @staticmethod
    def note(*impacts: Impact | None, day=dt.date(2026, 12, 26)) -> str:
        papers = [Paper(key=str(i), journal="Genes Dev", impact=x) for i, x in enumerate(impacts)]
        return re.sub(r"<[^>]+>", "", render.impact_note(papers, day))

    def test_note_says_what_the_numbers_are(self):
        official, old, guess = Impact("7.4", 2025), Impact("6.0", 2024), Impact("3.7")
        self.assertEqual(self.note(None), "")
        self.assertEqual(self.note(official, None), "IF · 2025년 공식 값 (Journal Impact Factor)")
        self.assertIn("2024~2025년 공식 값", self.note(official, old))
        self.assertIn("2025년 공식 값 (Journal Impact Factor). '추정 IF'는", self.note(official, guess))
        self.assertTrue(self.note(guess).startswith("IF · '추정 IF'는"))
        self.assertNotIn("새 IF 가 나왔으니", self.note(official))
        self.assertIn("새 IF 가 나왔으니 Claude 에게 '학술지-IF.md 를 올해 IF 로 고쳐 줘'", self.note(official, day=dt.date(2027, 7, 1)))
        self.assertNotIn("새 IF 가 나왔으니", self.note(guess, day=dt.date(2027, 7, 1)))


class MailTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = sample_config()
        cls.profile = sample_interests().profiles[0]
        m = Matcher(cls.profile)
        cls.papers = []
        for p in sample_papers():
            tm = m.evaluate(p)
            if tm:
                p.themes[""] = tm
                cls.papers.append(p)

    def test_daily(self):
        n = len(self.papers)
        mail = render.daily(self.papers, self.profile, self.cfg, dt.date(2026, 12, 18), "12월 21일 (월) 주간 주목 논문")
        self.assertEqual(mail.subject, f"일일 새 논문 {n}편 · 12월 18일")
        self.assertIn("12월 18일 (금) · 일일 새 논문", mail.html)
        self.assertRegex(mail.html, r"관심사 점수 1\d/20")
        self.assertNotRegex(mail.html, r"관심사 점수 [\d.]+<")                        # 분모 없는 점수는 없음
        self.assertIn(f"{render.MARK}PRG-1</span> tolerates", mail.html)              # 제목의 관심사 키워드
        self.assertIn(f"{render.BOLD}MUT-16</b>", mail.html)                          # 주요 결과 문장의 관심사 키워드
        self.assertRegex(mail.text, r"관심사 점수 \d+/20")
        empty = render.daily([], self.profile, self.cfg, dt.date(2026, 12, 18), test=True)
        self.assertEqual(empty.subject, "[시험] 일일 새 논문 없음 · 12월 18일")

    def reviewed(self, first: int, second: int, summaries: int = 2, noted: bool = False):
        """시험 논문 두 편을 Claude 가 평가한 것처럼 만든 매일 메일 (noted=False 면 주목 저자가 없는 논문으로)."""
        papers = copy.deepcopy(self.papers)
        for p in papers:
            p.themes[""].noted = p.themes[""].noted if noted else []
        body = {"basis": "abstract", "conclusions": ["PRG-1 은 불일치를 허용한다."], "results": ["piRNA 결과."],
                "relevance": ["주장 1 을 지지한다."]}
        self.assertEqual(len(papers), 2)
        reviews = {p.key: {"score": s, "reason": f"이유 {s}", "summary": body if i < summaries and (s >= 4 or noted) else None}
                   for i, (p, s) in enumerate(zip(papers, (first, second)))}
        return render.daily(papers, self.profile, self.cfg, dt.date(2026, 12, 18), "12월 21일 (월) 주간 주목 논문",
                            reviews=reviews)

    def test_daily_reviewed(self):
        mail = self.reviewed(9, 5)
        self.assertEqual(mail.subject, "일일 새 논문 2편 · 12월 18일")                     # 제목은 요약이 있든 없든 같음
        html = mail.html
        self.assertLess(html.index("⭐ 꼭 볼 논문"), html.index("📌 관련 논문"))
        self.assertIn("Claude 9/10", html)
        self.assertIn(f"{render.MARK}PRG-1</span> 은 불일치를 허용한다.", html)
        self.assertIn("요약 근거: 초록 (Claude 요약)", html)
        self.assertNotIn("AI 요약 아님", html)
        self.assertIn("12월 21일 (월) 주간 주목 논문 메일에서 모두 견줘 다시 고릅니다", html)
        self.assertIn('opacity:0;">PRG-1 은 불일치를 허용한다. / ', html)                  # 받은편지함 미리보기는 결론부터
        self.assertIn("   ◆ PRG-1 은 불일치를 허용한다.", mail.text)

    def test_impact_and_places_everywhere(self):
        """카드·한 줄 목록·글자만 있는 판·Claude 채팅용 파일에 모두 IF 가 보이고, 소속은 저자를 보이는 곳에."""
        papers = copy.deepcopy(self.papers)
        papers[0].impact = Impact("15.0", 2025)
        week = periods.parse_id("weekly-2026-12-21")
        fallback = render.periodic(week, self.profile, self.cfg, papers, None, [])
        chat = fallback.attachments[0][1].decode("utf-8")
        sec = {"theme": "", "scores": {p.key: {"score": 3, "reason": "이유"} for p in papers}}
        listed = render.periodic(week, self.profile, self.cfg, papers, sec, [])       # 모두 '함께 평가한 논문' 한 줄로
        daily = render.daily(papers, self.profile, self.cfg, dt.date(2026, 12, 18))
        for text in (daily.html, daily.text, fallback.html, fallback.text, chat):
            self.assertIn("IF 15.0", text)
            self.assertIn("University of Chicago, USA", text)
        self.assertIn("<i>Nucleic Acids Res</i> · IF 15.0 · 이유", listed.html)
        for mail in (daily, fallback, listed):
            self.assertIn("2025년 공식 값", mail.html)
        self.assertIn("학술지 IF 와 저자 소속은 점수에 넣지 마", render.chat_prompt(week, self.cfg, "x.txt"))

    def test_daily_order_follows_claude(self):
        mail = self.reviewed(2, 8)                                                   # 관심사 점수가 높아도 무관하면 아래로
        first, second = (p.title for p in self.papers)
        self.assertLess(mail.text.index(second), mail.text.index(first))
        self.assertIn("키워드만 겹친 논문 1편", mail.html)
        self.assertIn("<b>2/10</b>", mail.html)
        self.assertIn("이유 2", mail.html)
        self.assertIn("꼭 볼 논문 1편", mail.html)
        self.assertIn("꼭 볼 논문 없음", self.reviewed(3, 5).html)

    def test_daily_noted_author_stays_visible(self):
        """주목 저자의 논문은 주제가 달라 점수가 낮아도 카드로 남는다 (꼭 볼·관련 논문 다음에)."""
        html = self.reviewed(2, 8, noted=True).html
        self.assertLess(html.index("⭐ 꼭 볼 논문"), html.index("👤 주목 저자의 다른 논문"))
        self.assertIn("Claude 2/10", html)
        self.assertNotIn("키워드만 겹친 논문", html)

    def test_daily_partly_reviewed(self):
        mail = self.reviewed(9, 6, summaries=1)                                        # 요약 편수를 넘긴 논문: 점수와 초록 발췌
        self.assertIn("Claude 6/10", mail.html)
        self.assertIn("이유 6", mail.html)
        self.assertIn("초록 발췌 (AI 요약 아님)", mail.html)
        key = self.papers[0].key
        one = render.daily(self.papers, self.profile, self.cfg, dt.date(2026, 12, 18),
                           reviews={key: {"score": 8, "reason": "이유", "summary": None}})
        self.assertIn("아직 평가 전인 논문", one.html)                                     # 며칠 치를 모아 보낼 때

    def test_daily_missing_summary_note(self):
        def html(missing):
            return render.daily(self.papers, self.profile, self.cfg, dt.date(2026, 12, 18), missing=missing).html
        self.assertIn("오늘은 Claude 요약이 제시간에 오지 않아", html(True))
        self.assertNotIn("제시간에 오지 않아", html(False))

    def test_periodic(self):
        week = periods.parse_id("weekly-2026-12-21")
        key = self.papers[0].key
        sec = {"theme": "", "scores": {p.key: {"score": 8, "reason": "PRG-1 표적 규칙"} for p in self.papers},
               "summaries": {key: {"conclusions": ["PRG-1 은 불일치를 허용한다."], "results": ["piRNA 결과."],
                                   "relevance": ["22G-RNA 와 이어진다."]}}}
        mail = render.periodic(week, self.profile, self.cfg, self.papers, sec, [key])
        self.assertEqual(mail.subject, "주간 주목 논문 1편 · 12월 14~20일")
        self.assertIn("12월 21일 (월) · 주간 주목 논문", mail.html)
        self.assertIn(f"{render.MARK}PRG-1</span> 은 불일치를 허용한다.", mail.html)   # Claude 가 쓴 결론
        self.assertIn(f"{render.BOLD}piRNA</b> 결과.", mail.html)
        self.assertIn(f"{render.BOLD}22G-RNA</b> 와 이어진다.", mail.html)
        self.assertIn(f"{render.BOLD}PRG-1</b> 표적 규칙", mail.html)                 # 평가 이유

        fallback = render.periodic(week, self.profile, self.cfg, self.papers, None, [])
        self.assertEqual(fallback.subject, f"주간 주목 논문 후보 {min(len(self.papers), 5)}편 · 12월 14~20일")
        self.assertIn("주간 주목 논문 후보", fallback.html)
        self.assertIn("관심사 점수: ", fallback.attachments[0][1].decode("utf-8"))
        self.assertRegex(fallback.attachments[0][1].decode("utf-8"), r"관심사 점수: \d+/20")

        quarter = periods.parse_id("quarterly-2027-01-01")
        none = render.periodic(quarter, self.profile, self.cfg, self.papers, {"theme": "", "scores": {}}, [])
        self.assertEqual(none.subject, "분기 주목 논문 없음 · 2026년 4분기")
        month = periods.parse_id("monthly-2027-01-01")
        self.assertTrue(render.periodic(month, self.profile, self.cfg, self.papers, sec, [key], test=True)
                        .subject.startswith("[시험] 월간 주목 논문 1편 · 2026년 12월"))


if __name__ == "__main__":
    unittest.main()
