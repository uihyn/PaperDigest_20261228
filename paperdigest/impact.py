"""학술지 IF(impact factor): 공식 값은 학술지-IF.md 의 표에서, 표에 없는 학술지는 OpenAlex 로 어림한다.

  - 공식 IF(Journal Impact Factor)는 Clarivate 가 해마다 6월에 내는 유료 자료라 프로그램이 받아 올 수 없다.
    출판사 누리집 등에서 확인한 값을 학술지-IF.md 에 적어 두고 쓴다 (학술지 이름은 메일에 보이는 PubMed 약어).
  - 추정 IF 는 OpenAlex(누구나 쓰는 무료 공개 자료)의 인용 수와 PubMed 의 논문 수로 IF 와 같은 셈을 해 본 값이다 (approximate).
    알아낸 값은 data 갈래의 journals.json 에 적어 둔다.
  - 프리프린트에는 IF 가 없다.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from pathlib import Path
from typing import Callable, Iterable

from . import europepmc
from .europepmc import SourceError
from .models import Impact, Paper

log = logging.getLogger(__name__)

TABLE_FILE = "학술지-IF.md"
OPENALEX_API = "https://api.openalex.org/sources"
KEEP_DAYS = 90          # 적어 둔 추정치를 이만큼 쓰고 다시 묻는다
RETRY_DAYS = 30         # OpenAlex 에 없던 학술지는 이만큼 지나 다시 묻는다
WIDER = 1.3             # OpenAlex 는 공식 IF 의 바탕인 Web of Science 보다 인용을 넓게 세어 이만큼 높게 나온다
USUAL = 1.15            # 보통 학술지에서 OpenAlex 의 글 수 ÷ PubMed 의 논문·리뷰 수
PARTIAL = 8             # 그 비가 이보다 크면 PubMed 에 일부만 실리는 학술지로 보고 USUAL 로 친다
_ROW = re.compile(r"[-*]\s+(.+?)\s*[:：]\s*(\d+(?:\.\d+)?|없음)")


def journal_key(name: str) -> str:
    """대소문자·문장부호가 달라도 같은 이름으로: 'G3 (Bethesda)' → 'g3 bethesda'."""
    return " ".join(re.findall(r"\w+", name.lower()))


def read_table(text: str) -> dict[str, Impact]:
    """'## 2025' 아래의 '- Genes Dev: 7.4' 줄들. 여러 해에 있는 학술지는 가장 새 값."""
    year, out = 0, {}
    for line in map(str.strip, text.splitlines()):
        if head := re.match(r"#+\s*(20\d\d)\b", line):      # 연도가 없는 제목('### 출판사 …')은 그 해의 묶음 이름
            year = int(head.group(1))
        elif year and (row := _ROW.match(line)):
            key = journal_key(row.group(1))
            if key not in out or out[key].year < year:
                out[key] = Impact(row.group(2), year)
    return out


def outdated(year: int, today: dt.date) -> bool:
    """작년 IF 가 이미 나왔는데(해마다 6월) 쓰는 값은 그 전 해(year)의 것인지."""
    return bool(year) and today.month >= 7 and year < today.year - 1


def _openalex(issn: list[str]) -> dict | None:
    """OpenAlex 의 학술지 자료. 없는 학술지면 None."""
    for number in issn:
        try:
            raw = europepmc.http(f"{OPENALEX_API}/issn:{number}?select=summary_stats,counts_by_year", timeout=20, tries=2)
            return json.loads(raw)
        except SourceError as e:
            if e.status != 404:
                raise
        except ValueError:
            raise SourceError("OpenAlex 응답을 읽지 못했습니다", transient=True) from None
    return None


def approximate(issn: list[str]) -> float | None:
    """학술지의 IF 를 어림한다. 없는 학술지면 None, 서버 사정으로 못 물었으면 SourceError.

    IF 는 지난해에 받은 인용을 그 앞 두 해에 낸 논문·리뷰 수로 나눈 값이다. OpenAlex 의 2년 평균 인용 수는 학회 초록·사설·뉴스까지
    세어 나누므로 (초록집을 함께 내는 Hum Reprod 는 1.7, 공식 IF 는 6.8), 그 대신 PubMed 에 실린 논문·리뷰 수로 나누고 WIDER 만큼
    줄인다. 공식 IF(2025년)를 아는 60종과 견주니 절반은 7%, 열에 아홉은 25% 안에서 맞았고 두 배 넘게 틀린 곳은 없었다."""
    source = _openalex(issn)
    if source is None:
        return None
    last = dt.date.today().year - 2          # 2026년에는 2023~2024년에 낸 글이 2025년에 받은 인용
    try:
        mean = float(source["summary_stats"]["2yr_mean_citedness"] or 0)
        works = sum(y["works_count"] for y in source["counts_by_year"] if last - 1 <= y["year"] <= last)
    except (KeyError, TypeError, ValueError):
        raise SourceError("OpenAlex 응답을 읽지 못했습니다", transient=True) from None
    if not mean:
        return None
    journal = " OR ".join(f'ISSN:"{number}"' for number in dict.fromkeys(issn))
    articles = europepmc.count(f"({journal}) AND SRC:MED AND PUB_YEAR:[{last - 1} TO {last}] "
                               'AND PUB_TYPE:"Journal Article" AND HAS_ABSTRACT:Y')
    ratio = works / articles if works < articles * PARTIAL else USUAL
    return round(mean * max(1, ratio) / WIDER, 2)


class Journals:
    """학술지 이름 → IF. 공식 표를 먼저 보고, 없으면 적어 둔 추정치."""

    def __init__(self, repo: Path, estimates: dict[str, dict], today: dt.date):
        path = repo / TABLE_FILE
        self.official = read_table(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.estimates = estimates      # {'Genes Dev': {"if": 6.2, "at": "2026-12-26"}}. 못 찾은 학술지는 "if" 없이
        self.today = today

    @property
    def year(self) -> int:
        """표에 있는 공식 IF 가운데 가장 새 해 (표가 비었으면 0)."""
        return max((i.year for i in self.official.values()), default=0)

    def impact(self, p: Paper) -> Impact | None:
        if p.preprint:
            return None
        value = self.estimates.get(p.journal, {}).get("if")
        return self.official.get(journal_key(p.journal)) or (Impact(f"{value:.1f}") if value else None)

    def label(self, papers: Iterable[Paper]) -> None:
        for p in papers:
            p.impact = self.impact(p)

    def _wanted(self, p: Paper) -> bool:
        if p.preprint or not p.issn or journal_key(p.journal) in self.official:
            return False
        known = self.estimates.get(p.journal)
        if not known:
            return True
        days = KEEP_DAYS if known.get("if") else RETRY_DAYS
        return known.get("at", "") <= (self.today - dt.timedelta(days=days)).isoformat()

    def estimate(self, papers: Iterable[Paper], ask: Callable[[list[str]], float | None],
                 stop: Callable[[], bool] = lambda: False) -> int:
        """표에 없는 학술지의 추정치를 물어 적어 둔다. → 새로 알아낸 학술지 수. 서버가 안 되면 나머지는 다음 실행에서."""
        new = 0
        for p in papers:
            if stop():
                break
            if not self._wanted(p):
                continue
            try:
                value = ask(p.issn)
            except SourceError as e:
                log.info("  학술지 IF 추정: %s", e)
                break
            self.estimates[p.journal] = {"at": self.today.isoformat()} | ({"if": value} if value else {})
            new += bool(value)
        return new
