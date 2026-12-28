import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from paperdigest import periods, review
from paperdigest.config import PeriodConfig
from paperdigest.match import Matcher
from paperdigest.store import Store

from helpers import sample_config, sample_interests, sample_papers


def filled(sections, scores: dict[str, int]) -> dict:
    data = review.skeleton(sections[0].period, sections)
    for sd in data["sections"]:
        for key, v in sd["scores"].items():
            v["score"] = scores.get(key, 5)
            v["reason"] = "시험용 이유"
    return data


def summary(n_results=5):
    return {"basis": "abstract", "conclusions": ["결론 문장."], "results": [f"결과 {i}." for i in range(n_results)],
            "relevance": ["관련성 문장."]}


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = sample_config()
        self.ints = sample_interests()
        self.store = Store(self.tmp, dt.date(2026, 12, 20))
        profile = self.ints.profiles[0]
        m = Matcher(profile)
        papers = []
        for p in sample_papers():
            tm = m.evaluate(p)
            if tm:
                p.themes[""] = tm
                p.day = "2026-12-15"
                papers.append(p)
        self.store.add_papers(papers)
        self.period = periods.parse_id("weekly-2026-12-21")
        self.sections = review.build_sections(self.store, self.cfg, self.ints, self.period)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sections(self):
        self.assertEqual(len(self.sections), 1)
        keys = [p.key for p in self.sections[0].candidates]
        self.assertEqual(keys[0], "MED:41500001")       # 관심사 점수 높은 순
        self.assertEqual(set(keys), {"MED:41500001", "PPR:PPR1100001"})
        self.assertEqual(review.build_sections(self.store, self.cfg, self.ints, periods.parse_id("weekly-2026-12-14")), [])

    def test_choose(self):
        sec = self.sections[0]
        rule = PeriodConfig(min_papers=2, max_papers=5)
        self.assertEqual(review.choose(sec, {"MED:41500001": 9, "PPR:PPR1100001": 6}, rule, 7),
                         ["MED:41500001", "PPR:PPR1100001"])                   # 최소 2편까지 채움
        self.assertEqual(review.choose(sec, {"MED:41500001": 9, "PPR:PPR1100001": 3}, rule, 7),
                         ["MED:41500001"])                                     # 4점 아래로는 채우지 않음
        self.assertEqual(review.choose(sec, {"MED:41500001": 8, "PPR:PPR1100001": 9}, PeriodConfig(min_papers=1, max_papers=1), 7),
                         ["PPR:PPR1100001"])

    def test_validate_flow(self):
        data = review.skeleton(self.period, self.sections)
        problems, _ = review.validate(data, self.sections, self.cfg, fill=True)
        self.assertTrue(any("score" in p for p in problems))
        self.assertNotIn("picks", data["sections"][0])

        data = filled(self.sections, {"MED:41500001": 9, "PPR:PPR1100001": 6})
        problems, _ = review.validate(data, self.sections, self.cfg, fill=True)
        sd = data["sections"][0]
        self.assertEqual(sd["picks"], ["MED:41500001", "PPR:PPR1100001"])
        self.assertEqual(set(sd["summaries"]), {"MED:41500001", "PPR:PPR1100001"})   # 요약 칸이 더해짐
        self.assertTrue(any("summaries" in p for p in problems))
        self.assertTrue(any("topics" in p for p in problems))

        sd["summaries"] = {"MED:41500001": summary(), "PPR:PPR1100001": summary(3)}
        sd["topics"] = [{"name": "piRNA 표적 인식", "summary": "한 문장.", "papers": ["MED:41500001"]}]
        problems, notes = review.validate(data, self.sections, self.cfg, fill=True)
        self.assertEqual(problems, [])
        self.assertTrue(any("5개를 권합니다" in n for n in notes))

        bad = dict(summary(), basis="guess", conclusions=["a", "b", "c", "d"])
        sd["summaries"]["MED:41500001"] = bad
        problems, _ = review.validate(data, self.sections, self.cfg)
        self.assertEqual(len(problems), 2)

    def test_skeleton_keeps_existing(self):
        data = filled(self.sections, {"MED:41500001": 9})
        again = review.skeleton(self.period, self.sections, data)
        self.assertEqual(again["sections"][0]["scores"]["MED:41500001"]["score"], 9)

    def test_monthly_reuses_weekly_scores(self):
        data = filled(self.sections, {"MED:41500001": 9, "PPR:PPR1100001": 6})
        data["sections"][0]["summaries"] = {"MED:41500001": summary(), "PPR:PPR1100001": summary()}
        self.store.save_review(self.period.id, data)
        month = periods.parse_id("monthly-2027-01-01")
        secs = review.build_sections(self.store, self.cfg, self.ints, month)
        self.assertEqual(secs[0].earlier_scores["MED:41500001"]["score"], 9)
        sk = review.skeleton(month, secs)
        self.assertEqual(sk["sections"][0]["scores"]["MED:41500001"]["from"], "weekly-2026-12-21")
        problems, notes = review.validate(sk, secs, self.cfg, fill=True)
        self.assertTrue(any("요약을 옮겨" in n for n in notes))   # 앞선 요약을 가져옴
        self.assertEqual(sk["sections"][0]["summaries"]["MED:41500001"]["results"], summary()["results"])

    # ------------------------------------------------------------------ 일일 메일

    def daily(self, scores: dict[str, int], noted: bool = False):
        """시험 논문은 둘 다 주목 저자가 있다. noted=False 면 주목 저자가 없는 논문처럼 기록을 고쳐 둔다."""
        if not noted:
            self.store.update_papers({p.key: {"themes": {"": dict(p.themes[""].to_dict(), noted=[])}}
                                      for p in self.store.recent(30)})
        day = periods.parse_id("daily-2026-12-15")
        secs = review.build_sections(self.store, self.cfg, self.ints, day)
        return day, secs, filled(secs, scores)

    def test_daily_flow(self):
        day, secs, data = self.daily({"MED:41500001": 9, "PPR:PPR1100001": 5})
        self.assertNotIn("topics", data["sections"][0])
        problems, _ = review.validate(data, secs, self.cfg, fill=True)
        self.assertEqual(data["sections"][0]["picks"], ["MED:41500001", "PPR:PPR1100001"])      # 4점 이상이면 요약
        self.assertTrue(any("MED:41500001: 꼭 볼 논문" in p and "주요 결과 5개" in p for p in problems))
        self.assertTrue(any("PPR:PPR1100001: 관련 논문" in p and "주요 결과 3개" in p for p in problems))
        data["sections"][0]["summaries"] = {"MED:41500001": summary(), "PPR:PPR1100001": summary(3)}
        self.assertEqual(review.validate(data, secs, self.cfg, fill=True), ([], []))               # 핵심 주제는 묻지 않음

        self.store.save_review(day.id, data)
        out = review.daily_results(self.store, self.cfg, self.ints.profiles[0], secs[0].candidates)
        self.assertEqual({k: (v["score"], bool(v["summary"])) for k, v in out.items()},
                         {"MED:41500001": (9, True), "PPR:PPR1100001": (5, True)})

    def test_daily_low_score_has_no_summary(self):
        day, secs, data = self.daily({"MED:41500001": 9, "PPR:PPR1100001": 3})
        data["sections"][0]["summaries"] = {"MED:41500001": summary(), "PPR:PPR1100001": "모양이 다른 요약"}
        self.assertEqual(review.validate(data, secs, self.cfg)[0], [])
        self.store.save_review(day.id, data)
        out = review.daily_results(self.store, self.cfg, self.ints.profiles[0], secs[0].candidates)
        self.assertEqual(out["PPR:PPR1100001"], {"score": 3, "reason": "시험용 이유", "summary": None})
        self.cfg.daily_summaries = 0                      # 꺼 두면 예전 요약도 쓰지 않음
        self.assertEqual(review.daily_results(self.store, self.cfg, self.ints.profiles[0], secs[0].candidates), {})

    def test_daily_noted_author_is_summarized(self):
        """주목 저자의 논문은 점수가 낮아도 짧게 요약한다 (정기 메일의 꼭 볼 논문은 점수로만)."""
        _, secs, data = self.daily({"MED:41500001": 2, "PPR:PPR1100001": 1}, noted=True)
        problems, _ = review.validate(data, secs, self.cfg, fill=True)
        self.assertEqual(data["sections"][0]["picks"], ["MED:41500001", "PPR:PPR1100001"])
        self.assertTrue(any("MED:41500001: 주목 저자의 논문" in p and "주요 결과 3개" in p for p in problems))
        self.assertEqual(review.picks_of(self.sections[0], data["sections"][0], self.cfg), [])

    def test_daily_limit(self):
        self.cfg.daily_summaries = 1
        _, secs, data = self.daily({"MED:41500001": 7, "PPR:PPR1100001": 8})
        self.assertEqual(review.picks_of(secs[0], data["sections"][0], self.cfg), ["PPR:PPR1100001"])

    def test_no_abstract_no_text(self):
        """초록도 전문도 없는 논문에 결과를 지어내게 하지 않는다."""
        day, secs, data = self.daily({"MED:41500001": 9, "PPR:PPR1100001": 2})
        empty = {"basis": "abstract", "conclusions": [], "results": [], "relevance": ["제목만 보고 판단했다."]}
        data["sections"][0]["summaries"] = {"MED:41500001": empty}
        self.assertEqual(len(review.validate(data, secs, self.cfg)[0]), 2)       # 초록이 있으면 결론·결과를 써야 함
        secs[0].candidates[0].abstract = ""
        self.assertEqual(review.validate(data, secs, self.cfg)[0], [])
        empty["basis"] = "full_text"                                            # 전문을 읽었다면 비워 둘 수 없음
        self.assertEqual(len(review.validate(data, secs, self.cfg)[0]), 2)

    def test_weekly_continues_daily(self):
        day, secs, data = self.daily({"MED:41500001": 9, "PPR:PPR1100001": 6})
        data["sections"][0]["summaries"] = {"MED:41500001": summary()}
        self.store.save_review(day.id, data)
        self.store.save_fulltext("MED:41500001", "Full text body.")
        sec = review.build_sections(self.store, self.cfg, self.ints, self.period)[0]
        self.assertEqual(sec.earlier_scores["MED:41500001"], {"score": 9, "reason": "시험용 이유", "from": day.id})
        text = review.describe(sec, self.store, self.cfg)
        self.assertIn("앞선 결론(초록 기준): 결론 문장.", text)
        self.assertIn("전문이 그 뒤에 들어왔습니다", text)                             # 다시 읽고 고칠 까닭을 알려 줌
        self.assertIn("MED_41500001.txt (15자)", text)
        self.assertIn("초록: Background: ", text)                                  # 요약이 없던 6점 논문은 초록을 보여 줌
        self.assertIn("[새로 평가할 후보 0편]", text)
        sk = review.skeleton(self.period, [sec])
        _, notes = review.validate(sk, [sec], self.cfg, fill=True)
        self.assertTrue(any("daily-2026-12-15 의 요약을 옮겨" in n for n in notes))
        self.assertEqual([p.key for p in review.reading_list(sec, 10)], ["MED:41500001", "PPR:PPR1100001"])
        data["sections"][0]["summaries"]["MED:41500001"]["basis"] = "full_text"
        self.store.save_review(day.id, data)
        sec = review.build_sections(self.store, self.cfg, self.ints, self.period)[0]
        self.assertEqual([p.key for p in review.reading_list(sec, 10)], ["PPR:PPR1100001"])      # 전문으로 요약한 논문은 뺌

    def test_broader_review_wins(self):
        for pid, score in (("weekly-2026-12-21", 7), ("daily-2026-12-15", 9), ("monthly-2027-01-01", 5)):
            data = filled(self.sections, {"MED:41500001": score})
            self.store.save_review(pid, data)
        quarter = review.build_sections(self.store, self.cfg, self.ints, periods.parse_id("quarterly-2027-01-01"))[0]
        self.assertEqual(quarter.earlier_scores["MED:41500001"]["from"], "monthly-2027-01-01")
        month = review.build_sections(self.store, self.cfg, self.ints, periods.parse_id("monthly-2027-01-01"))[0]
        self.assertEqual(month.earlier_scores["MED:41500001"]["from"], "weekly-2026-12-21")

    def test_candidate_added_after_review(self):
        """요약을 쓴 뒤에 후보가 늘어도(늦게 모은 날 등) 요약을 버리지 않는다. 쓰는 쪽 검사는 그대로 엄격하다."""
        data = filled(self.sections, {"MED:41500001": 9})
        sd = data["sections"][0]
        del sd["scores"]["PPR:PPR1100001"]
        sd["summaries"] = {"MED:41500001": summary()}
        sd["topics"] = [{"name": "주제", "summary": "요약.", "papers": ["MED:41500001"]}]
        problems, notes = review.validate(data, self.sections, self.cfg)
        self.assertEqual(problems, [])
        self.assertTrue(any("평가한 뒤에 들어온 후보" in n for n in notes))
        self.assertTrue(review.validate(data, self.sections, self.cfg, fill=True)[0])
        sd["scores"] = {}
        self.assertTrue(review.validate(data, self.sections, self.cfg)[0])

    def test_reviewed_papers_stay_candidates(self):
        """평가한 뒤에 다른 요약이 도착해 후보 순위가 달라져도, 평가한 논문은 후보에서 빠지지 않는다."""
        self.cfg.review_candidates = 1
        data = filled(self.sections, {})
        sec = review.build_sections(self.store, self.cfg, self.ints, self.period)[0]
        self.assertEqual([p.key for p in sec.candidates], ["MED:41500001"])
        sec = review.build_sections(self.store, self.cfg, self.ints, self.period, data)[0]
        self.assertEqual({p.key for p in sec.candidates}, {"MED:41500001", "PPR:PPR1100001"})

    def test_update_papers(self):
        self.assertEqual(self.store.update_papers({"PPR:PPR1100001": {"pmcid": "PMC77"}, "MED:0": {"pmcid": "PMC1"}}), 1)
        self.assertEqual(self.store.update_papers({"PPR:PPR1100001": {"pmcid": "PMC77"}}), 0)     # 이미 같으면 그대로
        papers = {p.key: p for p in self.store.recent(30)}
        self.assertEqual(papers["PPR:PPR1100001"].pmcid, "PMC77")
        self.assertEqual(len(papers), 2)
        self.assertEqual(papers["MED:41500001"].pmcid, "PMC12900001")

    def test_describe(self):
        text = review.describe(self.sections[0], self.store, self.cfg)
        self.assertIn("[내 연구]", text)
        self.assertIn("MED:41500001", text)
        self.assertIn("전문: 없음", text)


if __name__ == "__main__":
    unittest.main()
