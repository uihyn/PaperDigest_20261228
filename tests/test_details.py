"""저자 소속 채우기: PubMed 논문은 Europe PMC 에 한꺼번에, 프리프린트는 Crossref 에 하나씩 (네트워크 안 씀)."""

import json
import unittest
import urllib.parse
from unittest import mock

from paperdigest import affiliation, details, europepmc, impact
from paperdigest.europepmc import SourceError
from paperdigest.models import Author, Paper

from helpers import sample_papers, sample_records

CHICAGO = "Department of Molecular Genetics and Cell Biology, University of Chicago, Chicago, IL 60637, USA"
TORONTO = "Department of Molecular Genetics, University of Toronto, Toronto, ON M5G 1M1, Canada"


def crossref(*authors: tuple[str, list[str]]) -> bytes:
    return json.dumps({"status": "ok", "message": {"author": [
        {"given": "X", "family": name, "affiliation": [{"name": t} for t in texts]} for name, texts in authors]}}).encode()


def preprint(n: int, *names: str) -> Paper:
    return Paper(key=f"PPR:PPR{n}", source="PPR", doi=f"10.1101/2026.12.01.{n}", preprint=True,
                 authors=[Author(last=x, initials="A") for x in names or ("Kim",)])


def old_record(p: Paper) -> Paper:
    """소속을 적지 않던 때의 기록."""
    d = {k: v for k, v in p.to_dict().items() if k not in ("affiliations", "issn")}
    return Paper.from_dict(dict(d, authors=[a[:4] for a in d["authors"]]))


class FillTest(unittest.TestCase):
    def setUp(self):
        self.web: dict[str, bytes | SourceError] = {}         # {DOI: Crossref 의 답}. 없으면 404
        self.records: list[dict] | SourceError = []           # Europe PMC 의 답
        self.asked: list[str] = []
        self.queries: list[str] = []
        self.sleeps: list[float] = []
        for name, fake in (("http", self.http), ("search", self.search), ("sleep", self.sleeps.append)):
            p = mock.patch.object(europepmc, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def http(self, url, data=None, timeout=0, tries=0):
        doi = urllib.parse.unquote(url.removeprefix(details.CROSSREF_API + "/"))
        self.asked.append(doi)
        answer = self.web.get(doi) or SourceError("api.crossref.org 응답 오류 HTTP 404", status=404)
        if isinstance(answer, SourceError):
            raise answer
        return answer

    def search(self, query, limit=0, tries=0):
        self.queries.append(query)
        if isinstance(self.records, SourceError):
            raise self.records
        return self.records, len(self.records)

    def test_medline_in_one_query(self):
        old = [old_record(p) for p in sample_papers() if p.source == "MED"]
        self.assertEqual((old[0].affiliations, old[0].issn, old[0].authors[2].places), ([], [], []))
        self.records = sample_records()
        self.web["10.1/x"] = crossref(("Wang", [TORONTO]))
        old[1].doi = "10.1/x"                                  # Europe PMC 에도 소속이 없는 학술지 논문은 Crossref 에 물어본다
        answered = details.fill_affiliations(old)
        self.assertEqual(self.queries, ["SRC:MED AND (EXT_ID:41500001 OR EXT_ID:41500002)"])
        self.assertEqual([p.key for p in answered], ["MED:41500001", "MED:41500002"])
        self.assertEqual(old[0].affiliations[0], CHICAGO)          # 메일 주소는 빠진 채로
        self.assertEqual((old[0].issn, [a.places for a in old[0].authors]), (["0305-1048", "1362-4962"], [[0], [0], [1, 2]]))
        self.assertEqual((self.asked, old[1].affiliations), (["10.1/x"], [TORONTO]))
        self.assertEqual(details.fill_affiliations(old), [])        # 다 있으면 아무것도 묻지 않는다
        self.assertEqual((len(self.queries), len(self.asked)), (1, 1))

    def test_preprint_from_crossref(self):
        p = preprint(1, "Müller", "Wang", "Wang", "de la Cruz", "Seo")
        self.web[p.doi] = crossref(("Muller", [CHICAGO]), ("Wang", [TORONTO]), ("Wang", [CHICAGO, TORONTO]),
                                   ("Cruz", [TORONTO + " x@example.org"]), ("Seo", []))
        self.assertEqual(details.fill_affiliations([p]), [p])
        self.assertEqual(p.affiliations, [CHICAGO, TORONTO])
        self.assertEqual([a.places for a in p.authors], [[0], [1], [0, 1], [1], []])     # 같은 성은 차례로, 표기가 달라도 차례로
        self.assertEqual(affiliation.numbered(p, [0, 1])[0], ["University of Chicago, USA", "University of Toronto, Canada"])

    def test_missing_and_busy_are_different(self):
        papers = [preprint(i) for i in range(1, 7)]
        papers[1].doi = ""
        busy = SourceError("api.crossref.org 응답 오류 HTTP 429 (2번 시도)", transient=True, status=429)
        self.web = {papers[2].doi: busy, papers[3].doi: crossref(("Kim", [CHICAGO])), papers[4].doi: b"<html>",
                    papers[5].doi: crossref(("Kim", [CHICAGO]))}
        answered = details.fill_affiliations(papers)
        self.assertEqual([(p.key[-1], bool(p.affiliations)) for p in answered], [("1", False), ("2", False), ("4", True)])
        self.assertEqual(len(self.asked), 4)                       # 두 번 막히면 나머지는 다음 실행에서
        self.assertEqual(self.sleeps, [details.CROSSREF_REST])

    def test_stop_and_search_failure(self):
        self.assertEqual(details.fill_affiliations([preprint(1)], stop=lambda: True), [])
        self.records = SourceError("www.ebi.ac.uk 응답 오류 HTTP 503 (2번 시도)", transient=True)
        old = [old_record(p) for p in sample_papers()]
        self.web[old[1].doi] = crossref(("Castiglioni", [TORONTO]), ("Claycomb", [TORONTO]))
        self.assertEqual([p.key for p in details.fill_affiliations(old)], ["PPR:PPR1100001"])     # 프리프린트는 그래도 찾음


class CompleteTest(unittest.TestCase):
    def test_trouble_does_not_stop_the_mail(self):
        def broken(papers, stop):
            raise RuntimeError("뜻밖의 응답")
        p = sample_papers()[0]
        journals = mock.Mock(spec=impact.Journals)
        with self.assertLogs("paperdigest", level="ERROR"):
            details.complete([p], journals, 5, affiliations=broken)
        journals.label.assert_called_once()                          # 이미 아는 IF 는 붙인다


if __name__ == "__main__":
    unittest.main()
