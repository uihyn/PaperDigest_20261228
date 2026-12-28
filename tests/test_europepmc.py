import datetime as dt
import io
import json
import unittest
import urllib.error
from unittest import mock

from paperdigest import europepmc

from helpers import sample_interests, sample_papers, sample_records

JATS = b"""<?xml version="1.0"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink">
 <front><article-meta><title-group><article-title>PRG-1 rules</article-title></title-group>
  <abstract><p>Short abstract.</p></abstract></article-meta></front>
 <body>
  <sec><title>Introduction</title><p>piRNAs guide PRG-1 <xref ref-type="bibr">1</xref> to targets.</p></sec>
  <sec><title>Results</title><p>We found seed mismatches are tolerated.</p>
   <table-wrap><table><tr><td>skip me</td></tr></table></table-wrap></sec>
 </body>
 <back><ref-list><ref>Reference text</ref></ref-list></back>
</article>"""


class ParseTest(unittest.TestCase):
    def test_records(self):
        papers = {p.key: p for p in sample_papers()}
        self.assertEqual(set(papers), {"MED:41500001", "PPR:PPR1100001", "MED:41500002"})   # 정정 공지는 뺌
        p = papers["MED:41500001"]
        self.assertEqual(p.title, "PRG-1 tolerates seed mismatches to survey the C. elegans germline transcriptome")
        self.assertEqual((p.pmid, p.pmcid, p.doi), ("41500001", "PMC12900001", "10.1093/nar/gkaf9001"))
        self.assertEqual(p.journal, "Nucleic Acids Res")
        self.assertFalse(p.preprint)
        self.assertEqual([a.short for a in p.authors], ["Kim J", "Lee HC", "Mello CC"])
        self.assertEqual(p.authors[1].fore, "Hae-Chan")
        self.assertEqual(p.index_date, "2026-12-14")
        self.assertNotIn("<i>", p.abstract)
        self.assertEqual(p.url, "https://doi.org/10.1093/nar/gkaf9001")
        self.assertEqual((len(p.affiliations), [a.places for a in p.authors]), (3, [[0], [0], [1, 2]]))    # 같은 소속은 한 번만
        self.assertNotIn("@", " ".join(p.affiliations))                        # 저자의 메일 주소는 기록하지 않는다
        self.assertEqual(p.issn, ["0305-1048", "1362-4962"])

        pre = papers["PPR:PPR1100001"]
        self.assertTrue(pre.preprint)
        self.assertEqual(pre.journal, "bioRxiv")
        self.assertIn("Background:", pre.abstract)
        self.assertIn("Results:", pre.abstract)
        self.assertNotIn("<h4>", pre.abstract)

    def test_escaped_tags(self):
        rec = dict(sample_records()[0], title="His2Av in the &lt;i&gt;Drosophila&lt;/i&gt; germline.")
        self.assertEqual(europepmc.parse_record(rec).title, "His2Av in the Drosophila germline")
        self.assertEqual(europepmc._clean("p &lt; 0.05 and <b>bold</b>, x"), "p < 0.05 and bold, x")

    def test_min_year(self):
        rec = dict(sample_records()[0], pubYear="2019")
        self.assertIsNone(europepmc.parse_record(rec, min_year=2025))
        self.assertIsNotNone(europepmc.parse_record(rec))

    def test_roundtrip(self):
        from paperdigest.models import Paper
        for p in sample_papers():
            self.assertEqual(Paper.from_dict(json.loads(json.dumps(p.to_dict()))), p)
        old = Paper.from_dict({"key": "MED:1", "authors": [["Kim", "J", "Jiyoung", ""], ["Lee", "HC"]]})     # 소속을 적기 전의 기록
        self.assertEqual([(a.short, a.places) for a in old.authors], [("Kim J", []), ("Lee HC", [])])


