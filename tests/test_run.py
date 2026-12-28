"""하루·한 주를 흉내 낸다: 임시 git 저장소, 가짜 검색·메일, 정해 둔 시각."""

import datetime as dt
import json
import subprocess
import unittest
from unittest import mock

from paperdigest import europepmc, review, run
from paperdigest.mailer import Secrets
from paperdigest.store import Store, open_data

from helpers import (KST, FakeDetails, FakeFinder, FakeMailbox, FakeSender, TempRepo, sample_config, sample_interests,
                     sample_records, sh)

SECRETS = Secrets(user="sender@example.com", password="x", to=["me@example.com"])


def at(day: int, hh: int, mm: int, month: int = 12) -> dt.datetime:
    return dt.datetime(2026, month, day, hh, mm, tzinfo=KST)


class DownFinder:
    """Europe PMC 가 안 될 때: 부를 때마다 실패 (transient=True 면 503 같은 일시 오류)."""

    def __init__(self, transient: bool = True):
        self.transient = transient
        self.calls = []

    def __call__(self, profiles, start, end, preprints=True, min_year=0):
        self.calls.append((start, end))
        if self.transient:
            raise europepmc.SourceError("www.ebi.ac.uk 응답 오류 HTTP 503 (4번 시도)", transient=True)
        raise europepmc.SourceError("www.ebi.ac.uk 응답 오류 HTTP 400")


def summary():
    return {"basis": "full_text", "conclusions": ["PRG-1 은 씨앗 부위 불일치를 허용한다."],
            "results": ["결과 1.", "결과 2.", "결과 3.", "결과 4.", "결과 5."],
            "relevance": ["piRNA 표적 인식 규칙 연구와 바로 이어진다."]}


def paper_like(rec: dict, pmid: str, title: str) -> dict:
    """같은 초록에 번호와 제목만 다른 새 학술지 논문."""
    return dict(rec, id=pmid, pmid=pmid, pmcid="", doi=f"10.1/{pmid}", title=title)


class RunBase(unittest.TestCase):
    def setUp(self):
        self.t = TempRepo()
        self.cfg = sample_config()
        self.ints = sample_interests()
        self.sender = FakeSender()
        self.sleeps = []
        self.finder = FakeFinder([sample_records()])
        self.mailbox = FakeMailbox()
        self.pmcids = {}                                  # 지금 PMC 에 올라와 있는 논문 {PMID: PMC 번호}
        self.fulltext = lambda p: "FULL TEXT. " * 300
        self.details = FakeDetails()

    def tearDown(self):
        self.t.cleanup()

    def run_at(self, now, force=False, secrets=SECRETS, sleep=None):
        return run.run_once(self.t.repo, self.cfg, self.ints, secrets, now, force=force, finder=self.finder,
                            sender=self.sender, sleep=sleep or self.sleeps.append, timer=lambda: 0.0,
                            pmcids=lambda ids: {i: self.pmcids[i] for i in ids if i in self.pmcids},
                            fulltext=lambda p: self.fulltext(p), mailbox=self.mailbox, **self.details.fakes)

    def subjects(self):
        return [m.subject for m in self.sender.sent]

    def store(self, day: int) -> Store:
        return Store(open_data(self.t.repo), dt.date(2026, 12, day))

    def pending(self, day: int, **kw) -> list[str]:
        return [p.id for p, _ in review.pending(self.t.repo, self.store(day), self.cfg, self.ints, dt.date(2026, 12, day), **kw)]

    def write_review(self, now, scores):
        """Claude 예약 작업이 하는 일: review start → 점수 → check → 요약 → check → claude/ 갈래에 올림."""
        store = Store(open_data(self.t.repo), now.date())
        items = review.pending(self.t.repo, store, self.cfg, self.ints, now.date())
        period, sections = items[0]
        data = review.skeleton(period, sections)
        for sd in data["sections"]:
            for key, v in sd["scores"].items():
                v.update(score=scores[key], reason="이유")
        review.validate(data, sections, self.cfg, fill=True)
        for sd in data["sections"]:
            sd["summaries"] = {k: summary() for k in sd["picks"]}
            if period.kind != "daily":
                sd["topics"] = [{"name": "piRNA 표적 인식", "summary": "요약.", "papers": sd["picks"][:1]}]
        problems, _ = review.validate(data, sections, self.cfg)
        self.assertEqual(problems, [])
        self.t.push_review("claude/review-" + period.id, period.id, data)
        return period


