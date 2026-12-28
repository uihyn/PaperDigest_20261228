"""메일 창구의 '찾기': 관심사는 그대로 두고 Europe PMC 에서 바로 찾아 답장으로 보낸다.

  찾기: piRNA, aging            → 두 말이 모두 제목·초록에 있는 최근 논문 (기간: 기본 30일)
  찾기: piRNAs silence transposons through imperfect pairing
                                → 네 낱말 이상인 덩어리는 '문장': 그 낱말 가운데 몇 개라도 있는 논문을 찾아
                                  그 문장과 가까운 순으로 보여 줌 (가설·주장으로 찾기)
  찾기: AUTH:"Mello CC"         → Europe PMC 검색식처럼 쓰면 그대로

찾은 논문은 찾은 말·주목 저자·글의 비슷한 정도(문장이 있으면 그 문장, 없으면 연구 요약)로 점수를 매겨 가까운 순으로 보여 준다.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable

from . import europepmc
from .interests import Profile, TermLine
from .mailcmd import SENTENCE_WORDS, is_query
from .match import SIMILARITY_FULL, W_SIMILARITY, Matcher, tokens
from .models import Paper, ThemeMatch

LIMIT = 300            # 검색 하나에서 살펴볼 논문 수 (Europe PMC 관련도 순 상위)
SHOW = 15              # 답장에 보여 줄 편수
SENTENCE_TERMS = 10    # 문장에서 검색에 쓸 낱말 수


@dataclass
class Found:
    terms: list[str]
    days: int
    query: str
    total: int = 0
    papers: list[Paper] = field(default_factory=list)    # 가까운 순
    problem: str = ""
    scoring: Profile | None = None                       # 점수 매긴 관심사 (메일 카드의 주목 저자 표시에 씀)
    interests: Profile | None = None                     # 내 관심사 그대로 (메일 카드에서 내 키워드를 굵게 보일 때 씀)

    @property
    def url(self) -> str:
        return "https://europepmc.org/search?query=" + urllib.parse.quote(self.query)

    @property
    def sentences(self) -> list[str]:
        return [t for t in self.terms if is_sentence(t)]


def is_sentence(term: str) -> bool:
    return not is_query(term) and len(term.split()) >= SENTENCE_WORDS and bool(content_words(term))


def content_words(sentence: str) -> list[str]:
    """문장에서 검색에 쓸 낱말 (흔한 말을 빼고 앞에서부터, 겹치지 않게)."""
    return list(dict.fromkeys(tokens(sentence)))[:SENTENCE_TERMS]


def build_query(terms: list[str], start: dt.date, end: dt.date, preprints: bool = True) -> str:
    if len(terms) == 1 and is_query(terms[0]):
        core = f"({terms[0]})"
    else:
        parts = []
        for t in terms:
            if is_sentence(t):
                parts.append(europepmc.any_of(content_words(t)))
            else:
                parts.append(f"({europepmc.text_clause(t)})")
        core = " AND ".join(parts)
    src = "(SRC:MED OR SRC:PPR)" if preprints else "SRC:MED"
    return f"{core} AND {src} AND FIRST_PDATE:[{start.isoformat()} TO {end.isoformat()}]"


def scoring_profile(profile: Profile, terms: list[str]) -> Profile:
    """점수 매길 관심사: 키워드는 찾은 말, 주목 저자는 그대로, 제외어는 쓰지 않음 (직접 찾은 것이라).
    문장으로 찾았으면 글의 비슷한 정도는 그 문장과, 아니면 연구 요약·주제·주장과 잰다."""
    if len(terms) == 1 and is_query(terms[0]):
        words: list[str] = []
        sentences: list[str] = []
    else:
        words = [t for t in terms if not is_sentence(t)]
        sentences = [t for t in terms if is_sentence(t)]
    changes: dict = {"keywords": [TermLine(label=t, terms=[t], context=[]) for t in words], "exclude": []}
    if sentences:
        changes.update(summary="", topics=[], claims=sentences)
    return dataclasses.replace(profile, **changes)


def _newest(p: Paper) -> int:
    return int(re.sub(r"\D", "", p.pub_date)[:8] or 0)


def find(terms: list[str], days: int, profile: Profile, today: dt.date, preprints: bool = True,
         searcher: Callable = europepmc.search) -> Found:
    start, end = today - dt.timedelta(days=days), today
    found = Found(terms, days, build_query(terms, start, end, preprints), scoring=scoring_profile(profile, terms),
                  interests=profile)
    try:
        records, found.total = searcher(found.query, limit=LIMIT)
    except europepmc.SourceError as e:
        found.problem = f"Europe PMC 검색 실패: {e}"
        return found
    papers = europepmc.unique_by_title([p for p in (europepmc.parse_record(r) for r in records) if p])
    m = Matcher(found.scoring)
    for p in papers:
        tm = m.evaluate(p)
        if tm is None:     # 문장·검색식으로 찾았거나 말이 초록에 없을 때 (전문에만 있음 등): 글의 비슷한 정도만으로
            sim = m.similarity(p)
            tm = ThemeMatch(score=round(W_SIMILARITY * min(1.0, sim / SIMILARITY_FULL), 1), labels=[],
                            similarity=round(sim, 3))
        p.themes[profile.name] = tm
    papers.sort(key=lambda p: (-p.match(profile.name).score, -_newest(p), p.key))
    found.papers = papers
    return found
