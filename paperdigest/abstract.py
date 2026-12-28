"""초록을 '결론 · 배경 · 주요 결과'로 나눠 보여 준다 (AI 요약이 아니라 초록 문장을 그대로 골라 씀).

매일 메일의 카드에 쓴다. 꼭 볼 논문의 요약은 Claude 가 따로 쓴다 (review.py).

  - 구조화된 초록(BACKGROUND: … RESULTS: … CONCLUSIONS: …)은 그 구분을 그대로 쓴다.
  - 그 밖에는 문장을 나눠, 끝 쪽의 'Together, …' 같은 문장을 결론으로 고른다.
    'Here we …' 같은 문장 앞은 배경이라 그 가운데 연구의 빈틈(However, … remain unclear)을 말하는 문장을 배경으로,
    그 뒤에서 'We found …', '… is required for …' 같은 결과 문장(내 관심사 용어가 나오면 조금 앞세움)을 주요 결과로 고른다.
  - 'X is freely available at https://…' 처럼 공개 위치만 알리는 문장은 고르지 않는다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

MAX_RESULTS = 3

# 마침표 뒤에서 문장을 끊지 않는 약어 (C. elegans 처럼 한 글자 약어도 끊지 않음)
_ABBREV = {"e.g", "i.e", "al", "fig", "figs", "vs", "approx", "ca", "no", "nos", "dr", "st", "sp", "spp", "cf",
           "resp", "etc", "ref", "refs", "eq", "vol", "ed", "var", "subsp", "nov", "inc", "ltd", "jr", "mr", "ms"}
_BOUNDARY = re.compile(r"[.!?][\"'”’)\]]*\s+")
# 대문자·숫자, prg-1 같은 선충 유전자, piRNA·mRNA·piRTarBase2 처럼 소문자로 시작해 대문자·숫자가 섞인 낱말, 그리스 문자
_NEXT_STARTS_SENTENCE = re.compile(r"[\"'“‘(\[]?(?:[A-Z0-9α-ωΑ-Ω]|[a-z]{2,8}-\d|[a-z]{1,8}[A-Z0-9])")

_LABELS = {
    "background": ("BACKGROUND", "INTRODUCTION", "CONTEXT", "RATIONALE", "PURPOSE", "OBJECTIVE", "OBJECTIVES", "AIM",
                   "AIMS", "MOTIVATION", "PROBLEM"),
    "results": ("RESULTS", "RESULT", "FINDINGS", "MAIN RESULTS", "OBSERVATIONS"),
    "conclusion": ("CONCLUSION", "CONCLUSIONS", "INTERPRETATION", "SIGNIFICANCE", "DISCUSSION", "IMPLICATIONS",
                   "CONCLUSIONS AND RELEVANCE", "SUMMARY"),
}
_LABEL_LINE = re.compile(r"^([A-Z][A-Za-z ,&/]{2,40}):\s*(.*)$")

_CONCLUSION = re.compile(
    r"^(?:together|collectively|taken together|altogether|in summary|in conclusion|overall|thus|therefore|"
    r"these (?:results|findings|data|observations|studies)|our (?:results|findings|data|work|study)|"
    r"this (?:study|work)|we propose|we conclude)\b"
    r"|\b(?:these|our) (?:results|findings|data|observations) (?:suggest|indicate|reveal|demonstrate|show|highlight|"
    r"establish|support|uncover|provide|identify|define|point)"
    r"|\bwe (?:propose|conclude)\b",
    re.IGNORECASE,
)
# 이 문장부터 '이번 연구'가 시작된다 (앞 문장들은 배경)
_PIVOT = re.compile(
    r"^(?:here|in this (?:study|work|paper|report)|in the present study|in the current study)\b"
    r"|\bhere,? (?:using [^,]+, )?we\b"
    r"|^to (?:address|test|investigate|explore|examine|understand|overcome|fill|determine|identify|dissect|resolve)\b.*\bwe\b"
    r"|^we (?:now |here )?(?:show|report|present|identify|describe|developed|introduce|demonstrate)\b",
    re.IGNORECASE,
)
# 연구의 빈틈을 말하는 배경 문장
_GAP = re.compile(
    r"\b(?:however|although|whereas|despite|yet|remains?|remained|unclear|unknown|elusive|poorly understood|"
    r"little is known|lack(?:s|ing)?|limit(?:ed|s|ation|ations)|challeng(?:e|es|ing)|not (?:well |fully )?understood|"
    r"open question|previously)\b",
    re.IGNORECASE,
)
_RESULT_STRONG = re.compile(
    r"\bwe (?:also |further |then |additionally )?(?:show|find|found|demonstrate|identify|identified|reveal|revealed|"
    r"report|observe|observed|uncover|uncovered|discover|discovered|establish|established|elucidate|elucidated|"
    r"recapitulate|recapitulated)\b"
    r"|\b(?:results?|data|analyses|analysis|experiments?|structures?|sequencing|screens?|imaging|profiling)\b"
    r"(?: \w+)? (?:show|showed|shows|reveal|revealed|reveals|indicate|indicated|demonstrate|demonstrated|uncovered)\b"
    r"|\b(?:is|are|was|were) (?:required|necessary|sufficient|essential|dispensable)\b"
    r"|\b(?:led|leads|lead|leading) to\b|\bresult(?:s|ed)? in\b"
    r"|\b(?:exhibit(?:s|ed)?|display(?:s|ed)?|showed|rescued?|abolish(?:es|ed)?|disrupt(?:s|ed)?|impair(?:s|ed)?)\b",
    re.IGNORECASE,
)
_RESULT_WEAK = re.compile(
    r"^(?:notably|importantly|interestingly|strikingly|surprisingly|remarkably|finally|furthermore|moreover|"
    r"in addition|additionally|specifically|in contrast|conversely|consistently|unexpectedly)\b"
    r"|\bwe (?:present|characteri[sz]ed?|map(?:ped)?|determined?|define[d]?)\b",
    re.IGNORECASE,
)
_BACKGROUND = re.compile(
    r"^(?:previously|although|while|despite|however)\b|\bwe (?:have )?previously\b"
    r"|\b(?:remains?|remained|is|are|was|were) (?:largely |still |poorly |not )?"
    r"(?:unclear|unknown|elusive|poorly understood|understudied|unexplored)\b",
    re.IGNORECASE,
)
# 'X is freely available at https://…' 처럼 공개 위치만 알리는 문장, 또는 그런 꼬리 구절
_AVAILABLE_ONLY = re.compile(
    r"^(?:\S+ ){0,7}?(?:is|are) (?:now |freely |publicly |openly )?(?:available|accessible)\b|^availability\b",
    re.IGNORECASE,
)
_AVAILABLE_TAIL = re.compile(
    r",?\s+(?:and|which) (?:is|are) (?:now |freely |publicly |openly )?(?:available|accessible)"
    r"(?: (?:at|from|on|via|through) \S+)?\s*(?=\.?$)",
    re.IGNORECASE,
)


@dataclass
class AbstractView:
    conclusion: str = ""
    background: str = ""
    results: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.conclusion or self.background or self.results)


def split_sentences(text: str) -> list[str]:
    text = " ".join((text or "").split())
    out, start = [], 0
    for m in _BOUNDARY.finditer(text):
        end = m.end()
        piece = text[start:m.start() + 1]
        last = piece.split()[-1] if piece.split() else ""
        token = last.rstrip(".!?").lstrip("([\"'").lower()
        if text[m.start()] == "." and (len(token) <= 1 or token in _ABBREV or re.fullmatch(r"[a-z](?:\.[a-z])+", token)):
            continue
        if not _NEXT_STARTS_SENTENCE.match(text, end):
            continue
        out.append(text[start:end].strip())
        start = end
    rest = text[start:].strip()
    if rest:
        out.append(rest)
    return out


def _structured(text: str) -> dict[str, list[str]] | None:
    parts: dict[str, list[str]] = {}
    found = False
    for line in (text or "").split("\n"):
        m = _LABEL_LINE.match(line.strip())
        if not m:
            if parts:
                parts.setdefault("other", []).append(line.strip())
            continue
        label = m.group(1).strip().upper()
        kind = next((k for k, names in _LABELS.items() if label in names), "other")
        found = found or kind != "other"
        parts.setdefault(kind, []).append(m.group(2).strip())
    return parts if found else None


def _tidy(sentence: str) -> str:
    """문장 끝의 '…, and is available at https://…' 같은 공개 위치 구절을 뗀다."""
    out = _AVAILABLE_TAIL.sub("", sentence).rstrip()
    if out != sentence.rstrip() and not out.endswith((".", "!", "?")):
        out += "."
    return out


def abstract_view(text: str, max_results: int = MAX_RESULTS,
                  relevance: Optional[Callable[[str], int]] = None) -> AbstractView:
    """relevance: 문장에 내 관심사 용어가 몇 개 나오는지 세는 함수. 주요 결과를 고를 때 그런 문장을 조금 앞세운다."""
    text = (text or "").strip()
    if not text:
        return AbstractView()
    parts = _structured(text)
    if parts:
        concl = split_sentences(" ".join(parts.get("conclusion", [])))
        back = split_sentences(" ".join(parts.get("background", [])))
        res = split_sentences(" ".join(parts.get("results", [])))
        if concl or res:
            return AbstractView(conclusion=" ".join(concl[:2]), background=back[0] if back else "",
                                results=res[:max_results])
        text = " ".join(" ".join(v) for v in parts.values())

    s = [x for x in split_sentences(text) if not _AVAILABLE_ONLY.search(x)] or split_sentences(text)
    if len(s) == 1:
        return AbstractView(conclusion=_tidy(s[0]))
    if len(s) == 2:
        return AbstractView(background=s[0], conclusion=_tidy(s[1]))

    # 결론: 끝 세 문장 가운데 'Together, …' 같은 문장, 없으면 마지막 문장
    ci = next((i for i in range(len(s) - 1, max(len(s) - 4, 0), -1) if _CONCLUSION.search(s[i])), len(s) - 1)
    # 이번 연구가 시작되는 문장 ('Here we …'). 그 앞은 배경이라 주요 결과로 고르지 않는다
    pivot = next((i for i in range(ci) if _PIVOT.search(s[i])), None)
    if pivot is not None and pivot > 0:
        before = list(range(pivot))
        bi = next((i for i in reversed(before) if _GAP.search(s[i])), 0)  # 연구의 빈틈을 말하는 문장이 배경으로 낫다
        pool = list(range(pivot, ci))
    else:
        bi = 0 if pivot != 0 else None
        pool = [i for i in range(ci) if i != bi]

    def score(i: int) -> int:
        sent = s[i]
        val = 2 * bool(_RESULT_STRONG.search(sent)) + bool(_RESULT_WEAK.search(sent))
        if _BACKGROUND.search(sent):
            val -= 3
        if relevance:
            val += min(1, relevance(sent))
        return val

    ranked = sorted(pool, key=lambda i: (-score(i), i))
    pick = [i for i in ranked if score(i) >= 0][:max_results] or ranked[:max_results]
    return AbstractView(conclusion=_tidy(s[ci]), background=s[bi] if bi is not None else "",
                        results=[s[i] for i in sorted(pick)])
