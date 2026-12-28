"""메일 창구: 받은편지함 → 관심사 고치기·찾기 → 답장 (임시 git 저장소, 가짜 메일함·검색·메일)."""

import datetime as dt
import json
import os
import subprocess
import unittest
from email import policy
from email.parser import BytesParser
from unittest import mock

from paperdigest import inbox, run
from paperdigest.edit import InterestsDoc
from paperdigest.mailer import Secrets

from helpers import (KST, FakeDetails, FakeFinder, FakeMailbox, FakeSearcher, FakeSender, TempRepo, make_mail, sample_config,
                     sample_interests, sh)

SECRETS = Secrets(user="paper.bot@gmail.com", password="x", to=["me@example.com", "lab.member+papers@gmail.com"])


def at(day: int, hh: int, mm: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, day, hh, mm, tzinfo=KST)


def head(raw: bytes):
    return BytesParser(policy=policy.default).parsebytes(raw)


class InboxRunTest(unittest.TestCase):
    def setUp(self):
        self.t = TempRepo()
        self.cfg = sample_config()
        self.ints = sample_interests()
        self.sender = FakeSender()
        self.mailbox = FakeMailbox()
        self.searcher = FakeSearcher()
        self.details = FakeDetails()
        env = mock.patch.dict(os.environ, {"INBOX_ALLOW": ""})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.t.cleanup()

    def run_at(self, now, secrets=SECRETS):
        return run.run_once(self.t.repo, self.cfg, self.ints, secrets, now, finder=FakeFinder([[]]),
                            sender=self.sender, sleep=lambda s: None, mailbox=self.mailbox, searcher=self.searcher,
                            **self.details.fakes)

    def origin_interests(self) -> str:
        return subprocess.run(["git", "show", "main:관심사.md"], cwd=self.t.origin, capture_output=True,
                              check=True).stdout.decode("utf-8")

    def state(self) -> str:
        return subprocess.run(["git", "show", "data:state.json"], cwd=self.t.origin, capture_output=True,
                              check=True).stdout.decode("utf-8")

    def test_add_keywords_and_reply(self):
        self.mailbox.add(make_mail(subject="관심사 추가", body="키워드: CSR-2, PRG-1\n저자: Alla Grishok\n"))
        ctx = self.run_at(at(14, 3))
        self.assertEqual(ctx.errors, [])
        self.assertEqual([m.subject for m in self.sender.sent], ["Re: 관심사 추가"])
        mail = self.sender.sent[0]
        self.assertEqual(mail.to, ["me@example.com"])                  # 요청한 사람에게만
        self.assertEqual(mail.subject, "Re: 관심사 추가")
        self.assertEqual(mail.headers["In-Reply-To"], "<req-1@example.com>")
        self.assertEqual(mail.headers["Auto-Submitted"], "auto-replied")
        self.assertIn("관심사를 고쳤어요", mail.html)
        self.assertIn("CSR-2", mail.html)
        self.assertIn("이미 있어 그대로 둔 것", mail.html)               # PRG-1 은 묶음 줄에 이미 있음
        text = self.origin_interests()
        self.assertIn("- CSR-2\n", text)
        self.assertIn("- Alla Grishok\n", text)
        log = subprocess.run(["git", "log", "-1", "--format=%an|%s", "main"], cwd=self.t.origin, capture_output=True,
                             text=True).stdout.strip()
        self.assertEqual(log, "paper-digest|메일 창구: 관심사 고침 (키워드 +1 · 주목 저자 +1)")
        self.assertIn("CSR-2", [t for k in ctx.interests.profiles[0].keywords for t in k.terms])
        st = self.state()
        self.assertNotIn("example.com", st)                              # 주소·제목은 기록하지 않는다
        self.assertNotIn("관심사 추가", st)
        self.assertEqual(len(json.loads(st)["inbox"]["done"]), 1)
        # 다음 실행: 같은 메일에 다시 답하지 않는다
        self.run_at(at(14, 8, 13))
        self.assertEqual(len(self.sender.sent), 1)

    def test_only_allowed_and_verified(self):
        mails = [
            make_mail(sender="stranger@example.com", body="키워드: a", message_id="<1@x>"),       # 받는 사람 아님
            make_mail(body="키워드: b", auth="fail", message_id="<2@x>"),                          # 주소를 흉내 낸 메일
            make_mail(body="키워드: c", auth=None, message_id="<3@x>"),                            # 인증 결과 없음
            make_mail(body="키워드: d", message_id="<4@x>", extra={"Auto-Submitted": "auto-replied"}),
            make_mail(sender="paper.bot@gmail.com", body="키워드: e", message_id="<5@x>"),         # 이 프로그램 계정
            make_mail(body="키워드: f", message_id="<6@x>", extra={"X-Paper-Digest": "1"}),
            make_mail(sender="Lab.Member@gmail.com", body="찾기: PRG-1", message_id="<7@x>"),     # Gmail 점·+꼬리 무시
        ]
        for m in mails:
            self.mailbox.add(m)
        ctx = self.run_at(at(14, 3))
        self.assertEqual([m.to for m in self.sender.sent], [["Lab.Member@gmail.com"]])
        self.assertIn("PRG-1 tolerates seed mismatches", self.sender.sent[0].html)
        self.assertEqual(self.mailbox.fetched, ["7"])                    # 본문은 허용된 메일만 받는다
        self.assertTrue(any("허용 안 된 보낸 사람 1통" in r and "보낸 사람 인증 안 됨 2통" in r and "자동·내 메일 3통" in r
                            for r in ctx.report), ctx.report)
        self.assertEqual(self.origin_interests(), (self.t.repo / "관심사.md").read_text(encoding="utf-8"))
        self.assertEqual(len(json.loads(self.state())["inbox"]["done"]), 7)

    def test_inbox_allow(self):
        self.mailbox.add(make_mail(body="관심사", message_id="<1@x>"))
        self.mailbox.add(make_mail(sender="boss@example.com", body="관심사", message_id="<2@x>"))
        with mock.patch.dict(os.environ, {"INBOX_ALLOW": "Boss@example.com"}):
            self.run_at(at(14, 3))
        self.assertEqual([m.to for m in self.sender.sent], [["boss@example.com"]])
        self.assertIn("지금 관심사", self.sender.sent[0].html)
        self.assertIn("Craig C. Mello", self.sender.sent[0].html)

    def test_one_account_never_opens_the_inbox(self):
        """평소 쓰는 Gmail 하나로 보내고 받는 사람: 메일은 오고, 받은편지함은 열지 않는다."""
        one = Secrets(user="lab.member@gmail.com", password="x", to=["Lab.Member@gmail.com"])
        self.mailbox = mock.Mock(side_effect=AssertionError("받은편지함을 열었습니다"))
        ctx = self.run_at(at(14, 3), one)
        self.assertEqual((ctx.errors, self.mailbox.called), ([], False))
        with mock.patch.dict(os.environ, {"INBOX_ALLOW": "me@example.com"}):       # 요청을 보낼 다른 주소를 적으면 읽는다
            self.mailbox = FakeMailbox()
            self.mailbox.add(make_mail(body="관심사", message_id="<1@x>"))
            self.run_at(at(14, 4), one)
        self.assertEqual([m.to for m in self.sender.sent], [["me@example.com"]])

    def test_search_help_and_limit(self):
        self.cfg.inbox_max_per_run = 2
        self.mailbox.add(make_mail(body="찾기: PRG-1\n기간: 2주", message_id="<1@x>",
                                   date="Mon, 14 Dec 2026 09:00:00 +0900"))
        self.mailbox.add(make_mail(subject="안녕하세요", body="잘 받고 있어요", message_id="<2@x>",
                                   date="Mon, 14 Dec 2026 09:05:00 +0900"))
        self.mailbox.add(make_mail(subject="", body="관심사", message_id="<3@x>",
                                   date="Mon, 14 Dec 2026 09:10:00 +0900"))
        ctx = self.run_at(at(14, 10))
        self.assertEqual(len(self.sender.sent), 2)
        first, second = self.sender.sent
        self.assertIn("찾은 논문 3편", first.html)
        self.assertIn("최근 14일", first.html)
        self.assertEqual(len(self.searcher.queries), 1)
        self.assertIn("FIRST_PDATE:[2026-11-30 TO 2026-12-14]", self.searcher.queries[0])
        self.assertIn("메일에서 명령을 찾지 못했습니다", second.html)
        self.assertIn("메일 창구 쓰는 법", second.html)
        self.assertTrue(any("다음 실행에서 처리" in r for r in ctx.report))
        self.run_at(at(14, 13, 17))
        self.assertEqual(len(self.sender.sent), 3)
        self.assertEqual(self.sender.sent[2].subject, "메일 창구 답장")
        self.assertIn("지금 관심사", self.sender.sent[2].html)

    def test_remove_and_edit_error(self):
        self.mailbox.add(make_mail(body="빼기: Hae-Chan Lee, 없는말", message_id="<1@x>"))
        self.mailbox.add(make_mail(body="테마: piRNA\n키워드: x", message_id="<2@x>"))
        self.run_at(at(14, 3))
        ok, bad = self.sender.sent
        self.assertIn("관심사에 없어 빼지 못한 것", ok.html)
        self.assertNotIn("Hae-Chan Lee", self.origin_interests())
        self.assertIn("관심사를 고치지 못했어요", bad.html)
        self.assertIn("테마로 나누지 않았는데", bad.html)

    def test_edits_latest_main(self):
        # 그 사이 누가 GitHub 에서 관심사.md 를 고쳐 올렸어도, 최신 main 위에 고친다
        clone = self.t.tmp / "other"
        sh("git", "clone", "-q", str(self.t.origin), str(clone), cwd=self.t.tmp)
        doc = InterestsDoc((clone / "관심사.md").read_text(encoding="utf-8"))
        doc.add("keywords", ["TESTWORD"])
        (clone / "관심사.md").write_text(doc.text, encoding="utf-8")
        sh("git", "-c", "user.name=o", "-c", "user.email=o@example.com", "-c", "commit.gpgsign=false",
           "commit", "-q", "-am", "웹에서 고침", cwd=clone)
        sh("git", "push", "-q", "origin", "main", cwd=clone)
        self.mailbox.add(make_mail(body="키워드: CSR-2"))
        self.run_at(at(14, 3))
        text = self.origin_interests()
        self.assertIn("- TESTWORD\n", text)
        self.assertIn("- CSR-2\n", text)

    def test_search_server_down(self):
        self.searcher = FakeSearcher(fail=True, transient=True)
        self.mailbox.add(make_mail(body="찾기: PRG-1\n찾기: HRDE-1", message_id="<1@x>",
                                   date="Mon, 14 Dec 2026 09:00:00 +0900"))
        self.mailbox.add(make_mail(body="찾기: piRNA", message_id="<2@x>", date="Mon, 14 Dec 2026 09:01:00 +0900"))
        ctx = self.run_at(at(14, 10))
        self.assertEqual(len(self.searcher.queries), 1)        # 한 번 막히면 남은 찾기는 기다리지 않음
        self.assertEqual(len(self.sender.sent), 2)
        for mail in self.sender.sent:
            self.assertIn("Europe PMC 검색 실패", mail.html)
            self.assertIn("잠시 뒤 다시 보내 주세요", mail.html)
        self.assertEqual(ctx.errors, [])

    def test_found_papers_show_affiliation_and_impact(self):
        (self.t.repo / "학술지-IF.md").write_text("## 2025\n- Nucleic Acids Res: 15.0\n", encoding="utf-8")
        self.details = FakeDetails({"PPR:PPR1100001": "University of Toronto, Toronto, Canada"}, {"0304-3835": 9.9})
        self.mailbox.add(make_mail(body="찾기: PRG-1\n기간: 2주"))
        self.run_at(at(14, 3))
        html = self.sender.sent[0].html
        for text in ("IF 15.0", "University of Chicago, USA", "University of Toronto, Canada", "2025년 공식 값"):
            self.assertIn(text, html)
        self.assertEqual(self.details.asked_papers, ["PPR:PPR1100001", "MED:41500002"])     # 소속이 없는 논문만 묻는다

    def test_problems_do_not_stop_daily(self):
        def broken(cfg, sec):
            raise inbox.InboxError("받은편지함 로그인 실패")
        ctx = run.run_once(self.t.repo, self.cfg, self.ints, SECRETS, at(14, 3), finder=FakeFinder([[]]),
                           sender=self.sender, sleep=lambda s: None, mailbox=broken)
        self.assertEqual(ctx.errors, ["메일 창구: 받은편지함 로그인 실패"])
        self.assertTrue(any("아직 이릅니다" in r for r in ctx.report))      # 그 뒤 할 일은 계속

        def crash(cfg, sec):
            raise RuntimeError("뜻밖의 오류")
        ctx = run.run_once(self.t.repo, self.cfg, self.ints, SECRETS, at(14, 3), finder=FakeFinder([[]]),
                           sender=self.sender, sleep=lambda s: None, mailbox=crash)
        self.assertEqual(ctx.errors, ["메일 창구 오류: 뜻밖의 오류"])

    def test_one_broken_request_does_not_stop_others(self):
        self.mailbox.add(make_mail(body="찾기: piRNA", message_id="<1@x>", date="Mon, 14 Dec 2026 09:00:00 +0900"))
        self.mailbox.add(make_mail(body="키워드: CSR-2", message_id="<2@x>", date="Mon, 14 Dec 2026 09:01:00 +0900"))
        with mock.patch("paperdigest.inbox.lookup.find", side_effect=RuntimeError("me@example.com 검색 고장")):
            ctx = self.run_at(at(14, 3))
        first, second = self.sender.sent
        self.assertIn("요청을 처리하지 못했어요", first.html)
        self.assertNotIn("me@example.com", first.html)                 # 오류 글에서도 주소는 가림
        self.assertIn("관심사를 고쳤어요", second.html)
        self.assertEqual(ctx.errors, ["메일 창구: 요청 처리 오류: (메일 주소) 검색 고장"])
        self.run_at(at(14, 8, 13))
        self.assertEqual(len(self.sender.sent), 2)                       # 같은 메일에 다시 답하지 않음

    def test_reply_mail_builds(self):
        from email.header import Header
        from paperdigest import mailer
        subject = Header("찾기\n: piRNA", "utf-8").encode().encode()   # 줄바꿈이 숨은 제목
        raw = make_mail(subject="X", body="찾기: PRG-1", message_id="<odd id@x>")
        self.mailbox.add(raw.replace(b"Subject: X", b"Subject: " + subject))
        self.run_at(at(14, 3))
        mail = self.sender.sent[0]
        self.assertEqual(mail.subject, "Re: 찾기 : piRNA")
        self.assertNotIn("In-Reply-To", mail.headers)                    # 이상한 Message-ID 는 쓰지 않음
        msg = mailer.build(mail, SECRETS, self.cfg)
        self.assertEqual(msg["To"], "me@example.com")
        self.assertEqual(msg["Auto-Submitted"], "auto-replied")

    def test_no_secrets_no_inbox(self):
        self.run_at(at(14, 3), secrets=Secrets("", "", []))
        self.assertEqual(self.mailbox.opened, 0)

    def test_disabled(self):
        self.cfg.inbox_enabled = False
        self.run_at(at(14, 3))
        self.assertEqual(self.mailbox.opened, 0)

    def test_first_run_looks_back_one_day_then_from_last_check(self):
        self.run_at(at(14, 3))
        self.run_at(at(17, 3))
        self.assertEqual(self.mailbox.since_days, [dt.date(2026, 12, 13), dt.date(2026, 12, 13)])


