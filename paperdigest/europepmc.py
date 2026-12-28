"""Europe PMC 에서 새 논문 찾기: PubMed 의 학술지 논문 + bioRxiv·medRxiv 등의 프리프린트.

키 없이 쓰는 무료 공개 API 입니다 (https://europepmc.org/RestfulWebService).
  - 관심사.md 의 키워드·주목 저자로 검색식을 만들고 제목·초록에서만 찾습니다.
  - 매일 새로 들어온 논문만 보려고 FIRST_IDATE (Europe PMC 에 처음 들어온 날)로 기간을 정합니다.
  - Claude 가 읽을 전문은 PMC(NCBI)와 bioRxiv 의 JATS XML 에서 받습니다 (공개된 것만). PMC 번호는 논문을 모은 뒤 며칠 지나
    생기는 일이 많아 NCBI ID Converter 로 다시 확인합니다 (find_pmcids). 둘 다 키 없이 쓰는 무료 공개 서비스입니다.
  - 저자 소속은 PubMed 논문이면 검색 결과에 함께 옵니다 (프리프린트의 소속은 details.py 가 Crossref 에서 찾음).
"""

from __future__ import annotations

import datetime as dt
import html
import http.client as http_client
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Iterable

from . import affiliation
from .interests import Profile
from .match import AuthorPattern
from .models import Author, Paper, normalize_title

log = logging.getLogger(__name__)

API = "https://www.ebi.ac.uk/europepmc/webservices/rest"
IDCONV_API = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
EFETCH_API = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
BIORXIV_API = "https://api.biorxiv.org"
TOOL = "paper-digest"           # NCBI 에 알리는 프로그램 이름 (메일 주소는 보내지 않음)
USER_AGENT = "paper-digest/3.0 (literature alert; python-urllib)"
PAGE_SIZE = 1000
RXIV_DOI = ("10.1101/", "10.64898/")   # bioRxiv·medRxiv DOI 머리 (2025년부터 10.64898 도 씀)
SKIP_TYPES = {"published erratum", "erratum", "correction", "corrigendum"}
SKIP_TITLE = re.compile(r"^(?:correction|erratum|corrigendum|retraction note)\b", re.IGNORECASE)


RETRY_CODES = {429, 500, 502, 503, 504}
BACKOFF = (10, 30, 60)          # 일시 오류 뒤 기다릴 초 (서버가 Retry-After 를 주면 그것, 최대 120초)
SEARCH_BUDGET = 15 * 60         # 한 번 모으기에서 새 검색을 시작해도 되는 시간 (넘으면 그만두고 다음 실행에서 다시)
MAX_SPLIT = 2                   # 검색이 일시 오류로 실패하면 검색식을 반씩 나눠 다시 찾는 단계 수 (가벼운 검색은 덜 실패함)
sleep = time.sleep              # 시험에서 바꿔 끼움


class SourceError(RuntimeError):
    def __init__(self, message: str, transient: bool = False, status: int = 0):
        super().__init__(message)
        self.transient = transient    # 서버 과부하·점검·연결 끊김처럼 잠시 뒤 다시 하면 될 오류
        self.status = status          # HTTP 응답 번호 (404 = 그런 자료 없음). 응답을 못 받았으면 0


def _wait(attempt: int, retry_after: str | None = None) -> float:
    try:
        if retry_after:
            return min(120.0, max(1.0, float(retry_after)))
    except ValueError:
        pass
    return float(BACKOFF[min(attempt - 1, len(BACKOFF) - 1)])


