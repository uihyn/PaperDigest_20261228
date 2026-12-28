"""학술지 IF: 공식 표(학술지-IF.md) 읽기, 어림하기, 무엇을 언제 다시 묻는지."""

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from paperdigest import europepmc, impact
from paperdigest.europepmc import SourceError
from paperdigest.models import Impact, Paper

from helpers import ROOT

TABLE = """# 학술지 IF
> 설명 줄. - Cell: 1.0 은 표가 아님
- Nature: 1.0

## 2026
- Genes Dev: 8.1

## 2025
### 출판사 누리집
- Genes Dev: 7.4 (출처)
- G3 (Bethesda): 2.4
- eLife: 없음
- 값이 없는 줄
"""


def article(journal: str, issn: str = "1111-1111", **kw) -> Paper:
    return Paper(key=f"MED:{journal}", source="MED", journal=journal, issn=[issn] if issn else [], **kw)


class TableTest(unittest.TestCase):
    def test_read(self):
        t = impact.read_table(TABLE)
        self.assertEqual(t, {"genes dev": Impact("8.1", 2026), "g3 bethesda": Impact("2.4", 2025),      # 새 해의 값이 먼저
                             "elife": Impact("없음", 2025)})
        self.assertEqual([t[k].label for k in ("genes dev", "elife")], ["IF 8.1", "IF 없음"])

    def test_repo_table(self):
        """저장소의 표가 모두 읽히고 값이 IF 다운지 (오타 막기)."""
        text = (ROOT / impact.TABLE_FILE).read_text(encoding="utf-8")
        table = impact.read_table(text)
        rows = [line for line in text[text.index("\n## "):].splitlines() if line.startswith("- ")]
        self.assertEqual(len(table), len(rows))                          # 못 읽은 줄도, 두 번 적은 학술지도 없음
        for name, i in table.items():
            self.assertTrue(i.value == "없음" or 0.3 <= float(i.value) <= 300, f"{name}: {i.value}")

    def test_blank_form(self):
        """공유용 저장소의 학술지-IF.md (빈 표): 값이 하나도 없으니 해가 바뀌어도 고치라고 알리지 않는다."""
        blank = (ROOT / "tests/fixtures/학술지-IF-빈칸.md").read_text(encoding="utf-8")
        self.assertEqual(impact.read_table(blank), {})
        repo = Path(tempfile.mkdtemp(prefix="pd-if-"))
        (repo / impact.TABLE_FILE).write_text(blank, encoding="utf-8")
        journals = impact.Journals(repo, {}, dt.date(2030, 7, 1))
        self.assertFalse(impact.outdated(journals.year, dt.date(2030, 7, 1)))

    def test_outdated(self):
        self.assertFalse(impact.outdated(2025, dt.date(2026, 12, 26)))
        self.assertFalse(impact.outdated(2025, dt.date(2027, 6, 30)))
        self.assertTrue(impact.outdated(2025, dt.date(2027, 7, 1)))        # 2026년 IF 가 나왔을 때
        self.assertFalse(impact.outdated(0, dt.date(2027, 7, 1)))          # 표를 비워 둔 사람에게는 알리지 않음


class JournalsTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="pd-if-"))
        (self.repo / impact.TABLE_FILE).write_text(TABLE, encoding="utf-8")
        self.asked: list[str] = []
        self.scores = {"1111-1111": 3.74}

    def ask(self, issn):
        self.asked.append(issn[0])
        return self.scores.get(issn[0])

    def journals(self, estimates=None, today=dt.date(2026, 12, 26)):
        return impact.Journals(self.repo, estimates if estimates is not None else {}, today)

    def test_official_first_then_estimate(self):
        j = self.journals()
        self.assertEqual(j.year, 2026)
        papers = [article("Genes Dev."), article("Mol Biol Cell"), article("New Journal", "2222-2222"),
                  article("No Issn", ""), article("bioRxiv", preprint=True), article("Mol Biol Cell")]
        self.assertEqual(j.estimate(papers, self.ask), 1)
        self.assertEqual(self.asked, ["1111-1111", "2222-2222"])          # 표에 있는 것·프리프린트·ISSN 없는 것은 묻지 않음
        j.label(papers)
        self.assertEqual([p.impact.label if p.impact else "" for p in papers],
                         ["IF 8.1", "추정 IF 3.7", "", "", "", "추정 IF 3.7"])
        self.assertEqual(j.estimates, {"Mol Biol Cell": {"at": "2026-12-26", "if": 3.74}, "New Journal": {"at": "2026-12-26"}})
        self.assertNotIn("impact", papers[0].to_dict())                    # IF 는 기록하지 않고 메일을 만들 때 붙임

    def test_estimate_is_kept_for_a_while(self):
        known = {"Old": {"if": 2.0, "at": "2026-09-27"}, "Fresh": {"if": 3.0, "at": "2026-10-01"},
                 "Absent": {"at": "2026-12-01"}, "Absent long ago": {"at": "2026-11-26"}}
        papers = [article(name, f"0000-000{i}") for i, name in enumerate(known)]
        j = self.journals(known)
        j.estimate(papers, self.ask)
        self.assertEqual(self.asked, ["0000-0000", "0000-0003"])            # 석 달 지난 값, 한 달 전에 없던 학술지만 다시

    def test_server_trouble_stops_quietly(self):
        def down(issn):
            self.asked.append(issn[0])
            raise SourceError("api.openalex.org 응답 오류 HTTP 503", transient=True)
        j = self.journals()
        self.assertEqual(j.estimate([article("A"), article("B")], down), 0)
        self.assertEqual((self.asked, j.estimates), (["1111-1111"], {}))     # 하나가 안 되면 나머지는 다음 실행에서
        self.assertEqual(j.estimate([article("A")], self.ask, stop=lambda: True), 0)

    def test_no_table(self):
        (self.repo / impact.TABLE_FILE).unlink()
        j = self.journals()
        self.assertEqual((j.year, j.impact(article("Genes Dev"))), (0, None))