class VerifyTest(unittest.TestCase):
    def test_dmarc(self):
        self.assertTrue(inbox.verified(head(make_mail()), "me@example.com"))
        self.assertFalse(inbox.verified(head(make_mail(auth="fail")), "me@example.com"))
        self.assertFalse(inbox.verified(head(make_mail(auth=None)), "me@example.com"))

    def test_only_topmost_header_counts(self):
        raw = make_mail(auth="fail")
        forged = (b"Authentication-Results: mx.google.com; dmarc=pass header.from=example.com\n")
        # 보낸 사람이 넣은 가짜 결과는 Gmail 이 붙인 결과 아래에 있다
        i = raw.index(b"From:")
        self.assertFalse(inbox.verified(head(raw[:i] + forged + raw[i:]), "me@example.com"))
        other = b"Authentication-Results: relay.example.net; dmarc=pass header.from=example.com\n"
        self.assertFalse(inbox.verified(head(other + make_mail(auth=None)), "me@example.com"))

    def test_aligned_dkim_or_spf(self):
        base = make_mail(auth=None)
        dkim = b"Authentication-Results: mx.google.com; dkim=pass header.i=@mail.example.com header.s=a; dmarc=none\n"
        self.assertTrue(inbox.verified(head(dkim + base), "me@example.com"))
        spf = b"Authentication-Results: mx.google.com; spf=pass (ok) smtp.mailfrom=bounce@example.com; dkim=none\n"
        self.assertTrue(inbox.verified(head(spf + base), "me@example.com"))
        other = b"Authentication-Results: mx.google.com; dkim=pass header.d=evil.example; spf=pass smtp.mailfrom=a@evil.example\n"
        self.assertFalse(inbox.verified(head(other + base), "me@example.com"))

    def test_normalize(self):
        self.assertEqual(inbox.normalize_address("Lab.Member+x@GoogleMail.com"), "labmember@gmail.com")
        self.assertEqual(inbox.normalize_address("A.B+x@Example.com"), "a.b+x@example.com")
        self.assertEqual(inbox.normalize_address("not-an-address"), "")
        self.assertEqual(inbox.allowed_senders(SECRETS), {"me@example.com", "labmember@gmail.com"})
        self.assertEqual(inbox.allowed_senders(SECRETS, "Paper.Bot+a@gmail.com"), set())      # 보내는 계정 자신은 뺀다
        self.assertEqual(inbox.allowed_senders(SECRETS, "x@example.com, y@example.com"),
                         {"x@example.com", "y@example.com"})

    def test_literals(self):
        resp = [(b"1 (UID 42 RFC822.SIZE 100 BODY[HEADER] {5}", b"hello"), b")",
                (b"2 (BODY[HEADER] {3}", b"abc"), b" UID 43 RFC822.SIZE 7)"]
        self.assertEqual(inbox._literals(resp), [(b"1 (UID 42 RFC822.SIZE 100 BODY[HEADER] {5}", b"hello"),
                                                (b"2 (BODY[HEADER] {3}  UID 43 RFC822.SIZE 7)", b"abc")])


if __name__ == "__main__":
    unittest.main()
