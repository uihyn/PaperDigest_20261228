"""실행 기록. 저장소의 'data' 갈래(branch)에 두어 main 에는 프로그램과 관심사만 남게 한다.

.data/                              main 작업 폴더 안에 붙이는 data 갈래 (.gitignore 에 있음)
  README.md
  state.json                        언제 무엇을 모았고 보냈는지
  papers/2026-12.jsonl              모은 논문 (한 줄에 한 편), 모은 달마다 한 파일
  journals.json                     학술지마다 찾아 둔 IF 추정치 (공식 값은 main 의 학술지-IF.md)
  fulltext/MED_41234567.txt         Claude 가 읽을 논문의 전문 (구할 수 있을 때만)
  reviews/weekly-2026-12-21.json    Claude 예약 작업이 쓴 평가·요약 (매일 메일은 daily-2026-12-16.json)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Iterable

from .models import Paper, normalize_title  # noqa: F401  (run 이 여기서 가져다 씀)

log = logging.getLogger(__name__)

DATA_BRANCH = "data"
DATA_DIR = ".data"
STATE_VERSION = 1
KEEP_DAYS = 400

DATA_README = """# 실행 기록 (data 갈래)

이 갈래(branch)는 paper-digest 프로그램이 스스로 쓰는 기록입니다. 고치지 마세요.
프로그램과 `관심사.md` 는 main 갈래에 있습니다.

