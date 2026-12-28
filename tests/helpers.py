"""시험 도우미: 임시 git 저장소(+원격), 가짜 검색·메일."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from paperdigest import config, europepmc, interests



def _no_network(*args, **kwargs):
    raise AssertionError("시험이 네트워크에 연결하려고 했습니다 (가짜를 넣으세요)")


urllib.request.urlopen = _no_network
ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
INTERESTS = FIXTURES / "관심사.md"          # 시험용 관심사. 저장소 주인이 고치는 관심사.md·config.toml 에는 기대지 않는다
KST = dt.timezone(dt.timedelta(hours=9))


def sample_records() -> list[dict]:
    return json.loads((FIXTURES / "epmc_search.json").read_text(encoding="utf-8"))["resultList"]["result"]


def sample_papers():
    return [p for p in (europepmc.parse_record(r) for r in sample_records()) if p]


def sample_interests():
    return interests.load(INTERESTS)


def sample_config():
    return config.Config()


def sh(*args, cwd):
    subprocess.run(list(args), cwd=cwd, check=True, capture_output=True, text=True)


class TempRepo:
    """main 갈래에 프로그램 파일이 있는 작업 저장소 + 원격(bare)."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pd-test-"))
        self.origin = self.tmp / "origin.git"
        self.repo = self.tmp / "work"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.tmp)
        sh("git", "init", "-q", "-b", "main", str(self.repo), cwd=self.tmp)
        shutil.copy(INTERESTS, self.repo / "관심사.md")
        shutil.copy(ROOT / ".gitignore", self.repo / ".gitignore")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "commit.gpgsign", "false")
        self.git("remote", "add", "origin", str(self.origin))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.git("push", "-q", "origin", "main")

    def git(self, *args):
        return subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout

    def push_review(self, branch: str, period_id: str, data: dict, extra: dict | None = None):
        """claude/ 갈래에 review 파일을 올린 것처럼 만든다."""
        clone = self.tmp / f"clone-{branch.replace('/', '-')}"
        sh("git", "clone", "-q", str(self.origin), str(clone), cwd=self.tmp)
        sh("git", "checkout", "-q", "-b", branch, cwd=clone)
        (clone / "review").mkdir(exist_ok=True)
        (clone / "review" / f"{period_id}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        for name, text in (extra or {}).items():
            (clone / name).write_text(text, encoding="utf-8")
        sh("git", "-c", "user.name=c", "-c", "user.email=c@example.com", "-c", "commit.gpgsign=false",
           "add", "-A", cwd=clone)
        sh("git", "-c", "user.name=c", "-c", "user.email=c@example.com", "-c", "commit.gpgsign=false",
           "commit", "-q", "-m", "review", cwd=clone)
        sh("git", "push", "-q", "origin", branch, cwd=clone)

    def remote_branches(self) -> list[str]:
        out = subprocess.run(["git", "branch", "--list"], cwd=self.origin, capture_output=True, text=True).stdout
        return [b.strip(" *") for b in out.splitlines() if b.strip()]

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class FakeFinder:
    """europepmc.find 대신: 부를 때마다 정해 둔 논문을 돌려준다."""

    def __init__(self, batches: list[list[dict]] | None = None):
        self.batches = list(batches or [sample_records()])
        self.calls = []

    def __call__(self, profiles, start, end, preprints=True, min_year=0):
        self.calls.append((start, end))
        recs = self.batches.pop(0) if self.batches else []
        papers = [p for p in (europepmc.parse_record(r, min_year=min_year) for r in recs) if p]
        return papers, len(recs)


class FakeDetails:
    """Crossref(저자 소속)와 OpenAlex(IF 추정치) 대신: 정해 둔 값을 주고 무엇을 물었는지 적어 둔다.
    affiliations 는 details.fill_affiliations 자리에, approximate 는 impact.approximate 자리에 넣는다."""

    def __init__(self, places: dict[str, str] | None = None, scores: dict[str, float] | None = None):
        self.places = places or {}          # {논문 key: 저자 모두의 소속 글}
        self.scores = scores or {}          # {ISSN: 값}
        self.asked_papers: list[str] = []
        self.asked_journals: list[str] = []

    @property
    def fakes(self) -> dict:
        return {"affiliations": self.affiliations, "approximate": self.approximate}

    def affiliations(self, papers, stop=lambda: False):
        for p in papers:
            if p.affiliations:
                continue
            self.asked_papers.append(p.key)
            if p.key in self.places:
                p.affiliations = [self.places[p.key]]
                for a in p.authors:
                    a.places = [0]
        return list(papers)

    def approximate(self, issn):
        self.asked_journals.append(issn[0])
        return self.scores.get(issn[0])


class FakeSender:
    def __init__(self):
        self.sent = []

    def __call__(self, mail, secrets, cfg):
        self.sent.append(mail)


def make_mail(sender: str = "me@example.com", subject: str = "요청", body: str = "", auth: str | None = "pass",
              message_id: str = "<req-1@example.com>", date: str = "Mon, 14 Dec 2026 09:00:00 +0900",
              extra: dict | None = None, html: str | None = None) -> bytes:
    """받은편지함에 들어온 요청 메일. auth: 'pass' 면 Gmail 이 DMARC 통과로 적은 것, 'fail' 이면 흉내 낸 메일, None 이면 인증 결과 없음."""
    from email.message import EmailMessage
    msg = EmailMessage()
    domain = sender.rsplit("@", 1)[-1]
    if auth == "pass":
        msg["Authentication-Results"] = (f"mx.google.com; dkim=pass header.i=@{domain} header.s=s1 header.b=abc; "
                                         f"spf=pass (google.com: domain of {sender} designates 1.2.3.4 as permitted "
                                         f"sender) smtp.mailfrom={sender}; dmarc=pass (p=NONE sp=NONE dis=NONE) "
                                         f"header.from={domain}")
    elif auth == "fail":
        msg["Authentication-Results"] = (f"mx.google.com; dkim=none; spf=softfail smtp.mailfrom=x@evil.example; "
                                         f"dmarc=fail (p=NONE) header.from={domain}")
    msg["From"] = f"보낸 사람 <{sender}>"
    msg["To"] = "sender@example.com"
    msg["Subject"] = subject
    msg["Date"] = date
    msg["Message-ID"] = message_id
    for k, v in (extra or {}).items():
        msg[k] = v
    msg.set_content(body)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    return bytes(msg)


class FakeMailbox:
    """inbox.open_mailbox 대신: 정해 둔 메일을 돌려준다. 부를 때마다 같은 메일함을 쓰도록 factory 로 쓴다."""

    def __init__(self, mails: list[bytes] | None = None):
        self.mails = list(mails or [])
        self.opened = 0
        self.fetched: list[str] = []
        self.since_days = []

    def add(self, raw: bytes) -> None:
        self.mails.append(raw)

    def __call__(self, cfg, secrets):
        self.opened += 1
        return self

    def since(self, day):
        self.since_days.append(day)
        out = []
        for i, raw in enumerate(self.mails, 1):
            head = raw.split(b"\n\n", 1)[0] + b"\n\n"
            out.append((str(i), len(raw), head))
        return out

    def fetch(self, uid):
        self.fetched.append(uid)
        return self.mails[int(uid) - 1]

    def close(self):
        pass


class FakeSearcher:
    """europepmc.search 대신: 받은 검색식을 적어 두고 정해 둔 결과를 돌려준다."""

    def __init__(self, records: list[dict] | None = None, fail: bool = False, transient: bool = False):
        self.records = sample_records() if records is None else records
        self.queries: list[str] = []
        self.fail = fail
        self.transient = transient      # True 면 503 같은 일시 오류로 실패

    def __call__(self, query, limit=5000):
        self.queries.append(query)
        if self.fail:
            raise europepmc.SourceError("시험용 실패", transient=self.transient)
        return list(self.records), len(self.records)
