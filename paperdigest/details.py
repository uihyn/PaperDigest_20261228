"""메일에 함께 보일 저자 소속과 학술지 IF 를 찾아 채운다.

  - 소속: PubMed 논문은 Europe PMC 의 검색 결과에 함께 온다. 프리프린트는 거기에 없어 Crossref 에 DOI 로 묻는다 (무료, 키 없음).
  - IF: 학술지-IF.md 의 공식 값, 표에 없는 학술지는 OpenAlex 의 추정치 (impact.py).
못 찾아도 메일은 그대로 나간다. 관심사 점수와 Claude 평가에는 쓰지 않는다.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
from typing import TYPE_CHECKING, Callable

from . import affiliation, europepmc, impact
from .europepmc import SourceError
from .models import Paper, normalize_title

if TYPE_CHECKING:
    from .run import Context

log = logging.getLogger("paperdigest")

CROSSREF_API = "https://api.crossref.org/works"
CROSSREF_REST = 1.0      # Crossref 에 잇달아 물을 때 쉬는 초 (키 없이 쓰면 한 번에 하나씩, 너무 빠르면 429)
RECENT_DAYS = 100        # 모은 지 이만큼 안 된 논문만 채운다 (분기 메일까지)
ASK_DAYS = 3             # 물어봐도 소속이 없던 논문은 이만큼 다른 날에 다시 묻고 그만둔다

Stop = Callable[[], bool]


def fill_affiliations(papers: list[Paper], stop: Stop = lambda: False) -> list[Paper]:
    """소속이 없는 논문에 저자 소속을 채운다. → 답을 들은 논문 (그래도 affiliations 가 비어 있으면 어디에도 없는 것).
    서버가 바쁘거나 stop() 이 참이 되어 묻지 못한 논문은 돌려주지 않는다 (다음에 다시 물으면 됨)."""
    todo = [p for p in papers if not p.affiliations and p.authors]
    medline = [p for p in todo if p.source == "MED"]
    unasked: set[str] = set()
    for i in range(0, len(medline), 50):
        part = medline[i:i + 50]
        ids = " OR ".join(f"EXT_ID:{p.pmid}" for p in part)
        try:
            records, _ = europepmc.search(f"SRC:MED AND ({ids})", limit=len(part), tries=2)
        except SourceError as e:
            log.info("  저자 소속 (Europe PMC): %s", e)
            unasked |= {p.key for p in part}
            continue
        now = {q.key: q for q in map(europepmc.parse_record, records) if q}
        for p in part:
            q = now.get(p.key)
            if q:
                p.issn = q.issn
                if q.affiliations:
                    p.authors, p.affiliations = q.authors, q.affiliations
    answered, failures = [], 0
    for p in todo:
        if p.affiliations or p.key in unasked:
            answered += [p] if p.affiliations else []
            continue
        if stop() or failures == 2:        # 서버가 바쁘면 나머지는 다음 실행에서
            continue
        try:
            if p.doi:
                _ask_crossref(p)
                europepmc.sleep(CROSSREF_REST)
        except SourceError as e:
            if e.status != 404:
                log.info("  저자 소속 %s (Crossref): %s", p.key, e)
                failures += 1
                continue
        answered.append(p)
    return answered


def _ask_crossref(paper: Paper) -> None:
    raw = europepmc.http(f"{CROSSREF_API}/{urllib.parse.quote(paper.doi, safe='/')}", timeout=20, tries=2)
    try:
        listed = [a for a in json.loads(raw)["message"].get("author") or [] if isinstance(a, dict)]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SourceError("Crossref 응답을 읽지 못했습니다", transient=True) from None
    same_length = len(listed) == len(paper.authors)
    left = list(listed)
    affiliations: list[str] = []
    for i, author in enumerate(paper.authors):
        name = normalize_title(author.last or author.collective)
        found = next((a for a in left if normalize_title(a.get("family") or a.get("name") or "") == name), None)
        if found is None and same_length and listed[i] in left:      # 이름 표기가 달라도 저자 차례는 같다
            found = listed[i]
        if found is not None:
            left.remove(found)
            author.places = affiliation.add((x.get("name", "") for x in found.get("affiliation") or []), affiliations)
    paper.affiliations = affiliations


def prepare(ctx: "Context", budget: float) -> None:
    """기록해 둔 논문에 빠진 소속과 IF 추정치를 찾아 기록에 더한다 (새 논문부터, budget 초까지). 다 있으면 아무것도 묻지 않는다."""
    deadline = ctx.timer() + budget

    def stop() -> bool:
        return ctx.timer() > deadline

    today = ctx.today.isoformat()
    papers = sorted(ctx.store.recent(RECENT_DAYS), key=lambda p: p.day, reverse=True)
    old = ctx.store.state.get("no_affiliation", {})      # 물어봤지만 소속이 없던 논문 {key: [물어본 날, …]}
    asked = {p.key: old[p.key] for p in papers if p.key in old}
    answered = ctx.affiliations([p for p in papers if not p.affiliations and today not in asked.get(p.key, [])
                                 and len(asked.get(p.key, [])) < ASK_DAYS], stop)
    filled = [p for p in answered if p.affiliations]
    ctx.store.update_papers({p.key: {k: v for k, v in p.to_dict().items() if k in ("authors", "affiliations", "issn")}
                             for p in filled})
    for p in answered:
        if not p.affiliations:
            asked.setdefault(p.key, []).append(today)
    ctx.store.state["no_affiliation"] = asked
    estimated = ctx.journals.estimate(papers, ctx.approximate, stop)
    if filled or estimated:
        ctx.note(f"저자 소속·학술지 IF: 소속 {len(filled)}편 · IF 추정치 {estimated}종 찾음")
    ctx.commit("저자 소속·학술지 IF 찾아 둠")


def complete(papers: list[Paper], journals: impact.Journals, seconds: float, cards: int | None = None,
             affiliations: Callable = fill_affiliations, approximate: Callable = impact.approximate) -> None:
    """기록하지 않는 논문(시험 메일·점검·메일 창구의 '찾기')에 바로 찾아 붙인다. cards: 소속까지 보일 앞의 편수 (없으면 모두)."""
    deadline = time.monotonic() + seconds

    def stop() -> bool:
        return time.monotonic() > deadline

    try:
        affiliations(papers[:cards], stop)
        journals.estimate(papers, approximate, stop)
    except Exception:            # 덧붙이는 정보 때문에 답장·시험 메일이 막히지 않게
        log.exception("저자 소속·학술지 IF 오류")
    journals.label(papers)