def http(url: str, data: dict[str, str] | None = None, timeout: int = 90, tries: int = 4) -> bytes:
    """GET(또는 data 가 있으면 POST). 429·5xx·연결 끊김은 10·30·60초 쉬며 다시 시도한다."""
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, application/xml;q=0.9, */*;q=0.5"}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_CODES:
                raise SourceError(f"{host} 응답 오류 HTTP {e.code}", status=e.code) from None
            if attempt < tries:
                wait = _wait(attempt, e.headers.get("Retry-After") if e.headers else None)
                log.info("  %s 응답 오류 HTTP %d, %.0f초 뒤 다시 시도 (%d/%d)", host, e.code, wait, attempt, tries)
                sleep(wait)
                continue
            raise SourceError(f"{host} 응답 오류 HTTP {e.code} ({tries}번 시도)", transient=True, status=e.code) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http_client.HTTPException) as e:
            if attempt < tries:
                wait = _wait(attempt)
                log.info("  %s 연결 문제 (%s), %.0f초 뒤 다시 시도 (%d/%d)", host, e, wait, attempt, tries)
                sleep(wait)
                continue
            raise SourceError(f"{host} 에 연결하지 못했습니다 ({tries}번 시도): {e}", transient=True) from None
    raise SourceError(f"{host} 에 연결하지 못했습니다", transient=True)


# --------------------------------------------------------------------------- 검색식


def _phrase(t: str) -> str:
    return re.sub(r'["\\]', "", t).strip()


def text_clause(term: str) -> str:
    """용어 하나 → 제목이나 초록에 있는 논문 (복수형 s 도 함께)."""
    t = _phrase(term)
    if t.endswith("*"):
        word = t.rstrip("*").strip()
        if word and " " not in word:
            return f"TITLE:{word}* OR ABSTRACT:{word}*"
        t = word
    variants = [t]
    if t[-1:].isalpha() and not t.lower().endswith("s"):
        variants.append(t + "s")
    return " OR ".join(f'TITLE:"{v}" OR ABSTRACT:"{v}"' for v in variants)


def any_of(terms: Iterable[str]) -> str:
    return "(" + " OR ".join(text_clause(t) for t in terms if _phrase(t).strip("*")) + ")"


def _with_context(q: str, context: list[str]) -> str:
    return f"({q} AND {any_of(context)})" if context else q


def interest_clauses(profiles: Iterable[Profile]) -> list[str]:
    """관심사의 키워드 줄·주목 저자 하나마다 검색식 조각 하나."""
    clauses: list[str] = []
    for p in profiles:
        for k in p.keywords:
            clauses.append(_with_context(any_of(k.terms), k.context))
        for a in p.authors:
            names = AuthorPattern.parse(a.name).query_names()
            clauses.append(_with_context("(" + " OR ".join(f'AUTH:"{_phrase(n)}"' for n in names) + ")", a.context))
    return list(dict.fromkeys(clauses))


def chunk_groups(clauses: list[str], limit: int = 2500) -> list[list[str]]:
    """검색식이 너무 길지 않게 조각을 몇 묶음으로 나눈다 (묶음마다 한 번 검색, 실패하면 더 잘게 나눠 다시)."""
    out: list[list[str]] = [[]]
    size = 0
    for c in clauses:
        if out[-1] and size + len(c) > limit:
            out.append([])
            size = 0
        out[-1].append(c)
        size += len(c) + 4
    return [g for g in out if g]


def window_query(clauses: list[str], start: dt.date, end: dt.date, preprints: bool = True) -> str:
    src = "(SRC:MED OR SRC:PPR)" if preprints else "SRC:MED"
    when = f"FIRST_IDATE:[{start.isoformat()} TO {end.isoformat()}]"
    return f"({' OR '.join(clauses)}) AND {src} AND {when}"


def window_queries(profiles: Iterable[Profile], start: dt.date, end: dt.date, preprints: bool = True) -> list[str]:
    return [window_query(g, start, end, preprints) for g in chunk_groups(interest_clauses(profiles))]


# --------------------------------------------------------------------------- 결과 읽기


_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9:-]*(?:\s[^<>]*)?/?>")


def _clean(text) -> str:
    """HTML 태그와 문자 참조를 지운다. Europe PMC 는 제목의 <i> 를 &lt;i&gt; 로 주기도 해서 풀고 나서 한 번 더 지운다."""
    s = _TAG.sub(" ", str(text or ""))
    s = _TAG.sub(" ", html.unescape(s))
    s = re.sub(r"\s+([,.;:)])", r"\1", re.sub(r"\s+", " ", s))
    return s.strip()


def _abstract(text) -> str:
    """초록 HTML 의 <h4>Background</h4><p>…</p> 같은 구조는 'Background: …' 줄로 바꿔 구조를 살린다."""
    s = str(text or "")
    s = re.sub(r"(?is)<h[1-6][^>]*>\s*(.*?)\s*</h[1-6]>\s*", lambda m: "\n" + _clean(m.group(1)).rstrip(":") + ": ", s)
    s = re.sub(r"(?is)<b>\s*([A-Za-z][A-Za-z ]{2,30}?)\s*:?\s*</b>\s*:?", lambda m: "\n" + m.group(1).strip() + ": ", s)
    s = re.sub(r"(?i)</p>|<br\s*/?>", "\n", s)
    lines = [_clean(x) for x in s.split("\n")]
    return "\n".join(x for x in lines if x and not re.fullmatch(r"[A-Za-z ]{2,40}:", x))


