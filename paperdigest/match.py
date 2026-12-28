"""제목·초록에서 관심사(키워드·주목 저자·제외어)를 찾아 관심사 점수를 매긴다.

점수 (논문마다, 테마마다, 20점 만점. 메일에는 '관심사 점수 13/20' 처럼 보임):
  키워드 줄 하나가 제목에 나오면 3, 초록에만 나오면 1, 모두 더해 최대 10   ((함께: …) 조건이 있으면 그 낱말도 나와야 함)
  주목 저자가 있으면 5 (여러 명이어도 5)
  연구 요약·주제·주장과 낱말이 얼마나 겹치는지 0~5
제외어가 나오면 빼고 ((예외: …) 낱말이 있으면 빼지 않음), 주목 저자 논문은 빼지 않는다.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from .interests import Profile
from .models import Author, Paper, ThemeMatch

W_TITLE = 3.0
W_ABSTRACT = 1.0
W_AUTHOR = 5.0
W_SIMILARITY = 5.0
SIMILARITY_FULL = 0.15   # 이 코사인 유사도 이상이면 유사도 점수 만점 (실제 논문에서 관련 논문 0.10~0.13, 무관 0~0.06)
KEYWORD_MAX = 10.0       # 키워드 점수 상한 (제목 3 · 초록 1 을 모두 더한 값)
AUTHOR_MAX = 5.0         # 주목 저자 점수 상한 (여러 명이어도 한 명과 같음)
SCORE_MAX = KEYWORD_MAX + AUTHOR_MAX + W_SIMILARITY   # 관심사 점수 만점 (20)


def points(score: float) -> int:
    """메일에 보일 관심사 점수: 반올림한 정수 (만점을 넘는 예전 기록은 만점으로)."""
    return int(min(max(score, 0.0), SCORE_MAX) + 0.5)


def score_text(score: float) -> str:
    """'13/20' 처럼 분수로."""
    return f"{points(score)}/{SCORE_MAX:g}"


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def compile_term(term: str, ascii_tail: bool = False) -> re.Pattern[str]:
    """검색어 → 정규식. 대소문자·공백/하이픈 차이·끝 복수형(s, es) 무시, 끝 '*' 는 그 말로 시작하는 낱말 전부.
    ascii_tail: '*' 뒤를 영문·숫자로만 이어 붙인다 (메일에서 굵게 할 때 'transgenerational을' 의 조사까지 잡지 않게)."""
    t = term.strip()
    prefix = t.endswith("*")
    t = t.rstrip("*")
    parts = [p for p in re.split(r"[\s\-_/]+", strip_accents(t)) if p]
    if not parts:
        return re.compile(r"(?!x)x")
    body = r"[\s\-_/]?".join(re.escape(p) for p in parts)
    if prefix:
        tail = r"[A-Za-z0-9\-]*" if ascii_tail else r"[\w\-]*"
        pattern = rf"(?<![A-Za-z0-9]){body}{tail}"
    else:
        pattern = rf"(?<![A-Za-z0-9]){body}(?:s|es)?(?![A-Za-z0-9])"
    return re.compile(pattern, re.IGNORECASE)


# --------------------------------------------------------------------------- 저자

NAME_PARTICLES = {"van", "von", "der", "den", "de", "del", "della", "da", "di", "du", "la", "le", "dos", "das",
                  "ter", "ten", "bin", "al", "el"}


def _initials(fore: str) -> str:
    out = ""
    for word in re.split(r"[\s.]+", fore):
        for part in word.split("-"):
            if part and part[0].isalpha():
                out += part[0].upper()
    return out


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z]", "", strip_accents(s).lower())


def _first_name(fore: str) -> str:
    """이름(given name)의 첫 낱말이 온전한 이름이면 비교용으로 (소문자 영문만), 머리글자뿐이면 ""."""
    word = (fore or "").strip().split(" ")[0].replace(".", "")
    if len(re.sub(r"[^A-Za-z]", "", strip_accents(word))) < 2 or (word.isupper() and len(word) <= 3):
        return ""
    return _norm_name(word)


@dataclass
class AuthorPattern:
    raw: str
    last: str            # 비교용 성 (소문자 영문만)
    initials: str
    last_display: str
    first: str = ""      # 이름을 온전히 적었으면 (예: 'craig') 동명이인을 거르는 데 씀

    @classmethod
    def parse(cls, raw: str) -> "AuthorPattern":
        """'Mello CC'(PubMed 표기), 'Mello, Craig C.', 'Craig C. Mello' 모두 받는다."""
        s = " ".join(raw.strip().split())
        parts = s.split()
        fore = ""
        if "," in s:
            last, fore = s.split(",", 1)
            initials = _initials(fore)
        elif len(parts) >= 2 and parts[-1].isalpha() and parts[-1].isupper() and len(parts[-1]) <= 3:
            last, initials = " ".join(parts[:-1]), parts[-1]
        elif len(parts) >= 2:
            i = len(parts) - 1
            while i > 1 and parts[i - 1].lower() in NAME_PARTICLES:
                i -= 1
            last, fore = " ".join(parts[i:]), " ".join(parts[:i])
            initials = _initials(fore)
        else:
            last, initials = s, ""
        return cls(raw=s, last=_norm_name(last), initials=initials.upper(), last_display=strip_accents(last.strip()),
                   first=_first_name(fore))

    def query_names(self) -> list[str]:
        """Europe PMC 저자 검색에 쓸 이름 ('Mello C', 'Mello CC')."""
        names = []
        if self.initials:
            names.append(f"{self.last_display} {self.initials[0]}")
            if len(self.initials) > 1:
                names.append(f"{self.last_display} {self.initials}")
        else:
            names.append(self.last_display)
        return names

    def matches(self, author: Author) -> bool:
        if author.collective or not author.last:
            return False
        if _norm_name(author.last) != self.last:
            return False
        if not self.initials:
            return True
        ai = (author.initials or _initials(author.fore)).upper().replace(".", "").replace(" ", "")
        if not ai:
            return True
        if ai[0] != self.initials[0]:
            return False
        if len(self.initials) >= 2 and len(ai) >= 2 and ai[:2] != self.initials[:2]:
            return False
        if self.first and _first_name(author.fore):
            # 이름이 둘 다 온전하면 이름으로 견준다: 'Craig C. Mello' ≠ 'Carlota Mello', 'Hae-Chan Lee' ≠ 'Hyun Lee'
            return _norm_name(author.fore).startswith(self.first)
        return True


# --------------------------------------------------------------------------- 유사도

_STOP = set("""
a about above after again against all also although am among an and any are as at be because been before being
below between both but by can could did do does doing down during each either few for from further had has have having
here how however i if in into is it its itself just may might more most much must no nor not now of off on once only
or other our out over own per rather same she should so some such than that the their them then there these they this
those through thus to too under until up upon via was we were what when where whether which while who whom why will
with within without would yet you your
study studies result results show shows showed shown using use used based data analysis analyses role roles function
functions functional found find finding findings report reported reveal revealed reveals demonstrate demonstrated
suggest suggests suggested indicate indicates indicated identify identified novel new important potential previously
known unknown present presents provide provides provided associated including include includes well level levels
different significant significantly several various one two three first second however together here our
rna dna protein proteins cell cells gene genes expression mechanism mechanisms process processes model models
system systems activity regulation regulate regulates regulated required factor factors increase increased decrease
decreased effect effects human mice mouse
""".split())


def tokens(text: str) -> list[str]:
    text = strip_accents(text or "").lower()
    out = []
    for tok in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text):
        if tok in _STOP or tok.isdigit() or len(tok.replace("-", "")) < 3:
            continue
        if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        out.append(tok)
    return out


def _vector(toks: list[str]) -> dict[str, float]:
    return {t: 1.0 + math.log(c) for t, c in Counter(toks).items()}


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


# --------------------------------------------------------------------------- 매칭


class Matcher:
    def __init__(self, profile: Profile):
        self.profile = profile
        self.keywords = [(k, [compile_term(t) for t in k.terms], [compile_term(c) for c in k.context])
                         for k in profile.keywords]
        self.authors = [(a, AuthorPattern.parse(a.name), [compile_term(c) for c in a.context])
                        for a in profile.authors]
        self.exclude = [(x, [compile_term(t) for t in x.terms], [compile_term(u) for u in x.unless])
                        for x in profile.exclude]
        self._marks = [[compile_term(t, ascii_tail=True) for t in k.terms] for k in profile.keywords]
        terms = " ".join(t for k in profile.keywords for t in k.terms)
        self.profile_vec = _vector(tokens(profile.research_text() + "\n" + terms + "\n" + terms))

    def mentions(self, text: str) -> int:
        """글에 나오는 관심사 용어 수 (초록에서 주요 결과 문장을 고를 때 씀)."""
        return sum(1 for _, pats, _ in self.keywords if any(p.search(text or "") for p in pats))

    def excluded_by(self, paper: Paper) -> str:
        text = f"{paper.title}\n{paper.abstract}"
        for line, pats, unless in self.exclude:
            hit = next((t for t, p in zip(line.terms, pats) if p.search(text)), None)
            if hit and not any(u.search(text) for u in unless):
                return hit
        return ""

    def similarity(self, paper: Paper) -> float:
        return cosine(self.profile_vec, _vector(tokens(f"{paper.title}\n{paper.title}\n{paper.abstract}")))

    def evaluate(self, paper: Paper) -> ThemeMatch | None:
        """관심사에 걸리면 ThemeMatch, 안 걸리거나 제외어로 빠지면 None."""
        title = paper.title or ""
        body = paper.abstract or ""
        text = f"{title}\n{body}"
        keyword_points = 0.0
        labels: list[str] = []
        groups: list[str] = []
        noted: list[str] = []

        for line, pats, ctx in self.keywords:
            in_title = any(p.search(title) for p in pats)
            if not (in_title or any(p.search(body) for p in pats)):
                continue
            if ctx and not any(c.search(text) for c in ctx):
                continue
            keyword_points += W_TITLE if in_title else W_ABSTRACT
            labels.append(line.label + (" (제목)" if in_title else ""))
            if line.named:
                groups.append(line.label)

        for line, pattern, ctx in self.authors:
            if any(pattern.matches(a) for a in paper.authors) and (not ctx or any(c.search(text) for c in ctx)):
                labels.append(f"주목 저자 {line.name}")
                noted.append(line.name)

        if not labels:
            return None
        if not noted and self.excluded_by(paper):
            return None
        sim = self.similarity(paper)
        score = (min(KEYWORD_MAX, keyword_points) + (AUTHOR_MAX if noted else 0.0)
                 + W_SIMILARITY * min(1.0, sim / SIMILARITY_FULL))
        return ThemeMatch(score=round(score, 1), labels=labels, groups=groups, noted=noted, similarity=round(sim, 3))

    def author_hits(self, paper: Paper) -> list[bool]:
        return [any(p.matches(a) for _, p, _ in self.authors) for a in paper.authors]

    def marks(self, *papers: Paper) -> list[re.Pattern[str]]:
        """메일 글에서 굵게 보일 말: 관심사 키워드 ((함께: …) 조건이 있으면 그 논문들에서 조건이 맞을 때만)와
        그 논문들에 있는 주목 저자의 성. 논문을 주지 않으면 조건 없는 키워드만."""
        texts = [f"{p.title}\n{p.abstract}" for p in papers]
        out: list[re.Pattern[str]] = []
        for (_, _, ctx), marks in zip(self.keywords, self._marks):
            if not ctx or any(c.search(t) for c in ctx for t in texts):
                out.extend(marks)
        for line, pattern, ctx in self.authors:
            for p, text in zip(papers, texts):
                if any(pattern.matches(a) for a in p.authors) and (not ctx or any(c.search(text) for c in ctx)):
                    if len(pattern.last_display) >= 2:
                        out.append(re.compile(rf"(?<![A-Za-z]){re.escape(pattern.last_display)}(?![A-Za-z])"))
                    break
        return out