class RunTest(RunBase):
    def test_week(self):
        # 월 03:50 — 아직 이르다 (보내는 시각 3시간 전부터 모음)
        ctx = self.run_at(at(14, 3, 50))
        self.assertEqual(self.finder.calls, [])
        self.assertEqual(self.subjects(), [])

        # 월 06:43 — 모으고 17분 기다렸다가 07:00 에 보냄
        ctx = self.run_at(at(14, 6, 43))
        self.assertEqual(self.finder.calls, [(dt.date(2026, 12, 6), dt.date(2026, 12, 13))])
        self.assertEqual(self.sleeps, [17 * 60])
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        self.assertEqual(ctx.errors, [])
        html = self.sender.sent[0].html
        self.assertIn("PRG-1 tolerates seed mismatches", html)
        self.assertIn("주목 저자", html)
        self.assertNotIn("hepatocellular", html)        # 암 논문은 빠짐

        # 월 08:13 — 다시 돌아도 같은 메일을 또 보내지 않는다
        self.run_at(at(14, 8, 13))
        self.assertEqual(len(self.sender.sent), 1)
        self.assertEqual(len(self.finder.calls), 1)

        # 화 06:43 — 새 논문이 없으면 매일 메일을 보내지 않는다 (같은 논문을 다시 찾아도 걸러짐)
        self.finder.batches = [sample_records()]
        ctx = self.run_at(at(15, 6, 43))
        self.assertEqual(self.finder.calls[-1], (dt.date(2026, 12, 13), dt.date(2026, 12, 14)))
        self.assertEqual(len(self.sender.sent), 1)

        # 일 21:37 — Claude 예약 작업이 요약을 올린다
        period = self.write_review(at(20, 21, 37), {"MED:41500001": 9, "PPR:PPR1100001": 6})
        self.assertEqual(period.id, "weekly-2026-12-21")

        # 월 06:43 — 요약을 옮기고, 07:00 에 주간 메일
        ctx = self.run_at(at(21, 6, 43))
        self.assertEqual(ctx.errors, [])
        self.assertIn("Claude 요약 도착: weekly-2026-12-21", ctx.report)
        self.assertEqual(self.subjects()[-1], "주간 주목 논문 2편 · 12월 14~20일")
        weekly = self.sender.sent[-1]
        self.assertIn("PRG-1</span> 은 씨앗 부위 불일치를 허용한다.", weekly.html)   # 관심사 키워드는 강조
        self.assertIn("piRNA 표적 인식", weekly.html)
        self.assertEqual(self.t.remote_branches(), ["data", "main"])       # 요약만 담긴 갈래는 지움

        # 다시 돌아도 주간 메일을 또 보내지 않는다
        n = len(self.sender.sent)
        self.run_at(at(21, 13, 17))
        self.assertEqual(len(self.sender.sent), n)

        # 1월 1일: 월간·분기 메일 후보는 주간 점수를 이어받는다
        store = Store(open_data(self.t.repo), dt.date(2026, 12, 31))
        items = dict((p.id, s) for p, s in review.pending(self.t.repo, store, self.cfg, self.ints, dt.date(2026, 12, 31)))
        self.assertEqual(set(items), {"monthly-2027-01-01", "quarterly-2027-01-01"})
        self.assertEqual(items["monthly-2027-01-01"][0].earlier_scores["MED:41500001"]["score"], 9)

    def test_fallback_then_late_summary(self):
        self.run_at(at(14, 6, 43))
        self.finder.batches = []
        self.run_at(at(21, 6, 43))                                   # 월요일: 요약이 아직 없음
        self.assertEqual(len(self.sender.sent), 1)
        ctx = self.run_at(at(21, 13, 17))
        self.assertTrue(any("기다리는 중" in x for x in ctx.report))
        self.run_at(at(21, 18, 47))                                  # 18:00 지나면 후보 메일 먼저
        fallback = self.sender.sent[-1]
        self.assertEqual(fallback.subject, "주간 주목 논문 후보 2편 · 12월 14~20일")
        self.assertEqual(fallback.attachments[0][0], "papers-for-claude-weekly-2026-12-21.txt")
        self.assertIn("PRG-1", fallback.attachments[0][1].decode("utf-8"))

        self.write_review(at(21, 20, 0), {"MED:41500001": 8, "PPR:PPR1100001": 2})
        self.run_at(at(22, 6, 43))                                   # 늦게 온 요약은 다음 실행에 보냄
        late = self.sender.sent[-1]
        self.assertEqual(late.subject, "주간 주목 논문 1편 · 12월 14~20일")
        n = len(self.sender.sent)
        self.run_at(at(22, 8, 13))
        self.assertEqual(len(self.sender.sent), n)

    def test_no_secrets_still_collects(self):
        ctx = self.run_at(at(14, 7, 5), secrets=Secrets("", "", []))
        self.assertEqual(self.sender.sent, [])
        self.assertTrue(ctx.errors and "비밀값" in ctx.errors[0])
        ctx = self.run_at(at(14, 8, 13))                              # 비밀값을 넣은 뒤에는 보냄
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])

    def test_search_server_down_then_back(self):
        good, self.finder = self.finder, DownFinder()
        ctx = self.run_at(at(14, 6, 47))           # Europe PMC 503: 실패로 끝내지 않고 다음 실행에 맡김
        self.assertEqual(ctx.errors, [])
        self.assertEqual(len(ctx.warnings), 1)
        self.assertIn("다음 자동 실행에서 다시 모읍니다", ctx.warnings[0])
        self.assertEqual((self.subjects(), self.sleeps), ([], []))
        self.finder = good
        ctx = self.run_at(at(14, 8, 13))           # 다음 실행: 같은 범위를 모아 바로 보냄
        self.assertEqual(self.finder.calls, [(dt.date(2026, 12, 6), dt.date(2026, 12, 13))])
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        self.assertEqual((ctx.errors, ctx.warnings), ([], []))

    def test_search_server_down_all_day(self):
        self.finder = FakeFinder([[]])
        self.run_at(at(14, 6, 43))                 # 월: 평소대로 모음 (새 논문 없음)
        self.finder = DownFinder()
        times = ((6, 47), (8, 13), (10, 47), (13, 17), (15, 47), (18, 47), (21, 47))
        results = [self.run_at(at(15, hh, mm)) for hh, mm in times]
        self.assertEqual([len(c.errors) for c in results], [0] * 7)    # 그날 안에는 ⚠ 만 (실행은 초록 체크)
        self.assertEqual([len(c.warnings) for c in results], [1] * 7)
        results = [self.run_at(at(16, hh, mm)) for hh, mm in ((6, 47), (8, 13))]
        self.assertEqual([len(c.errors) for c in results], [1, 0])      # 하루 넘게 안 되면 그날 한 번만 실패로 알림
        self.assertIn("12월 15일 (화) 06:47부터 하루 넘게 응답하지 않아", results[0].errors[0])
        self.assertEqual([len(c.warnings) for c in results], [0, 1])
        self.finder = FakeFinder()
        ctx = self.run_at(at(16, 10, 47))          # 수: 서버가 돌아오면 화요일 몫까지 이어서 모아 보낸다
        self.assertEqual(self.finder.calls, [(dt.date(2026, 12, 13), dt.date(2026, 12, 16))])
        self.assertEqual((ctx.errors, ctx.warnings), ([], []))
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 16일"])
        late = self.sender.sent[-1]
        self.assertIn("12월 15일 (화) 06:47부터 한동안 응답하지 않아 평소(07:00)보다 늦게 보냅니다", late.html)
        self.assertIn("늦게 보냅니다", late.text)
        state = Store(open_data(self.t.repo), dt.date(2026, 12, 16)).state
        self.assertNotIn("collect_down", state)     # 다 풀렸으니 다음 장애는 처음부터 다시 센다

    def test_search_server_down_for_hours(self):
        """2026-12-17 실제로 있었던 일: 검색 서버가 낮 동안 안 되다 저녁에 돌아옴 → 빨간 X 없이 늦게라도 보내고 까닭을 적음."""
        good, self.finder = self.finder, DownFinder()
        results = [self.run_at(at(14, hh, mm)) for hh, mm in ((10, 55), (12, 12), (16, 48))]
        self.assertEqual([len(c.errors) for c in results], [0, 0, 0])
        self.assertEqual(self.subjects(), [])
        self.finder = good
        ctx = self.run_at(at(14, 19, 58))
        self.assertEqual((ctx.errors, ctx.warnings), ([], []))
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        self.assertIn("10:55부터 한동안 응답하지 않아 평소(07:00)보다 늦게 보냅니다", self.sender.sent[0].html)

    def test_short_outage_no_late_note(self):
        good, self.finder = self.finder, DownFinder()
        self.run_at(at(14, 6, 40))                 # 한 번 실패했지만
        self.finder = good
        self.run_at(at(14, 6, 50))                 # 보내는 시각 전에 다시 모았으면 늦지 않았으니 까닭도 적지 않음
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        self.assertNotIn("늦게 보냅니다", self.sender.sent[0].html)

    def test_early_run_collects_ahead(self):
        """GitHub 예약 실행이 늦어 새벽에 온 실행이 미리 모아 두면, 7시 뒤 실행은 검색 서버 없이도 바로 보낸다."""
        ctx = self.run_at(at(14, 4, 39))
        self.assertEqual((self.subjects(), self.sleeps, len(self.finder.calls)), ([], [], 1))
        self.assertTrue(any(r.startswith("모으기: Europe PMC") for r in ctx.report))
        self.finder = DownFinder()
        ctx = self.run_at(at(14, 10, 55))
        self.assertEqual(self.finder.calls, [])
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        self.assertEqual((ctx.errors, ctx.warnings), ([], []))
        ctx = self.run_at(at(15, 3, 50))           # 3시간 전보다 이르면 아직 모으지 않음
        self.assertTrue(any("아직 이릅니다 (04:00부터)" in r for r in ctx.report))

    def test_schedule_note(self):
        self.assertEqual(run.schedule_note("47 21 * * *", at(14, 6, 50)), "예약 실행: 06:47 예정")
        self.assertEqual(run.schedule_note("47 21 * * *", at(14, 10, 55)),
                         "예약 실행: 06:47 예정이던 실행을 GitHub 가 4시간 8분 늦게 시작했습니다")
        self.assertEqual(run.schedule_note("47 12 * * *", at(15, 6, 23)),
                         "예약 실행: 21:47 예정이던 실행을 GitHub 가 8시간 36분 늦게 시작했습니다")
        self.assertEqual(run.schedule_note("17 4 * * *", at(14, 13, 40)),
                         "예약 실행: 13:17 예정이던 실행을 GitHub 가 23분 늦게 시작했습니다")
        for cron in ("", "*/5 * * * *", "0 9 * * 1", "x y z"):
            self.assertEqual(run.schedule_note(cron, at(14, 7, 0)), "")

    def test_search_query_rejected(self):
        self.finder = DownFinder(transient=False)
        ctx = self.run_at(at(14, 6, 47))           # 일시 오류가 아니면 바로 알린다
        self.assertEqual(len(ctx.errors), 1)
        self.assertIn("모으기 실패", ctx.errors[0])

    def test_now_while_search_server_down(self):
        self.finder = DownFinder()
        ctx = self.run_at(at(14, 9, 0), force=True)   # '지금 보내기'는 보내지 못했으니 실패로
        self.assertEqual(len(ctx.errors), 1)
        self.assertIn("몇 분 뒤 다시 실행해 보세요", ctx.errors[0])
        self.assertEqual(self.subjects(), [])

    def test_now_sends_immediately(self):
        self.run_at(at(14, 3, 0), force=True)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])

    def test_same_title_kept_once(self):
        recs = sample_records()
        pre = recs[1]
        twin = dict(pre, id="PPR9999999", doi="10.21203/rs.3.rs-1/v1",
                    bookOrReportDetails={"publisher": "Research Square"})
        published = dict(recs[0], id="41599999", pmid="41599999", pmcid="", doi="10.1/x", title=pre["title"],
                         authorList=pre["authorList"], abstractText=pre["abstractText"])
        self.finder.batches = [[pre, twin, recs[0]]]
        self.run_at(at(14, 6, 43))
        self.assertIn("2편", self.subjects()[0])                     # 같은 프리프린트는 한 번만
        self.finder.batches = [[published, twin]]
        self.run_at(at(15, 6, 43))
        self.assertEqual(len(self.sender.sent), 2)                   # 학술지판은 새 논문으로, 다른 서버판은 뺌
        daily = self.sender.sent[1]
        self.assertIn("1편", daily.subject)
        self.assertIn("프리프린트", daily.html)                       # '프리프린트였던 논문' 표시

    def test_state_on_data_branch(self):
        self.run_at(at(14, 6, 43))
        self.assertNotIn("state.json", self.t.git("ls-tree", "-r", "--name-only", "HEAD").split())   # main 은 그대로

        def show(path):
            return subprocess.run(["git", "show", f"data:{path}"], cwd=self.t.origin, capture_output=True,
                                  text=True, check=True).stdout

        st = json.loads(show("state.json"))
        self.assertEqual(st["daily"], {"": "2026-12-14"})
        self.assertEqual(st["batches"]["2026-12-14"]["kept"], 2)
        self.assertEqual(len(show("papers/2026-12.jsonl").splitlines()), 2)

    def test_mail_on_time_after_slow_collect(self):
        """모으기와 전문 받기에 걸린 시간만큼 덜 기다려 07:00 에 맞춘다."""
        ticks = iter([0.0] + [240.0] * 1000)          # 실행을 시작한 뒤 모으기에 4분이 걸린 것처럼
        run.run_once(self.t.repo, self.cfg, self.ints, SECRETS, at(14, 6, 43), finder=self.finder, sender=self.sender,
                     sleep=self.sleeps.append, timer=lambda: next(ticks), pmcids=lambda ids: {},
                     fulltext=lambda p: "", mailbox=self.mailbox, **self.details.fakes)
        self.assertEqual(self.sleeps, [13 * 60])
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])