def _list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _authors(rec: dict) -> tuple[list[Author], list[str]]:
    """저자들과 그 소속 글들. PubMed 논문은 거의 모두 소속이 있고 프리프린트는 없다 (details.py 가 Crossref 에서 채움)."""
    out: list[Author] = []
    affiliations: list[str] = []
    for a in _list((rec.get("authorList") or {}).get("author")):
        if not isinstance(a, dict):
            continue
        listed = _list((a.get("authorAffiliationDetailsList") or {}).get("authorAffiliation"))
        places = affiliation.add((x.get("affiliation", "") for x in listed if isinstance(x, dict)), affiliations)
        if a.get("collectiveName"):
            out.append(Author(collective=_clean(a["collectiveName"]), places=places))
        elif a.get("lastName") or a.get("fullName"):
            last = _clean(a.get("lastName"))
            initials = _clean(a.get("initials")).replace(".", "").replace(" ", "")
            if not last:   # fullName 만 있을 때: 'Mello CC'
                parts = _clean(a.get("fullName")).rsplit(" ", 1)
                last, initials = (parts[0], parts[1]) if len(parts) == 2 and parts[1].isupper() else (parts[0], "")
            out.append(Author(last=last, initials=initials, fore=_clean(a.get("firstName")), places=places))
    if not out and rec.get("authorString"):
        for name in str(rec["authorString"]).rstrip(".").split(","):
            parts = name.strip().rsplit(" ", 1)
            if len(parts) == 2 and parts[1].isupper():
                out.append(Author(last=parts[0], initials=parts[1]))
            elif name.strip():
                out.append(Author(collective=name.strip()))
    return out, affiliations


def parse_record(rec: dict, min_year: int = 0) -> Paper | None:
    source = str(rec.get("source") or "")
    ident = str(rec.get("id") or "")
    title = _clean(rec.get("title")).rstrip(".").strip()
    if not ident or not title or SKIP_TITLE.match(title):
        return None
    pub_types = [str(t) for t in _list((rec.get("pubTypeList") or {}).get("pubType"))]
    if any(t.lower() in SKIP_TYPES for t in pub_types):
        return None
    try:
        year = int(str(rec.get("pubYear") or "0")[:4])
    except ValueError:
        year = 0
    if min_year and year and year < min_year:
        return None
    preprint = source == "PPR" or any(t.lower() == "preprint" for t in pub_types)
    journal_info = rec.get("journalInfo") or {}
    journal = journal_info.get("journal") or {}
    if preprint:
        venue = _clean((rec.get("bookOrReportDetails") or {}).get("publisher")) or "프리프린트"
    else:
        venue = _clean(journal.get("medlineAbbreviation") or journal.get("isoabbreviation") or journal.get("title")
                       or rec.get("journalTitle"))
    doi = str(rec.get("doi") or "").strip()
    authors, affiliations = _authors(rec)
    return Paper(
        key=f"{source}:{ident}",
        source=source,
        pmid=str(rec.get("pmid") or ""),
        pmcid=str(rec.get("pmcid") or ""),
        doi=doi,
        title=title,
        abstract=_abstract(rec.get("abstractText")),
        authors=authors,
        journal=venue,
        pub_date=str(rec.get("firstPublicationDate") or rec.get("electronicPublicationDate") or "")[:10],
        index_date=str(rec.get("firstIndexDate") or "")[:10],
        pub_types=pub_types,
        preprint=preprint,
        open_access=str(rec.get("isOpenAccess") or "").upper() == "Y",
        affiliations=affiliations,
        issn=[str(journal[k]) for k in ("issn", "essn") if journal.get(k)],
    )


