"""새벽 예약 작업: 오늘 논문을 아직 모으지 않았으면 Actions 를 깨우고 기다린다 (실제로 깨우거나 기다리지는 않음)."""

import datetime as dt
import json
import unittest
from unittest import mock

from paperdigest import wake
from paperdigest.store import Store, open_data

from helpers import KST, TempRepo, sample_config

NOW = dt.datetime(2026, 12, 16, 5, 17, tzinfo=KST)


class FakeGitHub:
    """gh api 대신: 실행 목록을 돌려주고, 깨우면 on_dispatch 를 부른다."""

    def __init__(self, runs=(), on_dispatch=lambda: None, error: str = ""):
        self.runs, self.on_dispatch, self.error = list(runs), on_dispatch, error
        self.dispatched: list[tuple] = []

    def __call__(self, *args):
        if self.error:
            raise wake.WakeError(self.error)
        if "POST" in args:
            self.dispatched.append(args)
            self.on_dispatch()
            return ""
        return json.dumps({"workflow_runs": self.runs})


def run_info(status: str, created: str) -> dict:
    return {"status": status, "created_at": created}


class WakeTest(unittest.TestCase):
    def setUp(self):
        self.t = TempRepo()
        self.addCleanup(self.t.cleanup)
        self.cfg = sample_config()
        self.clock = 0.0
        store = Store(open_data(self.t.repo, create=True), dt.date(2026, 12, 15))
        store.commit("첫 기록")

    def collected(self, prepared: bool = True):
        """Actions 가 오늘 논문을 모아 data 갈래에 올린 것처럼."""
        store = Store(open_data(self.t.repo), dt.date(2026, 12, 16))
        store.state["batches"]["2026-12-16"] = {"kept": 3, **({"prepared": True} if prepared else {})}
        store.commit("모음")

    def collect(self, github, now=NOW, on_sleep=lambda: None):
        def sleep(seconds):
            self.clock += seconds
            on_sleep()
        with self.assertNoLogs("paperdigest", level="WARNING"):
            return wake.collect(self.t.repo, self.cfg, now, api=github, sleep=sleep, timer=lambda: self.clock)

    def test_already_collected(self):
        self.collected()
        github = FakeGitHub()
        self.assertIn("✔ 오늘 논문을 모아 두었습니다 (새 관심 논문 3편)", self.collect(github))
        self.assertEqual(github.dispatched, [])

    def test_wakes_actions_and_waits(self):
        github = FakeGitHub(runs=[run_info("completed", "2026-12-15T12:47:00Z")], on_dispatch=self.collected)
        self.assertIn("✔ 오늘 논문을 모아 두었습니다", self.collect(github))
        args = github.dispatched[0]
        self.assertTrue(args[2].endswith("/actions/workflows/paper-digest.yml/dispatches"), args)
        self.assertIn("inputs[action]=자동", args)
        self.assertEqual(self.clock, wake.POLL)

    def test_waits_for_run_in_progress(self):
        self.collected(prepared=False)                    # 모으고 전문을 받는 중
        github = FakeGitHub(runs=[run_info("in_progress", "2026-12-15T20:10:00Z")])
        text = self.collect(github, on_sleep=lambda: self.clock >= 30 and self.collected())
        self.assertIn("✔ 오늘 논문을 모아 두었습니다", text)
        self.assertEqual(github.dispatched, [])

    def test_asks_to_call_again(self):
        github = FakeGitHub()
        text = self.collect(github)
        self.assertIn("한 번 더 실행해 이어서 기다리세요", text)
        self.assertLessEqual(self.clock, wake.WAIT)
        self.assertEqual(len(github.dispatched), 1)

    def test_gives_up(self):
        done = [run_info("completed", f"2026-12-15T19:{m}:00Z") for m in (10, 30, 50)]     # 04:10, 04:30, 04:50 에 돌았지만 못 모음
        github = FakeGitHub(runs=done)
        self.assertIn("그만 기다립니다", self.collect(github))
        self.assertEqual((github.dispatched, self.clock), ([], 0.0))
        self.assertIn("깨우지 못했습니다: 권한 없음", self.collect(FakeGitHub(error="권한 없음")))

    def test_outside_window(self):
        for hh, mm in ((3, 37), (7, 0), (21, 37)):
            now = NOW.replace(hour=hh, minute=mm)
            github = FakeGitHub()
            self.assertIn("모으는 시간(04:00~07:00)이 아니어서", self.collect(github, now))
            self.assertEqual(github.dispatched, [])
            self.assertFalse(wake.collecting(Store(open_data(self.t.repo), now.date()), self.cfg, now))
        self.assertTrue(wake.collecting(Store(open_data(self.t.repo), NOW.date()), self.cfg, NOW))

    def test_slug(self):
        for url in ("https://github.com/lab/paper-digest.git", "git@github.com:lab/paper-digest.git",
                    "http://local_proxy@127.0.0.1:41000/git/lab/paper-digest", "https://github.com/lab/paper-digest/"):
            with mock.patch.object(wake, "git", return_value=mock.Mock(stdout=url + "\n")):
                self.assertEqual(wake.slug(self.t.repo), "lab/paper-digest")


if __name__ == "__main__":
    unittest.main()
