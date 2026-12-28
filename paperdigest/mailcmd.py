"""메일 창구: 받은 메일 본문에서 명령을 읽는다 (규칙으로만 읽고, AI 는 쓰지 않는다).

한 줄에 '이름: 값' 으로 적는다. 이름은 한국어·영어 모두 되고, 빈칸·대소문자는 가리지 않는다.

  키워드: piRNA, PRG-1 (함께: elegans)    관심사에 더하기 (쉼표로 나눈 것마다 한 줄, (함께: …) 는 모두에 붙음)
  묶음: 핵 RNAi: NRDE-2, HRDE-1 (함께: elegans)   이름 붙인 키워드 한 줄 (같은 뜻의 말 묶음)
  저자: Craig C. Mello, René F. Ketting
  주제: piRNA biogenesis                   주제·주장은 한 줄에 하나 (여러 개면 아래 줄에 '- ')
  주장: piRNAs recognize targets through imperfect base-pairing
  제외: cancer, plant (예외: germline)
  빼기: PIWI, Craig C. Mello               관심사에서 지우기 ('키워드 빼기: …' 처럼 칸을 정해도 됨)
  찾기: piRNA, aging                       저장하지 않고 지금 찾아보기 (쉼표로 나눈 말이 모두 들어간 논문)
  기간: 60일                               이번에 찾아볼 기간 (기본 30일, 최대 365일)
  테마: piRNA 경로                         테마로 나눈 관심사에서 고칠 테마
  관심사 / 도움말                          (한 줄에 이 낱말만) 지금 관심사 보기 / 쓰는 법

답장 메일이면 인용된 원래 메일(> 로 시작하는 줄, 'On … wrote:' 아래)은 읽지 않는다.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from email.message import EmailMessage

MAX_DAYS = 365
DEFAULT_DAYS = 30
MAX_ITEM_CHARS = 300
MAX_ITEMS = 40          # 메일 하나에서 받는 항목 수
MAX_SEARCHES = 3        # 메일 하나에서 받는 '찾기' 수
SENTENCE_WORDS = 4      # 찾기에서 낱말이 이만큼 이상인 덩어리는 문장으로 찾기 (lookup.py)

LIST_SECTIONS = ("keywords", "authors", "topics", "claims", "exclude")
SECTION_KO = {"keywords": "키워드", "authors": "주목 저자", "topics": "연구 주제", "claims": "연구 주장", "exclude": "제외어"}

_ADD = {
    "keywords": ("키워드", "검색어", "keyword", "keywords", "kw"),
    "groups": ("묶음", "키워드묶음", "주제어묶음", "group", "groups"),
    "authors": ("저자", "주목저자", "관심저자", "author", "authors"),
    "topics": ("주제", "연구주제", "topic", "topics"),
    "claims": ("주장", "연구주장", "가설", "claim", "claims", "hypothesis", "hypotheses"),
    "exclude": ("제외", "제외어", "빼는말", "exclude", "excludes", "exclusion"),
}
LABELS: dict[str, tuple[str, str]] = {w: ("add", sec) for sec, words in _ADD.items() for w in words}
LABELS.update({w: ("remove", "") for w in ("빼기", "삭제", "지우기", "제거", "remove", "delete")})
LABELS.update({w: ("search", "") for w in ("찾기", "검색", "찾아줘", "찾아", "search", "find")})
LABELS.update({w: ("period", "") for w in ("기간", "period", "days")})
LABELS.update({w: ("theme", "") for w in ("테마", "theme")})
_ADD_SUFFIX = ("추가", "더하기", "넣기", "add")
_REMOVE_SUFFIX = ("빼기", "삭제", "지우기", "제거", "remove", "delete")

WORDS = {"관심사": "show", "관심사보기": "show", "지금관심사": "show", "보기": "show", "목록": "show", "show": "show",
         "list": "show", "도움말": "help", "사용법": "help", "쓰는법": "help", "help": "help"}

_LABEL_LINE = re.compile(r"^(?P<label>[^:：=\n]{1,24}?)\s*[:：=]\s*(?P<value>.*)$")
_BULLET = re.compile(r"^(?:[-*+•·▪◦]|\d{1,2}[.)])\s+(?P<item>.*)$")
_PERIOD = re.compile(r"^(\d{1,4})(일|days?|d|주|weeks?|w|개월|달|months?|m|년|years?|y)?$", re.I)
_PERIOD_UNIT = {"일": 1, "day": 1, "days": 1, "d": 1, "주": 7, "week": 7, "weeks": 7, "w": 7, "개월": 30, "달": 30,
                "month": 30, "months": 30, "m": 30, "년": 365, "year": 365, "years": 365, "y": 365}
_COND_TAIL = re.compile(r"\s*[(（]\s*(?P<kind>함께|with|예외|except|unless)\s*[:：][^()（）]*[)）]\s*$", re.I)
# Europe PMC 검색식처럼 쓴 것 (대문자 AND/OR/NOT, 필드 이름, 괄호)
_QUERY_SYNTAX = re.compile(r"\b(?:AND|OR|NOT)\b|\b[A-Z_]{3,}:|[()]")

# 답장에 붙는 원래 메일의 시작 (여기부터 아래는 읽지 않는다)
_QUOTE_START = re.compile(
    r"^(?:On\b.{0,300}\bwrote:?|.{0,200}님이 작성:|\d{4}[.년/-]\s*\d{1,2}[.월/-]\s*\d{1,2}.{0,200}(?:작성|wrote):?|"
    r"-{2,}\s*(?:Original Message|Forwarded message|원본 메일|원본 메시지|전달된 메일|전달된 메시지)\s*-{2,}|"
    r"_{5,}|From:\s.+|보낸\s?사람\s*:.+|Sent from my .+|iPhone에서 보냄|Galaxy에서 보냄)\s*$", re.I)
_SIGNATURE = re.compile(r"^--\s*$")


@dataclass
class Command:
    action: str            # add | remove | search
    section: str = ""      # add: keywords/groups/authors/topics/claims/exclude, remove: 칸 (비면 모든 칸)
    values: list[str] = field(default_factory=list)
    line: str = ""         # 메일에 적힌 줄 (답장에 그대로 보여 줌)


@dataclass
class Request:
    commands: list[Command] = field(default_factory=list)
    days: int | None = None
    theme: str | None = None
    show: bool = False
    help: bool = False
    problems: list[str] = field(default_factory=list)

    @property
    def adds(self) -> list[Command]:
        return [c for c in self.commands if c.action == "add"]

    @property
    def removes(self) -> list[Command]:
        return [c for c in self.commands if c.action == "remove"]

    @property
    def searches(self) -> list[Command]:
        return [c for c in self.commands if c.action == "search"]

    @property
    def changes(self) -> bool:
        return bool(self.adds or self.removes)

    @property
    def empty(self) -> bool:
        return not (self.commands or self.show or self.help)

    @property
    def period_days(self) -> int:
        return self.days or DEFAULT_DAYS


# --------------------------------------------------------------------------- 본문 꺼내기


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ").replace("　", " ")
    return re.sub(r"[​-‏⁠﻿]", "", text)


def html_to_text(markup: str) -> str:
    """HTML 메일 → 글. 답장에 인용된 부분(gmail_quote, blockquote)은 버린다."""
    s = re.split(r"<div[^>]*class=\"[^\"]*(?:gmail_quote|gmail_attr)|<blockquote|<div[^>]*id=\"(?:appendonsend|divRplyFwdMsg)",
                 markup, maxsplit=1, flags=re.I)[0]
    s = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", "", s)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|li|tr|h[1-6])\s*>", "\n", s)
    s = re.sub(r"(?i)<li\b[^>]*>", "\n- ", s)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s)


def body_text(msg: EmailMessage) -> str:
    """메일에서 사람이 쓴 글: 일반 글(text/plain)이 있으면 그것, 없으면 HTML 을 글로."""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, UnicodeDecodeError):
        content = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        content = html_to_text(content)
    return _norm(content)


def strip_quoted(text: str) -> str:
    """답장의 인용 부분과 서명을 뗀다."""
    out = []
    for line in _norm(text).split("\n"):
        s = line.strip()
        if _QUOTE_START.match(s) or _SIGNATURE.match(line):
            break
        if s.startswith(">"):
            continue
        out.append(line.rstrip())
    return "\n".join(out).strip()


def clean_subject(subject: str) -> str:
    """'Re: Fwd: 답장: …' 머리를 뗀다."""
    s = _norm(subject).strip()
    while True:
        new = re.sub(r"^(?:re|fw|fwd|aw|sv|답장|회신|전달)\s*(?:\[\d+\])?\s*[:：]\s*", "", s, flags=re.I)
        if new == s:
            return s
        s = new


# --------------------------------------------------------------------------- 명령 읽기


def _norm_label(label: str) -> str:
    return re.sub(r"[\s_\-·.]+", "", unicodedata.normalize("NFKC", label)).lower()


def _label_of(label: str) -> tuple[str, str] | None:
    key = _norm_label(label)
    if key in LABELS:
        return LABELS[key]
    for suffix in _REMOVE_SUFFIX:          # '키워드 빼기', '저자 삭제'
        base = key[:-len(suffix)]
        if key.endswith(suffix) and base in LABELS and LABELS[base][0] == "add":
            sec = LABELS[base][1]
            return "remove", "keywords" if sec == "groups" else sec
    for suffix in _ADD_SUFFIX:             # '키워드 추가'
        base = key[:-len(suffix)]
        if key.endswith(suffix) and base in LABELS and LABELS[base][0] == "add":
            return LABELS[base]
    return None


def _word_of(line: str) -> str | None:
    s = line.strip()
    if s in ("?", "？"):
        return "help"
    return WORDS.get(_norm_label(s.strip("!.。?？").strip() or s))


def clean_item(item: str) -> str:
    """한 항목: 앞뒤 빈칸·따옴표·백틱을 떼고, 관심사.md 를 깨뜨리는 머리 글자(#, >, -)를 뺀다."""
    s = " ".join(item.replace("<!--", " ").replace("-->", " ").split()).strip().strip("`").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“”‘’":
        s = s[1:-1].strip()
    s = s.strip("“”‘’").strip()
    s = s.lstrip("#>-*+ ").strip()
    return s[:MAX_ITEM_CHARS]


def split_top(text: str) -> list[str]:
    """괄호 밖의 쉼표·세미콜론으로 나눈다 ('PRG-1 (함께: a, b)' 의 괄호 안 쉼표는 그대로)."""
    out, cur, depth = [], "", 0
    for ch in text:
        if ch in "(（":
            depth += 1
        elif ch in ")）":
            depth = max(0, depth - 1)
        if depth == 0 and ch in ",，;；、":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [x.strip() for x in out if x.strip()]


def _tail(text: str) -> tuple[str, str]:
    """끝의 (함께: …)/(예외: …) 를 뗀다. → (앞부분, 꼬리)."""
    m = _COND_TAIL.search(text)
    return (text[:m.start()].strip(), m.group(0).strip()) if m else (text.strip(), "")


def split_values(section: str, text: str) -> list[str]:
    """한 줄의 값 → 관심사.md 에 넣을 항목들.

    키워드·저자: 쉼표로 나눈 것마다 한 항목, 끝의 (함께: …) 는 모든 항목에 붙인다.
    제외어·묶음: 한 줄 그대로 (쉼표는 같은 줄 안의 여러 말). 주제·주장: 한 줄 그대로."""
    text = text.strip()
    if not text:
        return []
    if section in ("keywords", "authors"):
        head, tail = _tail(text)
        parts = split_top(head)
        if section == "authors":   # 'Mello, Craig C.' 처럼 '성, 이름' 으로 쓴 것은 한 사람 → 'Craig C. Mello'
            merged: list[str] = []
            for c in parts:
                if merged and " " not in merged[-1] and re.fullmatch(r"(?:[A-Z][a-z]+\s+)*(?:[A-Z]\.?\s*){1,3}", c):
                    merged[-1] = f"{c.strip()} {merged[-1]}"
                else:
                    merged.append(c)
            parts = merged
        return [x for x in (clean_item(f"{p} {tail}".strip()) for p in parts) if x]
    return [x for x in [clean_item(text)] if x]


def search_terms(value: str) -> list[str]:
    """찾기 값 → 모두 들어가야 하는 말들. Europe PMC 검색식처럼 썼으면 통째로 하나.

    쉼표가 있으면 쉼표 사이를 한 덩어리로, 없으면 빈칸으로 나눈 낱말 하나하나로 (낱말이 SENTENCE_WORDS 개 이상이면
    통째로 한 문장). 따옴표로 묶은 구절은 한 덩어리. 네 낱말 이상인 덩어리는 lookup 이 '문장으로 찾기'를 한다."""
    value = value.strip()
    if not value:
        return []
    if is_query(value):
        return [value[:MAX_ITEM_CHARS]]
    quoted = re.findall(r"[\"“”]([^\"“”]+)[\"“”]", value)
    rest = re.sub(r"[\"“”][^\"“”]+[\"“”]", " ", value)
    if re.search(r"[,，;；、]", rest):
        chunks = re.split(r"[,，;；、]", rest)
    elif len(rest.split()) >= SENTENCE_WORDS:
        chunks = [rest]
    else:
        chunks = rest.split()
    seen, terms = set(), []
    for t in [clean_item(q) for q in quoted] + [clean_item(c) for c in chunks]:
        if re.search(r"\w", t) and t.lower() not in seen:
            seen.add(t.lower())
            terms.append(t)
    return terms


def is_query(value: str) -> bool:
    return bool(_QUERY_SYNTAX.search(value))


def parse_days(value: str) -> int | None:
    m = _PERIOD.match(value.strip().replace(" ", "").lower())
    if not m:
        return None
    n = int(m.group(1)) * _PERIOD_UNIT.get((m.group(2) or "일").lower(), 1)
    return max(1, min(MAX_DAYS, n))


def parse_request(subject: str, text: str) -> Request:
    """메일 제목과 본문에서 명령을 읽는다."""
    req = Request()
    lines = []
    subj = clean_subject(subject)
    m = _LABEL_LINE.match(subj)
    if subj and ((m and _label_of(m.group("label"))) or _word_of(subj)):
        lines.append(subj)    # 제목에 '찾기: …' 처럼 적어도 됨
    lines += strip_quoted(text).split("\n")

    current: Command | None = None   # 아래 줄의 '- 항목' 을 받을 명령
    open_block = False               # 값 없이 '주장:' 만 적은 줄 다음이면 글머리표 없는 줄도 항목
    for raw in lines:
        line = raw.strip()
        if not line:
            open_block = False
            if current is not None and not current.values:
                current = None
            continue
        bullet = _BULLET.match(line)
        candidate = bullet.group("item") if bullet else line
        m = _LABEL_LINE.match(candidate)
        kind = _label_of(m.group("label")) if m else None
        if current is not None and kind is None and (bullet or (open_block and _word_of(line) is None)):
            _add_values(current, candidate)
            continue
        if kind is None:
            word = _word_of(candidate)
            if word == "show":
                req.show = True
            elif word == "help":
                req.help = True
            current, open_block = None, False
            continue
        action, section = kind
        value = m.group("value").strip()
        if action == "period":
            days = parse_days(value)
            if days is None:
                req.problems.append(f"'{line}': 기간은 '30일', '2주', '3개월', '1년' 처럼 적어 주세요 (최대 {MAX_DAYS}일).")
            else:
                req.days = days
            current, open_block = None, False
            continue
        if action == "theme":
            req.theme = clean_item(value) or None
            current, open_block = None, False
            continue
        current = Command(action, section, [], line)
        req.commands.append(current)
        _add_values(current, value)
        open_block = not value
    for c in [c for c in req.commands if not c.values]:
        req.commands.remove(c)
        req.problems.append(f"'{c.line}': 값이 없어 건너뛰었습니다.")
    total = 0
    for c in req.commands:
        room = max(0, MAX_ITEMS - total)
        if len(c.values) > room:
            req.problems.append(f"'{c.line}': 한 메일에 {MAX_ITEMS}개까지만 받아 나머지는 건너뛰었습니다.")
            c.values = c.values[:room]
        total += len(c.values)
    req.commands = [c for c in req.commands if c.values]
    searches = [c for c in req.commands if c.action == "search"]
    for c in searches[MAX_SEARCHES:]:
        req.commands.remove(c)
        req.problems.append(f"'{c.line}': 찾기는 한 메일에 {MAX_SEARCHES}번까지라 건너뛰었습니다.")
    return req


def _add_values(cmd: Command, text: str) -> None:
    if cmd.action == "search":
        cmd.values += search_terms(text)
    elif cmd.action == "remove":
        cmd.values += [x for x in (clean_item(c) for c in split_top(text)) if x]
    else:
        cmd.values += split_values(cmd.section, text)


HELP_INTRO = "메일 본문에 한 줄에 하나씩 '이름: 값' 으로 적어 이 주소로 보내면, 그대로 고치거나 찾아서 답장으로 알려 드립니다."
HELP_ITEMS = [
    ("키워드: piRNA, PRG-1 (함께: elegans)", "관심사에 키워드 더하기. 쉼표로 여러 개, (함께: …) 는 그 말이 같이 나올 때만 걸리게"),
    ("묶음: 핵 RNAi: NRDE-2, HRDE-1 (함께: elegans)", "같은 뜻의 말을 이름 붙여 한 줄로 (메일에서 그 이름으로 묶임)"),
    ("저자: Craig C. Mello, Julie M. Claycomb", "주목 저자 더하기 (이름을 온전히 적으면 동명이인을 거름)"),
    ("주제: piRNA biogenesis and loading", "연구 주제 더하기 (한 줄에 하나)"),
    ("주장: piRNAs recognize targets through imperfect base-pairing", "연구 주장·가설 더하기 (관심사 점수와 Claude 평가 기준이 됨)"),
    ("제외: cancer, tumor (예외: germline)", "이 말이 있는 논문 빼기 ((예외: …) 가 같이 있으면 빼지 않음)"),
    ("빼기: PIWI, Craig C. Mello", "관심사에서 지우기 ('키워드 빼기:' 처럼 칸을 정해도 됨)"),
    ("찾기: piRNA, aging", "관심사는 그대로 두고 지금 찾아보기 (쉼표로 나눈 말이 모두 들어간 논문)"),
    ("찾기: piRNAs silence transposons in aging germlines", "네 낱말 이상이면 문장으로 찾기 (그 문장과 가까운 논문 순)"),
    ("기간: 90일", "찾아볼 기간 (기본 30일, '2주'·'3개월'·'1년'도 됨, 최대 1년)"),
    ("테마: 미토파지", "관심사를 테마로 나눴으면 고칠 테마"),
    ("관심사", "지금 관심사 보기 (한 줄에 이 낱말만)"),
    ("도움말", "이 안내 다시 받기"),
]
HELP_NOTES = [
    "여러 개를 적을 때는 '주장:' 다음 줄부터 '- ' 로 시작해 한 줄에 하나씩 적어도 됩니다.",
    "답장 메일에 써서 보내도 됩니다 (인용된 원래 메일은 읽지 않음). 제목에 '찾기: …' 를 적어도 됩니다.",
    "고친 관심사는 다음 자동 실행부터 매일·정기 메일에 반영됩니다.",
]
HELP = "\n".join([HELP_INTRO, ""] + [f"{ex}\n    {what}" for ex, what in HELP_ITEMS] + [""] + HELP_NOTES) + "\n"