def _request(query: str, cursor: str, page_size: int = PAGE_SIZE, tries: int = 4, timeout: int = 90) -> dict:
    params = {"query": query, "resultType": "core", "format": "json", "pageSize": str(page_size),
              "cursorMark": cursor, "synonym": "false"}
    for attempt in (1, 2):
        try:
            raw = http(f"{API}/searchPOST", data=params, timeout=timeout, tries=tries)
        except SourceError as e:
            if "HTTP 404" not in str(e) and "HTTP 405" not in str(e):
                raise
            raw = http(f"{API}/search?" + urllib.parse.urlencode(params), timeout=timeout, tries=tries)
        try:
            return json.loads(raw)
        except json.JSONDecodeError:      # 과부하 때 오류 페이지가 오기도 한다
            if attempt == 1:
                sleep(BACKOFF[0])
                continue
    raise SourceError("Europe PMC 응답을 읽지 못했습니다", transient=True)


def search(query: str, limit: int = 5000, tries: int = 4) -> tuple[list[dict], int]:
    """검색식에 맞는 레코드 전부 (최대 limit). → (레코드, 전체 건수)."""
    cursor, out, total = "*", [], 0
    while True:
        data = _request(query, cursor, min(PAGE_SIZE, max(25, limit)), tries)
        total = int(data.get("hitCount") or 0)
        results = _list((data.get("resultList") or {}).get("result"))
        out.extend(results)
        nxt = data.get("nextCursorMark")
        if not results or not nxt or nxt == cursor or len(out) >= min(total, limit):
            return out, total
        cursor = nxt


def count(query: str) -> int:
    """검색식에 맞는 레코드 수만 (덧붙이는 정보에 쓰므로 오래 기다리지 않는다)."""
    return int(_request(query, "*", 1, tries=2, timeout=20).get("hitCount") or 0)


def quick_search(query: str, limit: int = 5000) -> tuple[list[dict], int]:
    """메일 창구 '찾기'용: 덜 기다린다 (두 번까지만 시도)."""
    return search(query, limit, tries=2)


class Breaker:
    """한 번 실행 안에서 Europe PMC 가 일시 오류로 실패하면 남은 찾기는 기다리지 않고 바로 같은 오류로 끝낸다."""

    def __init__(self, searcher):
        self.searcher = searcher
        self.down: SourceError | None = None

    def __call__(self, query: str, limit: int = 5000) -> tuple[list[dict], int]:
        if self.down is not None:
            raise SourceError(str(self.down), transient=True)
        try:
            return self.searcher(query, limit=limit)
        except SourceError as e:
            if e.transient:
                self.down = e
            raise


def _keep_rank(p: Paper) -> tuple:
    """같은 제목이 여럿이면 학술지 논문 > bioRxiv·medRxiv > 다른 프리프린트 서버 순으로 남긴다."""
    return (p.preprint, not p.doi.lower().startswith(RXIV_DOI), -len(p.abstract), p.key)


def unique_by_title(papers: list[Paper]) -> list[Paper]:
    best: dict[str, Paper] = {}
    for p in papers:
        t = normalize_title(p.title) or p.key
        if t not in best or _keep_rank(p) < _keep_rank(best[t]):
            best[t] = p
    return list(best.values())