class QueryTest(unittest.TestCase):
    def test_window_queries(self):
        profiles = sample_interests().profiles
        qs = europepmc.window_queries(profiles, dt.date(2026, 12, 14), dt.date(2026, 12, 15))
        self.assertGreater(len(qs), 1)
        for q in qs:
            self.assertLess(len(q), 2800)
            self.assertTrue(q.endswith("AND (SRC:MED OR SRC:PPR) AND FIRST_IDATE:[2026-12-14 TO 2026-12-15]"), q[-120:])
        joined = " ".join(qs)
        self.assertIn('AUTH:"Mello C"', joined)
        self.assertIn('ABSTRACT:"piRNA"', joined)
        self.assertNotIn("cancer", joined)   # 제외어는 검색식이 아니라 프로그램이 거른다
        no_pre = europepmc.window_queries(profiles, dt.date(2026, 12, 14), dt.date(2026, 12, 15), preprints=False)
        self.assertTrue(all("SRC:MED" in q and "SRC:PPR" not in q for q in no_pre))


class FullTextTest(unittest.TestCase):
    def test_jats(self):
        text = europepmc.jats_text(JATS)
        self.assertIn("Introduction", text)
        self.assertIn("seed mismatches are tolerated", text)
        self.assertNotIn("skip me", text)
        self.assertNotIn("Reference text", text)

    def test_clip(self):
        self.assertEqual(europepmc.clip("short", 50), "short")
        out = europepmc.clip("a" * 40 + "\n" + "b" * 60, 50)
        self.assertTrue(out.startswith("a" * 40 + "\n\n[전문이 길어"))