class ApproximateTest(unittest.TestCase):
    """OpenAlex 의 인용 수와 PubMed 의 논문 수로 IF 어림하기."""

    def ask(self, answers: dict, articles: int = 100):
        def http(url, data=None, timeout=0, tries=0):
            self.urls.append(url)
            answer = answers[url.split("issn:")[1][:9]]
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, bytes) else json.dumps(answer).encode()

        def count(query):
            self.queries.append(query)
            return articles
        self.urls: list[str] = []
        self.queries: list[str] = []
        with mock.patch.object(europepmc, "http", http), mock.patch.object(europepmc, "count", count):
            return impact.approximate(list(answers))

    @staticmethod
    def source(mean: float, works: int) -> dict:
        """지난해의 앞 두 해에 works 편씩 낸 학술지 (다른 해는 세지 않아야 한다)."""
        last = dt.date.today().year - 2
        return {"summary_stats": {"2yr_mean_citedness": mean, "h_index": 99},
                "counts_by_year": [{"year": y, "works_count": works if y in (last, last - 1) else 7777, "cited_by_count": 1}
                                   for y in range(last + 2, last - 5, -1)]}

    def test_abstracts_and_news_do_not_dilute(self):
        """학회 초록을 함께 내는 Ann Hepatol: OpenAlex 평균은 1.87, 공식 IF 는 6.2."""
        self.assertEqual(self.ask({"1665-2681": self.source(1.87, 351)}, articles=143), 7.06)
        self.assertEqual(self.urls, ["https://api.openalex.org/sources/issn:1665-2681?select=summary_stats,counts_by_year"])
        last = dt.date.today().year - 2
        self.assertEqual(self.queries, [f'(ISSN:"1665-2681") AND SRC:MED AND PUB_YEAR:[{last - 1} TO {last}] '
                                        'AND PUB_TYPE:"Journal Article" AND HAS_ABSTRACT:Y'])

    def test_unusual_counts(self):
        source = self.source(2.6, 50)
        self.assertEqual(self.ask({"1111-1111": source}, articles=100), 2.0)       # 논문이 덜 모였어도
        self.assertEqual(self.ask({"1111-1111": source}, articles=200), 2.0)       # 평균보다 낮추지는 않는다
        for articles in (12, 0):                                                   # PubMed 에 일부만 실리는 학술지
            self.assertEqual(self.ask({"1111-1111": source}, articles=articles), 2.3)

    def test_second_issn_and_missing(self):
        none = SourceError("api.openalex.org 응답 오류 HTTP 404", status=404)
        self.assertEqual(self.ask({"1111-1111": none, "2222-2222": self.source(2.6, 50)}), 2.0)
        self.assertIn('(ISSN:"1111-1111" OR ISSN:"2222-2222")', self.queries[0])
        self.assertIsNone(self.ask({"1111-1111": none, "2222-2222": none}))
        self.assertIsNone(self.ask({"1111-1111": self.source(0, 50)}))
        self.assertEqual(self.queries, [])

    def test_trouble_is_not_missing(self):
        for answer in (SourceError("응답 오류 HTTP 403", status=403), b"<html>busy</html>", {"error": "x"}, [1]):
            with self.subTest(answer=answer), self.assertRaises(SourceError):
                self.ask({"1111-1111": answer})


if __name__ == "__main__":
    unittest.main()