def find(profiles: list[Profile], start: dt.date, end: dt.date, preprints: bool = True,
         min_year: int = 0, searcher=None, budget: float = SEARCH_BUDGET) -> tuple[list[Paper], int]:
    """start~end(포함)에 Europe PMC 에 들어온 논문 가운데 관심사 검색식에 맞는 것. → (논문, 검색 결과 수).

    Europe PMC 가 잠시 응답하지 않으면 쉬었다가 다시 묻고, 그래도 안 되면 그 검색식을 반으로 나눠 다시 찾는다.
    budget 초를 넘기면 그만두고 transient SourceError (다음 실행에서 다시)."""
    papers: dict[str, Paper] = {}
    seen: set[str] = set()
    groups = chunk_groups(interest_clauses(profiles))
    deadline = time.monotonic() + budget
    run = searcher or search
    last: list[SourceError] = []

    def one(clauses: list[str], label: str, depth: int) -> None:
        if time.monotonic() > deadline:
            why = f" (마지막 오류: {last[-1]})" if last else ""
            raise SourceError(f"Europe PMC 검색이 {budget / 60:.0f}분 넘게 걸려 그만둡니다{why}", transient=True)
        t0 = time.monotonic()
        try:
            records, total = run(window_query(clauses, start, end, preprints))
        except SourceError as e:
            last.append(e)
            if not e.transient or len(clauses) < 2 or depth >= MAX_SPLIT:
                raise
            log.warning("  Europe PMC 검색 %s: %s → 검색식을 둘로 나눠 다시 찾습니다", label, e)
            half = len(clauses) // 2
            one(clauses[:half], label + "-1", depth + 1)
            one(clauses[half:], label + "-2", depth + 1)
            return
        new = 0
        for rec in records:
            key = f"{rec.get('source')}:{rec.get('id')}"
            if key in seen:
                continue
            seen.add(key)
            new += 1
            p = parse_record(rec, min_year=min_year)
            if p:
                papers[p.key] = p
        log.info("  Europe PMC 검색 %s: %d편 (새로 %d편, %.0f초)", label, total, new, time.monotonic() - t0)

    for i, clauses in enumerate(groups, 1):
        one(clauses, f"{i}/{len(groups)}", 0)
    return list(papers.values()), len(seen)


# --------------------------------------------------------------------------- 전문

_SKIP_TAGS = {"table-wrap", "ref-list", "fn-group", "supplementary-material", "disp-formula", "inline-formula",
              "graphic", "media", "alternatives", "ack", "glossary", "back"}
MIN_FULLTEXT = 1500
MAX_FULLTEXT = 60000


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def jats_text(xml_bytes: bytes) -> str:
    """JATS XML 의 <body> 를 '## 소제목' + 문단 글로. 그림 설명은 넣고 표·참고문헌은 뺀다."""
    root = ET.fromstring(xml_bytes)
    body = next((el for el in root.iter() if _local(el.tag) == "body"), None)
    if body is None:
        return ""
    lines: list[str] = []

    def text_of(el) -> str:
        return re.sub(r"\s+", " ", "".join(el.itertext())).strip()

    def walk(el, depth: int) -> None:
        tag = _local(el.tag)
        if tag in _SKIP_TAGS:
            return
        if tag == "sec":
            title = next((c for c in el if _local(c.tag) == "title"), None)
            if title is not None and text_of(title):
                lines.append("\n" + "#" * min(depth + 2, 4) + " " + text_of(title))
            for child in el:
                if _local(child.tag) != "title":
                    walk(child, depth + 1)
            return
        if tag == "p":
            t = text_of(el)
            if t:
                lines.append(t)
            return
        if tag == "fig":
            cap = next((c for c in el.iter() if _local(c.tag) == "caption"), None)
            if cap is not None:
                label = next((c for c in el if _local(c.tag) == "label"), None)
                lines.append(f"[{text_of(label) if label is not None else 'Figure'}] {text_of(cap)}")
            return
        for child in el:
            walk(child, depth)

    walk(body, 0)
    return "\n".join(lines).strip()


def clip(text: str, limit: int = MAX_FULLTEXT) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit("\n", 1)[0]
    return cut + f"\n\n[전문이 길어 앞 {len(cut):,}자만 담았습니다. 전체 {len(text):,}자]"


def find_pmcids(pmids: list[str]) -> dict[str, str]:
    """PMID → 지금 공개되어 있는 PMC 번호. 아직 PMC 에 없는 논문은 빠진다 (NCBI ID Converter, 한 번에 200편)."""
    out: dict[str, str] = {}
    for i in range(0, len(pmids), 200):
        params = {"ids": ",".join(pmids[i:i + 200]), "idtype": "pmid", "format": "json", "tool": TOOL}
        raw = http(f"{IDCONV_API}?{urllib.parse.urlencode(params)}", timeout=30, tries=2)
        try:
            records = _list(json.loads(raw).get("records"))
        except (json.JSONDecodeError, AttributeError):
            raise SourceError("PMC 번호 응답을 읽지 못했습니다", transient=True) from None
        for r in records:
            if r.get("pmid") and r.get("pmcid") and str(r.get("live", "true")).lower() != "false":   # false: 공개 예정
                out[str(r["pmid"])] = str(r["pmcid"])
    return out