class FullTextRunTest(RunBase):
    """전문은 모은 날 없다가 며칠 뒤에 올라오는 일이 많다: 받는 날이 다가오면 다시 찾는다."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.finder = FakeFinder([[dict(sample_records()[0], pmcid="")]])      # 모은 날에는 PMC 번호가 없음

    def test_pmc_number_that_appears_later(self):
        def fulltext(p):
            self.asked.append((p.key, p.pmcid))
            return "FULL TEXT. " * 300 if p.pmcid else ""
        self.fulltext = fulltext
        self.run_at(at(14, 6, 43))
        self.assertNotIn("전문 (PMC)", self.sender.sent[0].html)
        self.run_at(at(17, 6, 43))                   # 주중: 받는 날이 멀면 전문은 받지 않음
        self.assertEqual(self.asked, [("MED:41500001", "")])

        self.pmcids = {"41500001": "PMC12900001"}      # 그사이 PMC 에 전문이 올라옴
        ctx = self.run_at(at(20, 6, 43))
        self.assertIn("PMC 번호 확인: 모은 뒤에 공개 전문이 올라온 논문 1편", ctx.report)
        self.assertEqual(self.asked[-1], ("MED:41500001", "PMC12900001"))
        store = self.store(20)
        self.assertTrue(store.fulltext("MED:41500001").startswith("FULL TEXT."))
        self.assertEqual(store.recent(30)[0].pmcid, "PMC12900001")
        self.assertEqual(self.pending(20), ["weekly-2026-12-21"])

        self.run_at(at(21, 18, 47))                  # 주간 메일에도 PMC 링크가 붙는다
        self.assertIn("https://pmc.ncbi.nlm.nih.gov/articles/PMC12900001/", self.sender.sent[-1].html)

    def test_asked_once_a_day_when_not_public(self):
        def fulltext(p):
            self.asked.append(p.key)
            return ""
        self.fulltext = fulltext
        self.run_at(at(14, 6, 43))
        for hh in (8, 13, 18):
            self.run_at(at(20, hh, 0))
        self.assertEqual(len(self.asked), 2)              # 14일 한 번, 20일 한 번
        self.run_at(at(21, 6, 43))                      # 받는 날 아침에 한 번 더
        self.assertEqual(len(self.asked), 3)

    def test_busy_server_is_asked_again(self):
        def fulltext(p):
            self.asked.append(p.key)
            raise europepmc.SourceError("www.biorxiv.org 응답 오류 HTTP 429", transient=True)
        self.fulltext = fulltext
        self.run_at(at(14, 6, 43))
        self.asked.clear()
        for hh in (6, 8, 10, 13, 15, 18):
            ctx = self.run_at(at(20, hh, 47))
            self.assertEqual(ctx.errors, [])
        self.assertEqual(len(self.asked), run.FULLTEXT_TRIES)       # 바빠서 못 받은 것은 다음 실행에서 다시, 하루 네 번까지
        self.fulltext = lambda p: "FULL TEXT. " * 300
        self.run_at(at(21, 4, 14))
        self.assertTrue(self.store(21).has_fulltext("MED:41500001"))

    def test_pmc_lookup_failure_is_harmless(self):
        def down(ids):
            self.asked.append(ids)
            raise europepmc.SourceError("pmc.ncbi.nlm.nih.gov 응답 오류 HTTP 503", transient=True)
        ctx = run.run_once(self.t.repo, self.cfg, self.ints, SECRETS, at(14, 6, 43), finder=self.finder,
                           sender=self.sender, sleep=self.sleeps.append, timer=lambda: 0.0, pmcids=down,
                           fulltext=lambda p: "", mailbox=self.mailbox, **self.details.fakes)
        self.assertEqual((ctx.errors, self.asked), ([], [["41500001"]]))
        self.assertEqual(self.subjects(), ["일일 새 논문 1편 · 12월 14일"])


class DetailsRunTest(RunBase):
    """저자 소속과 학술지 IF: 모은 뒤에 찾아 기록하고 매일·정기 메일에 보인다. 못 찾아도 메일은 나간다."""

    TORONTO = "Department of Molecular Genetics, University of Toronto, Toronto, Canada"

    def test_daily_and_weekly_mail(self):
        (self.t.repo / "학술지-IF.md").write_text("## 2025\n- Genes Dev: 7.4\n", encoding="utf-8")
        genes = paper_like(sample_records()[0], "41500010", "PRG-1 guides piRNA silencing in the C. elegans germline")
        genes["journalInfo"] = {"journal": {"medlineAbbreviation": "Genes Dev", "issn": "0890-9369"}}
        self.finder = FakeFinder([[*sample_records(), genes]])
        self.details = FakeDetails({"PPR:PPR1100001": self.TORONTO}, {"0305-1048": 18.23})
        ctx = self.run_at(at(14, 6, 43))
        self.assertIn("저자 소속·학술지 IF: 소속 1편 · IF 추정치 1종 찾음", ctx.report)
        html = self.sender.sent[0].html
        self.assertIn("<i>Genes Dev</i> · <b style=\"color:#374151;\">IF 7.4</b> · 2026-12-12", html)     # 공식 IF 는 굵게
        self.assertIn("<i>Nucleic Acids Res</i> · 추정 IF 18.2 · 2026-12-12", html)
        self.assertIn(">University of Toronto, Canada</div>", html)                                 # 모두 같은 곳이면 번호 없이
        self.assertIn("<i>bioRxiv</i> · 2026-", html)                                              # 프리프린트에는 IF 가 없음
        store = self.store(14)
        self.assertEqual(store.journals, {"Nucleic Acids Res": {"if": 18.23, "at": "2026-12-14"}})
        self.assertEqual({p.key: p.affiliations for p in store.recent(5)}["PPR:PPR1100001"], [self.TORONTO])

        self.run_at(at(14, 8, 13))                                      # 다 찾았으면 다시 묻지 않는다
        self.assertEqual((self.details.asked_papers, self.details.asked_journals), (["PPR:PPR1100001"], ["0305-1048"]))
        self.run_at(at(21, 18, 47))
        self.assertIn("주간 주목 논문 후보", self.subjects()[-1])
        for text in ("IF 7.4", "추정 IF 18.2", "University of Toronto, Canada"):
            self.assertIn(text, self.sender.sent[-1].html)

    def test_records_from_before_are_filled(self):
        """소속을 적지 않던 때 모은 논문도 정기 메일 전에 채운다."""
        self.run_at(at(14, 6, 43))
        store = self.store(14)
        path = store.root / "papers" / "2026-12.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for r in rows:
            r.pop("affiliations", None)
            r["authors"] = [a[:4] for a in r["authors"]]
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        store.state["no_affiliation"] = {}
        store.commit("예전 기록처럼")
        self.details = FakeDetails({r["key"]: self.TORONTO for r in rows})
        self.run_at(at(15, 6, 43))
        self.assertEqual(sorted(self.details.asked_papers), ["MED:41500001", "PPR:PPR1100001"])
        self.assertEqual([[a.places for a in p.authors] for p in self.store(15).recent(5)], [[[0]] * 3, [[0]] * 2])

    def test_gives_up_after_three_days(self):
        for day in range(14, 20):
            for hh in (7, 13):
                self.run_at(at(day, hh, 0))
        self.assertEqual(self.details.asked_papers, ["PPR:PPR1100001"] * 3)      # 하루 한 번, 사흘까지만
        self.assertEqual(self.store(19).state["no_affiliation"], {"PPR:PPR1100001": ["2026-12-14", "2026-12-15", "2026-12-16"]})

    def test_trouble_does_not_stop_mail(self):
        def broken(papers, stop):
            raise RuntimeError("뜻밖의 응답")
        self.details.affiliations = broken
        with self.assertLogs("paperdigest", level="ERROR"):
            ctx = self.run_at(at(14, 7, 3))
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        self.assertEqual((ctx.errors, len(ctx.warnings)), ([], 1))
        self.assertIn("뜻밖의 응답", ctx.warnings[0])

    def test_time_limit(self):
        """메일 보낼 시각이 지났으면 잠깐만, 새벽이면 넉넉히 찾는다."""
        budgets = []
        with mock.patch.object(run.details, "prepare", lambda ctx, budget: budgets.append(budget)):
            self.run_at(at(14, 7, 30))
            self.run_at(at(15, 4, 30))
        self.assertEqual(budgets, [run.DETAILS_BUDGET_LATE, run.DETAILS_BUDGET])

    def test_test_mail(self):
        self.details = FakeDetails({"PPR:PPR1100001": self.TORONTO}, {"0305-1048": 18.23})
        run.test_mail(self.t.repo, self.cfg, self.ints, SECRETS, at(14, 10, 0), finder=self.finder, sender=self.sender,
                      **self.details.fakes)
        for text in ("추정 IF 18.2", "University of Toronto, Canada", "University of Chicago, USA"):
            self.assertIn(text, self.sender.sent[0].html)


class DailyReviewTest(RunBase):
    """매일 메일의 Claude 요약: 07:00 까지 오면 싣고, 늦으면 지금까지처럼 보낸다."""

    SCORES = {"MED:41500001": 9, "PPR:PPR1100001": 2}

    def setUp(self):
        super().setUp()
        records = sample_records()
        records[1]["authorList"]["author"].pop()          # 두 번째 논문은 주목 저자가 없는 논문으로
        self.finder = FakeFinder([records])

    def test_summary_in_morning_mail(self):
        self.run_at(at(14, 4, 14))                       # 새벽에 온 예약 실행이 모으고 전문까지 받아 둠
        self.assertEqual(self.subjects(), [])
        store = self.store(14)
        self.assertTrue(store.batch("2026-12-14")["prepared"])
        self.assertTrue(store.has_fulltext("PPR:PPR1100001"))
        self.assertEqual(self.write_review(at(14, 5, 20), self.SCORES).id, "daily-2026-12-14")
        self.assertEqual(self.pending(14), [])             # 올린 요약은 다시 쓰지 않음

        ctx = self.run_at(at(14, 5, 40))                 # 요약을 올리면 깨어나는 실행: 옮기기만 하고 메일은 아직
        self.assertIn("Claude 요약 도착: daily-2026-12-14", ctx.report)
        self.assertEqual((self.subjects(), self.sleeps), ([], []))
        self.assertEqual(self.t.remote_branches(), ["data", "main"])

        ctx = self.run_at(at(14, 6, 55))
        self.assertEqual((ctx.errors, self.sleeps), ([], [5 * 60]))
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        html = self.sender.sent[0].html
        self.assertIn("꼭 볼 논문", html)
        self.assertIn("PRG-1</span> 은 씨앗 부위 불일치를 허용한다.", html)
        self.assertIn("키워드만 겹친 논문 1편", html)
        self.assertNotIn("AI 요약 아님", html)
        self.run_at(at(14, 8, 13))
        self.assertEqual(len(self.sender.sent), 1)

    def test_summary_arrives_while_waiting(self):
        """07:00 를 기다리는 실행이 돌고 있으면 그사이 올라온 요약도 보내기 직전에 싣는다."""
        self.run_at(at(14, 4, 14))

        def sleep(seconds):
            self.sleeps.append(seconds)
            self.write_review(at(14, 6, 50), self.SCORES)
        ctx = self.run_at(at(14, 6, 43), sleep=sleep)
        self.assertEqual((ctx.errors, self.sleeps), ([], [17 * 60]))
        self.assertIn("키워드만 겹친 논문 1편", self.sender.sent[0].html)

    def test_late_summary_does_not_delay_or_repeat_mail(self):
        self.run_at(at(14, 4, 14))
        store = self.store(14)
        items = review.pending(self.t.repo, store, self.cfg, self.ints, dt.date(2026, 12, 14))
        self.run_at(at(14, 6, 55))                       # 요약이 아직 없으면 지금까지와 같은 메일이 제시간에
        self.assertEqual(self.subjects(), ["일일 새 논문 2편 · 12월 14일"])
        html = self.sender.sent[0].html
        self.assertIn("AI 요약 아님", html)
        self.assertNotIn("제시간에 오지 않아", html)            # 요약을 쓴 적이 없는 사람에게는 말하지 않음
        self.assertEqual(self.pending(14), [])             # 메일이 나간 뒤에는 새로 시작하지 않음

        with mock.patch.object(review, "pending", return_value=items):     # 그 전에 시작한 작업이 뒤늦게 올림
            self.write_review(at(14, 7, 10), {"MED:41500001": 9, "PPR:PPR1100001": 6})
        ctx = self.run_at(at(14, 7, 12))
        self.assertIn("Claude 요약 도착: daily-2026-12-14", ctx.report)
        self.assertEqual(len(self.sender.sent), 1)         # 같은 논문으로 메일을 또 보내지 않음

        sec = review.pending(self.t.repo, self.store(20), self.cfg, self.ints, dt.date(2026, 12, 20))[0][1][0]
        self.assertEqual(sec.earlier_scores["PPR:PPR1100001"]["from"], "daily-2026-12-14")   # 주간이 이어 씀
        self.assertEqual(sec.earlier_summaries["MED:41500001"]["conclusions"], summary()["conclusions"])

    def test_missing_summary_is_explained(self):
        self.run_at(at(14, 4, 14))
        self.write_review(at(14, 5, 20), self.SCORES)
        self.run_at(at(14, 6, 55))
        self.finder.batches = [[paper_like(sample_records()[0], "41599999", "Another PRG-1 story in C. elegans")]]
        self.run_at(at(15, 6, 55))                       # 어제까지 오던 요약이 오늘은 안 옴
        html = self.sender.sent[-1].html
        self.assertIn("오늘은 Claude 요약이 제시간에 오지 않아", html)
        self.assertIn("AI 요약 아님", html)

    def test_turned_off(self):
        self.cfg.daily_summaries = 0
        self.run_at(at(14, 4, 14))
        self.assertEqual(self.pending(14), [])

    def test_daily_comes_before_weekly(self):
        self.run_at(at(14, 6, 43))
        self.assertEqual(self.pending(20, collecting=True), [])     # 일요일 새벽, 모으기 전: 주간은 오늘 논문까지 다루므로 미룸
        self.finder.batches = [[paper_like(sample_records()[0], "41599999", "Another PRG-1 story in C. elegans")]]
        self.run_at(at(20, 5, 18))
        self.assertEqual(self.pending(20), ["daily-2026-12-20", "weekly-2026-12-21"])

    def test_newer_push_survives_cleanup(self):
        """일일을 올린 뒤 같은 갈래에 주간을 더 올리는 동안 Actions 가 갈래를 지우지 않는다."""
        self.run_at(at(14, 4, 14))
        self.write_review(at(14, 5, 20), self.SCORES)
        clone = self.t.tmp / "clone-claude-review-daily-2026-12-14"
        real = review.only_reviews

        def push_more(repo, branch):
            (clone / "review" / "weekly-2026-12-14.json").write_text("{}", encoding="utf-8")
            for args in (("add", "-A"), ("commit", "-q", "-m", "더"), ("push", "-q", "origin", "HEAD")):
                sh("git", "-c", "user.name=c", "-c", "user.email=c@example.com", "-c", "commit.gpgsign=false", *args, cwd=clone)
            return real(repo, branch)
        with mock.patch.object(review, "only_reviews", push_more):
            ctx = self.run_at(at(14, 5, 40))
        self.assertIn("Claude 요약 도착: daily-2026-12-14", ctx.report)
        self.assertIn("claude/review-daily-2026-12-14", self.t.remote_branches())

    def test_broken_review_does_not_stop_mail(self):
        self.run_at(at(14, 4, 14))
        self.t.push_review("claude/bad", "daily-2026-12-14", {"sections": [{"theme": "", "scores": [1, 2], "summaries": 3}]})
        ctx = self.run_at(at(14, 6, 55))
        self.assertEqual(ctx.errors, [])
        self.assertIn("AI 요약 아님", self.sender.sent[0].html)


if __name__ == "__main__":
    unittest.main()
