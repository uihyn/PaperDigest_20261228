"""메일 창구: 메일 본문에서 명령 읽기."""

import unittest
from email import policy
from email.parser import BytesParser

from paperdigest import mailcmd

from helpers import make_mail


class ParseTest(unittest.TestCase):
    def test_commands(self):
        req = mailcmd.parse_request("요청", """안녕하세요, 아래처럼 부탁해요.
키워드: piRNA, PRG-1 (함께: elegans, nematode)
저자: Mello, Craig C., Julie M. Claycomb
주장:
- piRNAs recognize targets through imperfect base-pairing
- 22G-RNAs amplify silencing
제외: cancer, tumor (예외: germline)
키워드 빼기: PIWI
""")
        adds = {c.section: c.values for c in req.adds}
        self.assertEqual(adds["keywords"], ["piRNA (함께: elegans, nematode)", "PRG-1 (함께: elegans, nematode)"])
        self.assertEqual(adds["authors"], ["Craig C. Mello", "Julie M. Claycomb"])
        self.assertEqual(adds["claims"], ["piRNAs recognize targets through imperfect base-pairing",
                                          "22G-RNAs amplify silencing"])
        self.assertEqual(adds["exclude"], ["cancer, tumor (예외: germline)"])
        self.assertEqual([(c.section, c.values) for c in req.removes], [("keywords", ["PIWI"])])
        self.assertTrue(req.changes)
        self.assertEqual(req.problems, [])

    def test_labels_and_words(self):
        req = mailcmd.parse_request("", "Keyword = small RNA\n검색어: 21U-RNA\n관심사\n도움말!\n")
        self.assertEqual([v for c in req.adds for v in c.values], ["small RNA", "21U-RNA"])
        self.assertTrue(req.show)
        self.assertTrue(req.help)
        self.assertTrue(mailcmd.parse_request("", "?").help)
        self.assertTrue(mailcmd.parse_request("안녕", "고마워요").empty)

    def test_named_group(self):
        req = mailcmd.parse_request("", "묶음: 핵 RNAi: NRDE-2, HRDE-1 (함께: elegans)")
        self.assertEqual([(c.section, c.values) for c in req.adds],
                         [("groups", ["핵 RNAi: NRDE-2, HRDE-1 (함께: elegans)"])])

    def test_subject_command(self):
        req = mailcmd.parse_request("Re: 찾기: piRNA, aging", "")
        self.assertEqual([c.values for c in req.searches], [["piRNA", "aging"]])

    def test_quoted_reply_ignored(self):
        body = ("키워드: HRDE-1\n\n"
                "2026년 12월 15일 (화) 오전 7:00, 논문 메일 <bot@gmail.com>님이 작성:\n"
                "> 키워드: 이건 읽지 않음\n찾기: 이것도\n")
        req = mailcmd.parse_request("Re: [새 논문]", body)
        self.assertEqual([v for c in req.commands for v in c.values], ["HRDE-1"])
        body = "찾기: piRNA\n\nOn Mon, Dec 14, 2026 at 7:00 AM Bot <bot@gmail.com> wrote:\n> 저자: X\n"
        self.assertEqual([c.action for c in mailcmd.parse_request("", body).commands], ["search"])

    def test_period(self):
        self.assertEqual(mailcmd.parse_request("", "기간: 2주").days, 14)
        self.assertEqual(mailcmd.parse_request("", "기간: 3개월").days, 90)
        self.assertEqual(mailcmd.parse_request("", "기간: 5년").days, mailcmd.MAX_DAYS)
        req = mailcmd.parse_request("", "기간: 언젠가")
        self.assertIsNone(req.days)
        self.assertEqual(len(req.problems), 1)
        self.assertEqual(mailcmd.Request().period_days, mailcmd.DEFAULT_DAYS)

    def test_limits_and_empty_values(self):
        req = mailcmd.parse_request("", "키워드:\n\n찾기: a\n찾기: b\n찾기: c\n찾기: d\n")
        self.assertEqual(len(req.searches), mailcmd.MAX_SEARCHES)
        self.assertEqual(len(req.problems), 2)       # 값 없는 키워드, 네 번째 찾기
        many = ", ".join(f"k{i}" for i in range(60))
        req = mailcmd.parse_request("", f"키워드: {many}")
        self.assertEqual(len(req.adds[0].values), mailcmd.MAX_ITEMS)

    def test_clean_item(self):
        self.assertEqual(mailcmd.clean_item('  "piRNA"  '), "piRNA")
        self.assertEqual(mailcmd.clean_item("## 제목처럼"), "제목처럼")
        self.assertEqual(mailcmd.clean_item("a <!-- b -->"), "a b")


class SearchTermsTest(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(mailcmd.search_terms("piRNA, aging"), ["piRNA", "aging"])
        self.assertEqual(mailcmd.search_terms("piRNA aging"), ["piRNA", "aging"])
        self.assertEqual(mailcmd.search_terms('"small RNA" germline'), ["small RNA", "germline"])
        sentence = "piRNAs silence transposons through imperfect pairing"
        self.assertEqual(mailcmd.search_terms(sentence), [sentence])
        self.assertEqual(mailcmd.search_terms('AUTH:"Mello CC" AND piRNA'), ['AUTH:"Mello CC" AND piRNA'])


class BodyTest(unittest.TestCase):
    def test_html_only(self):
        raw = make_mail(body="", html='<div dir="ltr">키워드: CSR-1<br>찾기: piRNA</div>'
                                      '<div class="gmail_quote">키워드: 인용</div>')
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        # make_mail 은 글과 HTML 을 다 넣으므로 HTML 만 있는 메일로 바꾼다
        html_part = [p for p in msg.iter_parts() if p.get_content_type() == "text/html"][0]
        text = mailcmd.html_to_text(html_part.get_content())
        self.assertIn("키워드: CSR-1", text)
        self.assertNotIn("인용", text)

    def test_body_text_plain(self):
        msg = BytesParser(policy=policy.default).parsebytes(make_mail(body="키워드: CSR-1\r\n"))
        self.assertEqual(mailcmd.body_text(msg).strip(), "키워드: CSR-1")

    def test_clean_subject(self):
        self.assertEqual(mailcmd.clean_subject("Re: Fwd: 답장: [새 논문] 12월"), "[새 논문] 12월")
        self.assertEqual(mailcmd.clean_subject("RE[2]: 찾기"), "찾기")


if __name__ == "__main__":
    unittest.main()