class FakeServers:
    """europepmc.http 대신: 주소의 한 부분 → 응답 (예외면 던짐, 목록이면 차례로). 정해 두지 않은 주소는 404."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.urls: list[str] = []

    def __call__(self, url, data=None, timeout=90, tries=4):
        self.urls.append(url)
        for part, out in self.answers.items():
            if part in url:
                out = out.pop(0) if isinstance(out, list) else out
                if isinstance(out, Exception):
                    raise out
                return out
        raise europepmc.SourceError("응답 오류 HTTP 404")


def busy(code: int = 429):
    return europepmc.SourceError(f"응답 오류 HTTP {code}", transient=True)


LONG_JATS = JATS.replace(b"We found", b"We found " + b"very " * 400)


class FetchTest(unittest.TestCase):
    """전문 받기: PMC(NCBI) 먼저, 안 되면 Europe PMC. 프리프린트는 bioRxiv. '없음'과 '서버가 바쁨'을 구별한다."""

    def setUp(self):
        self.waits: list[float] = []
        patcher = mock.patch.object(europepmc, "sleep", self.waits.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        papers = {p.key: p for p in sample_papers()}
        self.article, self.preprint = papers["MED:41500001"], papers["PPR:PPR1100001"]

    def servers(self, answers: dict) -> FakeServers:
        fake = FakeServers(answers)
        patcher = mock.patch.object(europepmc, "http", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_pmcids(self):
        fake = self.servers({"idconv": json.dumps({"records": [
            {"pmid": 1, "pmcid": "PMC11", "requested-id": "1"}, {"pmid": "2", "status": "error", "errmsg": "not found"},
            {"pmid": 3, "pmcid": "PMC33", "live": "false"}]}).encode()})      # 3번은 아직 공개 전
        self.assertEqual(europepmc.find_pmcids(["1", "2", "3"]), {"1": "PMC11"})
        self.assertIn("ids=1%2C2%2C3", fake.urls[0])
        self.assertNotIn("email", fake.urls[0])                          # 메일 주소는 어디에도 보내지 않음
        self.assertEqual(europepmc.find_pmcids([]), {})
        fake.answers["idconv"] = b"<html>busy</html>"
        with self.assertRaises(europepmc.SourceError) as cm:
            europepmc.find_pmcids(["1"])
        self.assertTrue(cm.exception.transient)

    def test_article_from_ncbi_then_europepmc(self):
        fake = self.servers({"efetch": LONG_JATS})
        self.assertIn("seed mismatches", europepmc.FullText()(self.article))
        self.assertEqual(len(fake.urls), 1)
        self.assertIn("id=12900001", fake.urls[0])
        fake.answers.update({"efetch": busy(503), "PMC12900001/fullTextXML": LONG_JATS})
        self.assertIn("seed mismatches", europepmc.FullText()(self.article))

    def test_none_and_busy_are_different(self):
        self.servers({"efetch": b"<article><front/></article>"})         # 출판사가 전문 XML 을 내주지 않는 논문
        self.assertEqual(europepmc.FullText()(self.article), "")
        self.servers({"efetch": busy(503)})
        with self.assertRaises(europepmc.SourceError) as cm:
            europepmc.FullText()(self.article)
        self.assertTrue(cm.exception.transient)

    def test_journal_with_biorxiv_like_doi(self):
        self.article.doi, self.article.pmcid = "10.1101/gad.353412.125", ""     # Genes Dev 도 10.1101/ 을 씀
        fake = self.servers({})
        self.assertEqual(europepmc.FullText()(self.article), "")
        self.assertEqual(fake.urls, [])

    def test_biorxiv(self):
        api = json.dumps({"collection": [{"jatsxml": "https://www.biorxiv.org/v1.xml"},
                                         {"jatsxml": "https://www.biorxiv.org/v2.xml"}]}).encode()
        fake = self.servers({"api.biorxiv.org": api, "v2.xml": [busy(), LONG_JATS]})      # 막히면 한 번 쉬고 다시
        get = europepmc.FullText()
        self.assertIn("seed mismatches", get(self.preprint))
        self.assertEqual(self.waits, [europepmc.BIORXIV_REST])
        fake.answers["v2.xml"] = busy()
        with self.assertRaises(europepmc.SourceError):
            get(self.preprint)
        n = len(fake.urls)
        with self.assertRaises(europepmc.SourceError) as cm:                # 계속 막히면 이번 실행에서는 더 묻지 않음
            get(self.preprint)
        self.assertTrue(cm.exception.transient)
        self.assertEqual((len(fake.urls), self.waits), (n, [europepmc.BIORXIV_REST]))

    def test_other_preprint_server(self):
        self.preprint.doi = "10.21203/rs.3.rs-1/v1"
        self.servers({"PPR1100001/fullTextXML": busy(500)})               # 전문이 없는 프리프린트에 500 을 돌려줌
        self.assertEqual(europepmc.FullText()(self.preprint), "")


def http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://www.ebi.ac.uk/x", code, "error", headers, None)


class HttpRetryTest(unittest.TestCase):
    """Europe PMC 가 잠시 503 등을 돌려주면 쉬었다가 다시 묻는다 (실제로 기다리지는 않음)."""

    def setUp(self):
        self.waits: list[float] = []
        patcher = mock.patch.object(europepmc, "sleep", self.waits.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls: list[str] = []

    def answers(self, *outcomes):
        queue = list(outcomes)

        def urlopen(req, timeout=None):
            self.calls.append(req.full_url)
            out = queue.pop(0)
            if isinstance(out, Exception):
                raise out
            return io.BytesIO(out)
        patcher = mock.patch("urllib.request.urlopen", urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_retry_then_ok(self):
        self.answers(http_error(503), http_error(502), b"ok")
        self.assertEqual(europepmc.http("https://www.ebi.ac.uk/x"), b"ok")
        self.assertEqual(self.waits, [10, 30])

    def test_retry_after(self):
        self.answers(http_error(429, retry_after="7"), b"ok")
        self.assertEqual(europepmc.http("https://www.ebi.ac.uk/x"), b"ok")
        self.assertEqual(self.waits, [7])

    def test_connection_problem(self):
        self.answers(urllib.error.URLError("connection reset"), TimeoutError("timed out"), b"ok")
        self.assertEqual(europepmc.http("https://www.ebi.ac.uk/x"), b"ok")
        self.assertEqual(self.waits, [10, 30])

    def test_gives_up_as_transient(self):
        self.answers(*[http_error(503)] * 4)
        with self.assertRaises(europepmc.SourceError) as cm:
            europepmc.http("https://www.ebi.ac.uk/x")
        self.assertTrue(cm.exception.transient)
        self.assertIn("HTTP 503", str(cm.exception))
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.waits, [10, 30, 60])

    def test_bad_request_not_retried(self):
        self.answers(http_error(400))
        with self.assertRaises(europepmc.SourceError) as cm:
            europepmc.http("https://www.ebi.ac.uk/x")
        self.assertFalse(cm.exception.transient)
        self.assertEqual((len(self.calls), self.waits), (1, []))

    def test_error_page_instead_of_json(self):
        good = json.dumps({"hitCount": 0, "resultList": {"result": []}}).encode()
        self.answers(b"<html>Service busy</html>", good)
        self.assertEqual(europepmc.search("piRNA"), ([], 0))
        self.assertEqual(self.waits, [10])


class FlakySearcher:
    """europepmc.search 대신: 처음 fail 번은 실패하고 그다음부터 정해 둔 결과."""

    def __init__(self, fail: int = 1, transient: bool = True):
        self.fail, self.transient = fail, transient
        self.queries: list[str] = []

    def __call__(self, query, limit=5000):
        self.queries.append(query)
        if len(self.queries) <= self.fail:
            raise europepmc.SourceError("www.ebi.ac.uk 응답 오류 HTTP 503 (4번 시도)", transient=self.transient)
        recs = sample_records()
        return recs, len(recs)


class FindTest(unittest.TestCase):
    def setUp(self):
        self.profiles = sample_interests().profiles
        self.groups = europepmc.chunk_groups(europepmc.interest_clauses(self.profiles))
        self.start, self.end = dt.date(2026, 12, 14), dt.date(2026, 12, 15)
        self.assertGreaterEqual(len(self.groups[0]), 4)

    def find(self, searcher, **kw):
        return europepmc.find(self.profiles, self.start, self.end, searcher=searcher, **kw)

    def test_all_ok(self):
        s = FlakySearcher(fail=0)
        papers, hits = self.find(s)
        self.assertEqual(s.queries, europepmc.window_queries(self.profiles, self.start, self.end))
        self.assertEqual({p.key for p in papers}, {p.key for p in sample_papers()})

    def test_split_after_transient_failure(self):
        s = FlakySearcher(fail=1)
        papers, hits = self.find(s)
        first, half = self.groups[0], len(self.groups[0]) // 2
        self.assertEqual(s.queries[1:3], [europepmc.window_query(first[:half], self.start, self.end),
                                          europepmc.window_query(first[half:], self.start, self.end)])
        self.assertEqual(len(s.queries), len(self.groups) + 2)
        self.assertEqual({p.key for p in papers}, {p.key for p in sample_papers()})

    def test_gives_up_when_halves_fail_too(self):
        s = FlakySearcher(fail=99)
        with self.assertRaises(europepmc.SourceError) as cm:
            self.find(s)
        self.assertTrue(cm.exception.transient)
        self.assertEqual(len(s.queries), 1 + europepmc.MAX_SPLIT)

    def test_bad_query_not_split(self):
        s = FlakySearcher(fail=1, transient=False)
        with self.assertRaises(europepmc.SourceError) as cm:
            self.find(s)
        self.assertFalse(cm.exception.transient)
        self.assertEqual(len(s.queries), 1)

    def test_time_budget(self):
        s = FlakySearcher(fail=0)
        with self.assertRaises(europepmc.SourceError) as cm:
            self.find(s, budget=-1)
        self.assertTrue(cm.exception.transient)
        self.assertEqual(s.queries, [])


class BreakerTest(unittest.TestCase):
    def test_stops_waiting_after_outage(self):
        s = FlakySearcher(fail=1)
        b = europepmc.Breaker(s)
        with self.assertRaises(europepmc.SourceError):
            b("q1")
        with self.assertRaises(europepmc.SourceError) as cm:
            b("q2")
        self.assertTrue(cm.exception.transient)
        self.assertEqual(s.queries, ["q1"])        # 두 번째는 서버에 묻지 않음

    def test_bad_query_does_not_trip(self):
        s = FlakySearcher(fail=1, transient=False)
        b = europepmc.Breaker(s)
        with self.assertRaises(europepmc.SourceError):
            b("q1")
        recs, total = b("q2")
        self.assertEqual((s.queries, total), (["q1", "q2"], len(sample_records())))


if __name__ == "__main__":
    unittest.main()