- `state.json`: 언제 논문을 모았고 어떤 메일을 보냈는지
- `papers/`: 모은 논문 (달마다 한 파일)
- `journals.json`: 학술지의 IF 추정치 (OpenAlex)
- `fulltext/`: 꼭 볼 논문 후보의 전문 (Claude 가 요약할 때 읽음)
- `reviews/`: Claude 예약 작업이 쓴 평가·요약
"""


class StoreError(RuntimeError):
    pass


def git(*args: str, cwd: Path, check: bool = True, quiet: bool = False) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=cwd, text=True, capture_output=True)
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        raise StoreError(f"git {' '.join(args[:3])} 실패: {msg}")
    if proc.returncode != 0 and not quiet:
        log.debug("git %s: %s", " ".join(args), proc.stderr.strip())
    return proc


def remote_branch_exists(repo: Path, branch: str = DATA_BRANCH) -> bool:
    proc = git("ls-remote", "--heads", "origin", branch, cwd=repo, check=False)
    if proc.returncode != 0:
        raise StoreError(f"원격 저장소에 연결하지 못했습니다: {proc.stderr.strip()}")
    return bool(proc.stdout.strip())


def open_data(repo: Path, create: bool = False, refresh: bool = True) -> Path:
    """data 갈래를 repo/.data 에 붙인다. 없으면 create=True 일 때 새로 만든다."""
    path = repo / DATA_DIR
    if (path / ".git").exists():
        if refresh and remote_branch_exists(repo):
            git("fetch", "-q", "--depth=1", "origin", DATA_BRANCH, cwd=path)
            git("checkout", "-q", "--detach", "-f", "FETCH_HEAD", cwd=path)
        return path
    if remote_branch_exists(repo):
        git("fetch", "-q", "--depth=1", "origin", f"+refs/heads/{DATA_BRANCH}:refs/remotes/origin/{DATA_BRANCH}",
            cwd=repo)
        git("worktree", "add", "-q", "--force", "--detach", str(path), f"origin/{DATA_BRANCH}", cwd=repo)
        return path
    if not create:
        raise StoreError("아직 실행 기록(data 갈래)이 없습니다. 첫 자동 실행이 끝나면 생깁니다.")
    git("worktree", "add", "-q", "--force", "--detach", str(path), "HEAD", cwd=repo)
    git("checkout", "-q", "--orphan", f"paper-digest-data-{int(time.time())}", cwd=path)
    git("rm", "-rfq", "--ignore-unmatch", ".", cwd=path)
    git("clean", "-fdxq", cwd=path)
    (path / "README.md").write_text(DATA_README, encoding="utf-8")
    return path


class Store:
    def __init__(self, root: Path, today: dt.date | None = None):
        self.root = root
        self.today = today or dt.date.today()
        self.state = self._load_state()
        self.journals = self._load_journals()

    # ------------------------------------------------------------------ state

    def _load_journals(self) -> dict[str, dict]:
        path = self.root / "journals.json"
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except json.JSONDecodeError:        # 다시 찾으면 되는 값이라 실행을 멈추지 않는다
            return {}

    def _load_state(self) -> dict:
        path = self.root / "state.json"
        if path.exists():
            try:
                st = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise StoreError(f"state.json 을 읽지 못했습니다: {e}") from None
        else:
            st = {}
        st.setdefault("version", STATE_VERSION)
        st.setdefault("started", self.today.isoformat())
        st.setdefault("collected_through", "")
        for key in ("batches", "daily", "periodic", "fulltext"):
            st.setdefault(key, {})
        st.pop("fulltext_tries", None)      # 2026-12 이전 기록: 두 번 실패하면 다시 묻지 않던 횟수 (이제 하루 단위로 fulltext 에)
        return st

    def save_state(self) -> None:
        cutoff = (self.today - dt.timedelta(days=KEEP_DAYS)).isoformat()
        st = self.state
        st["batches"] = {k: v for k, v in st["batches"].items() if k >= cutoff}
        st["periodic"] = {k: v for k, v in st["periodic"].items() if k.split("-", 1)[-1] >= cutoff}
        for name, data in (("state.json", st), ("journals.json", self.journals)):
            if data:
                (self.root / name).write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                                              encoding="utf-8")

    @property
    def started(self) -> str:
        return self.state.get("started", "")

    def batch(self, day: str) -> dict | None:
        return self.state["batches"].get(day)

    def last_batch_day(self) -> str:
        return max(self.state["batches"], default="")

    # ------------------------------------------------------------------ papers

    def _month_file(self, day: str) -> Path:
        return self.root / "papers" / f"{day[:7]}.jsonl"

    def papers(self, start: dt.date, end: dt.date) -> list[Paper]:
        """모은 날(day)이 start~end 인 논문."""
        out: list[Paper] = []
        lo, hi = start.isoformat(), end.isoformat()
        folder = self.root / "papers"
        if not folder.exists():
            return out
        for f in sorted(folder.glob("*.jsonl")):
            if not (lo[:7] <= f.stem <= hi[:7]):
                continue
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                p = Paper.from_dict(json.loads(line))
                if lo <= p.day <= hi:
                    out.append(p)
        return out

    def add_papers(self, papers: Iterable[Paper]) -> None:
        by_month: dict[Path, list[str]] = {}
        for p in papers:
            by_month.setdefault(self._month_file(p.day), []).append(json.dumps(p.to_dict(), ensure_ascii=False))
        for path, lines in by_month.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")

    def update_papers(self, changes: dict[str, dict]) -> int:
        """이미 적어 둔 논문의 몇 칸만 고친다 ({논문 key: {"pmcid": "PMC…"}}). → 실제로 바뀐 편수."""
        folder = self.root / "papers"
        changed = 0
        for f in sorted(folder.glob("*.jsonl")) if changes and folder.exists() else []:
            lines, touched = [], 0
            for line in f.read_text(encoding="utf-8").split("\n"):
                if not line.strip():
                    continue
                d = json.loads(line)
                new = changes.get(d.get("key", ""))
                if new and any(d.get(k) != v for k, v in new.items()):
                    d.update(new)
                    line = json.dumps(d, ensure_ascii=False)
                    touched += 1
                lines.append(line)
            if touched:
                f.write_text("\n".join(lines) + "\n", encoding="utf-8")
                changed += touched
        return changed

    def recent(self, days: int) -> list[Paper]:
        return self.papers(self.today - dt.timedelta(days=days), self.today + dt.timedelta(days=1))

    # ------------------------------------------------------------------ reviews

    def review_path(self, period_id: str) -> Path:
        return self.root / "reviews" / f"{period_id}.json"

    def review(self, period_id: str) -> dict | None:
        path = self.review_path(period_id)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None

    def save_review(self, period_id: str, data: dict) -> None:
        path = self.review_path(period_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def reviews(self) -> list[tuple[str, dict]]:
        folder = self.root / "reviews"
        out = []
        for f in sorted(folder.glob("*.json")) if folder.exists() else []:
            try:
                out.append((f.stem, json.loads(f.read_text(encoding="utf-8"))))
            except json.JSONDecodeError:
                continue
        return out

    # ------------------------------------------------------------------ fulltext

    def fulltext_path(self, key: str) -> Path:
        return self.root / "fulltext" / (re.sub(r"[^A-Za-z0-9._-]+", "_", key) + ".txt")

    def has_fulltext(self, key: str) -> bool:
        return self.fulltext_path(key).exists()

    def fulltext(self, key: str) -> str:
        path = self.fulltext_path(key)
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def save_fulltext(self, key: str, text: str) -> None:
        path = self.fulltext_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    # ------------------------------------------------------------------ git

    def commit(self, message: str, push: bool = True) -> bool:
        """바뀐 기록을 커밋해 data 갈래로 올린다. 바뀐 것이 없으면 False."""
        self.save_state()
        git("add", "-A", cwd=self.root)
        if git("diff", "--cached", "--quiet", cwd=self.root, check=False, quiet=True).returncode == 0:
            return False
        git("-c", "user.name=paper-digest", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-q", "-m", message, cwd=self.root)
        if not push:
            return True
        last = ""
        for attempt in range(1, 4):
            proc = git("push", "-q", "origin", f"HEAD:refs/heads/{DATA_BRANCH}", cwd=self.root, check=False)
            if proc.returncode == 0:
                return True
            last = proc.stderr.strip()
            time.sleep(5 * attempt)
        raise StoreError(f"기록을 올리지 못했습니다: {last}")
