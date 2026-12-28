"""논문 한 편의 정보와, 관심사(테마)마다 매긴 매칭 결과."""

from __future__ import annotations

import re
import unicodedata

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Author:
    last: str = ""
    initials: str = ""
    fore: str = ""
    collective: str = ""
    places: list[int] = field(default_factory=list)     # 소속: Paper.affiliations 의 몇 번째 글인지 (0부터)

    @property
    def short(self) -> str:
        """'Mello CC' 처럼 성 + 이니셜. 단체 저자는 이름 그대로."""
        if self.collective:
            return self.collective
        return f"{self.last} {self.initials}".strip()


@dataclass(frozen=True)
class Impact:
    """학술지 IF 하나. year 가 있으면 그해의 공식 IF(학술지-IF.md), 0 이면 추정치 (impact.py)."""

    value: str
    year: int = 0

    @property
    def label(self) -> str:
        return f"IF {self.value}" if self.year else f"추정 IF {self.value}"


@dataclass
class ThemeMatch:
    """한 테마(관심사)에 대한 매칭 결과."""

    score: float = 0.0                                  # 관심사 점수 (키워드·저자·연구 요약 유사도)
    labels: list[str] = field(default_factory=list)     # 겹친 관심사 ("piRNA (제목)", "저자 Craig C. Mello")
    groups: list[str] = field(default_factory=list)     # 걸린 이름 붙은 키워드 줄 (메일에서 묶어 보여 줌)
    noted: list[str] = field(default_factory=list)      # 이 논문에 있는 주목 저자 (관심사.md 에 적은 그대로)
    similarity: float = 0.0                             # 연구 요약과의 유사도 (0~1)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ThemeMatch":
        return cls(score=float(d.get("score", 0)), labels=list(d.get("labels", [])), groups=list(d.get("groups", [])),
                   noted=list(d.get("noted", [])), similarity=float(d.get("similarity", 0)))


@dataclass
class Paper:
    key: str                                            # "MED:41234567" (PubMed) / "PPR:PPR1234567" (프리프린트)
    source: str = ""                                    # MED / PPR / PMC
    pmid: str = ""
    pmcid: str = ""
    doi: str = ""
    title: str = ""
    abstract: str = ""
    authors: list[Author] = field(default_factory=list)
    journal: str = ""                                   # 학술지 이름, 프리프린트면 서버 이름 (bioRxiv 등)
    pub_date: str = ""                                  # 처음 공개된 날 YYYY-MM-DD
    index_date: str = ""                                # Europe PMC 에 처음 들어온 날
    pub_types: list[str] = field(default_factory=list)
    preprint: bool = False
    open_access: bool = False
    day: str = ""                                       # 이 논문을 모은 날 (매일 메일 날짜, 현지 시간)
    themes: dict[str, ThemeMatch] = field(default_factory=dict)  # 테마 이름("" = 테마 없음) → 매칭 결과
    published_from: str = ""                            # 전에 소개한 같은 제목 프리프린트의 key
    affiliations: list[str] = field(default_factory=list)   # 저자들의 소속 글 (같은 글은 한 번만). Author.places 가 가리킴
    issn: list[str] = field(default_factory=list)       # 학술지 ISSN (추정 IF 를 찾을 때 씀)
    impact: Impact | None = None                        # 학술지 IF. 메일을 만들 때 채우고 기록하지 않음 (details.py)

    # ------------------------------------------------------------------ 표시용

    @property
    def url(self) -> str:
        if self.doi:
            return f"https://doi.org/{self.doi}"
        return self.epmc_url

    @property
    def epmc_url(self) -> str:
        src, _, ident = self.key.partition(":")
        return f"https://europepmc.org/article/{src}/{ident}" if ident else ""

    @property
    def links(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if self.doi:
            out.append(("DOI", f"https://doi.org/{self.doi}"))
        if self.pmid:
            out.append(("PubMed", f"https://pubmed.ncbi.nlm.nih.gov/{self.pmid}/"))
        if self.pmcid:
            out.append(("전문 (PMC)", f"https://pmc.ncbi.nlm.nih.gov/articles/{self.pmcid}/"))
        if self.epmc_url:
            out.append(("Europe PMC", self.epmc_url))
        return out

    @property
    def is_review(self) -> bool:
        return any(t.lower() in ("review", "review-article", "systematic review") for t in self.pub_types)

    def match(self, theme: str) -> ThemeMatch:
        return self.themes.get(theme) or ThemeMatch()

    # ------------------------------------------------------------------ 저장

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        del d["impact"]
        d["authors"] = [[a.last, a.initials, a.fore, a.collective] + ([a.places] if a.places else []) for a in self.authors]
        d["themes"] = {k: v.to_dict() for k, v in self.themes.items()}
        return {k: v for k, v in d.items() if v not in ("", [], {}, False) or k == "key"}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Paper":
        authors = []
        for a in d.get("authors", []):
            if isinstance(a, dict):
                authors.append(Author(**{k: a.get(k, "") for k in ("last", "initials", "fore", "collective")}))
            else:       # [성, 이니셜, 이름, 단체 이름, [소속 번호…]]. 뒤쪽 칸은 없을 수 있다
                names, places = (list(a[:4]) + [""] * 4)[:4], list(a[4]) if len(a) > 4 else []
                authors.append(Author(*names, places=places))
        return cls(
            key=d["key"], source=d.get("source", ""), pmid=d.get("pmid", ""), pmcid=d.get("pmcid", ""),
            doi=d.get("doi", ""), title=d.get("title", ""), abstract=d.get("abstract", ""), authors=authors,
            journal=d.get("journal", ""), pub_date=d.get("pub_date", ""), index_date=d.get("index_date", ""),
            pub_types=list(d.get("pub_types", [])), preprint=bool(d.get("preprint", False)),
            open_access=bool(d.get("open_access", False)), day=d.get("day", ""),
            themes={k: ThemeMatch.from_dict(v) for k, v in (d.get("themes") or {}).items()},
            published_from=d.get("published_from", ""),
            affiliations=list(d.get("affiliations", [])), issn=list(d.get("issn", [])),
        )


def normalize_title(title: str) -> str:
    """같은 논문인지 견줄 제목 (악센트·대소문자·기호 무시)."""
    s = unicodedata.normalize("NFKD", title or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "", s)