BIORXIV_REST = 60               # bioRxiv 가 잇달아 받는 것을 막으면(429) 한 번만 이만큼 쉬고 다시 묻는 초


class FullText:
    """논문 한 편의 전문 받기. FullText()(paper) → 전문 글, 공개된 전문이 없으면 "".

    서버가 바빠 받지 못했으면 SourceError(transient=True): 전문이 없다는 뜻이 아니므로 부른 쪽이 나중에 다시 묻는다.
    bioRxiv 는 서너 편을 잇달아 받으면 429 로 막는다. 한 번 쉬었다 다시 묻고, 그래도 막히면 이번 실행에서는 더 묻지 않는다."""

    def __init__(self) -> None:
        self.rested = False
        self.biorxiv_busy = ""

    def __call__(self, paper: Paper) -> str:
        busy = ""
        for name, get in self._sources(paper):
            try:
                xml_bytes = get()
                text = jats_text(xml_bytes) if b"<" in xml_bytes[:300] else ""
            except SourceError as e:
                log.info("  전문 받기 %s (%s): %s", paper.key, name, e)
                busy = busy or (str(e) if e.transient else "")
                continue
            except Exception as e:   # 모양이 다른 응답: 전문이 없는 것으로 본다 (초록으로 요약하면 됨)
                log.info("  전문 받기 %s (%s): %s", paper.key, name, e)
                continue
            if len(text) >= MIN_FULLTEXT:
                return clip(text)
        if busy:
            raise SourceError(busy, transient=True)
        return ""

    def _sources(self, paper: Paper):
        """물어볼 곳을 차례로. NCBI 가 Europe PMC 보다 훨씬 빠르고(0.5초) 최근 논문도 먼저 들어온다."""
        if paper.pmcid:
            number = paper.pmcid.upper().removeprefix("PMC")
            query = urllib.parse.urlencode({"db": "pmc", "id": number, "tool": TOOL})
            yield "PMC", lambda: http(f"{EFETCH_API}?{query}", timeout=60, tries=2)
            yield "Europe PMC", lambda: http(f"{API}/PMC{number}/fullTextXML", timeout=60, tries=1)
        if paper.preprint and paper.doi.lower().startswith(RXIV_DOI):   # 10.1101/ 은 Genes Dev 같은 학술지도 씀
            yield "bioRxiv", lambda: self._biorxiv(paper)
        elif paper.source == "PPR":
            yield "Europe PMC", lambda: self._preprint(paper)

    def _biorxiv(self, paper: Paper) -> bytes:
        if self.biorxiv_busy:
            raise SourceError(self.biorxiv_busy, transient=True)
        try:
            return self._biorxiv_xml(paper)
        except SourceError as e:
            if e.transient:
                self.biorxiv_busy = str(e)
            raise

    def _biorxiv_xml(self, paper: Paper) -> bytes:
        server = "medrxiv" if "medrxiv" in paper.journal.lower() else "biorxiv"
        data = json.loads(http(f"{BIORXIV_API}/details/{server}/{paper.doi}", timeout=30, tries=2))
        versions = _list(data.get("collection"))
        url = (versions[-1] or {}).get("jatsxml") if versions else ""
        if not url:
            return b""
        try:
            return http(url, timeout=60, tries=1)
        except SourceError as e:
            if self.rested or not e.transient:
                raise
            log.info("  %s, %d초 쉬고 다시 시도", e, BIORXIV_REST)
        self.rested = True
        sleep(BIORXIV_REST)
        return http(url, timeout=60, tries=1)

    @staticmethod
    def _preprint(paper: Paper) -> bytes:
        """bioRxiv·medRxiv 가 아닌 프리프린트: 일부만 Europe PMC 에 전문이 있다. 없는 논문에는 404 가 아니라 500 을
        돌려주므로 어떤 오류든 '없음'으로 본다."""
        try:
            return http(f"{API}/{paper.key.split(':', 1)[1]}/fullTextXML", timeout=30, tries=1)
        except SourceError as e:
            log.info("  전문 없음 %s: %s", paper.key, e)
            return b""
