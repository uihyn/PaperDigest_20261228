"""관심사.md 를 프로그램이 고친다 (메일 창구의 '키워드: …', '빼기: …').

사람이 쓴 파일이라 모양을 그대로 둔다: 해당 제목(## 키워드 등) 아래 마지막 항목 다음에 '- 항목' 줄을 넣고,
지울 때는 그 줄(또는 줄 안의 그 말)만 지운다. 설명 줄(>)과 순서, 빈 줄은 건드리지 않는다.
제목이 없으면 그 영역 끝에 새 제목을 만든다. 테마로 나눈 파일에 더할 때는 어느 테마인지 정해야 한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .interests import _BLANK_ITEM, _ITEM, _NAMED, _THEME, _cond, _norm, _section_of, split_list
from .mailcmd import LIST_SECTIONS, SECTION_KO
from .match import AuthorPattern

COMMON_WORDS = ("공통", "전체", "모두", "common", "all")


class EditError(ValueError):
    pass


@dataclass
class Edit:
    """고친 결과 (답장에 보여 줌). 칸 이름 → 항목."""
    added: dict[str, list[str]] = field(default_factory=dict)
    duplicates: dict[str, list[str]] = field(default_factory=dict)
    removed: dict[str, list[str]] = field(default_factory=dict)
    not_found: list[str] = field(default_factory=list)
    themes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)

    def _theme(self, name: str) -> None:
        if name and name not in self.themes:
            self.themes.append(name)


def _parts(section: str, item: str) -> tuple[str, list[str], str]:
    """항목 줄 → (이름, 말들, 꼬리 조건). 키워드·제외어는 말 목록, 저자·주제·주장은 통째로 하나."""
    if section not in ("keywords", "exclude"):
        rest, _, _ = _cond(item) if section == "authors" else (item, None, [])
        return "", [rest.strip()], item[len(rest):].strip() if section == "authors" else ""
    rest, kind, words = _cond(item)
    tail = item[len(rest):].strip() if kind else ""
    name = ""
    m = _NAMED.match(rest) if section == "keywords" else None
    if m:
        name, rest = m.group("name").strip(), m.group("terms")
    return name, split_list(rest), tail


def _same_author(a: str, b: str) -> bool:
    pa, pb = AuthorPattern.parse(a), AuthorPattern.parse(b)
    if not pa.last or pa.last != pb.last:
        return False
    ia, ib = pa.initials, pb.initials
    if not ia or not ib:
        return True
    if ia[0] != ib[0] or (len(ia) >= 2 and len(ib) >= 2 and ia[:2] != ib[:2]):
        return False
    return not (pa.first and pb.first and pa.first != pb.first)


def _same_text(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    return na == nb or (len(na) >= 15 and nb.startswith(na))


@dataclass
class _Section:
    key: str
    heading: int     # 제목 줄 번호 (0부터)
    end: int         # 다음 제목 줄 (또는 영역 끝)


class InterestsDoc:
    def __init__(self, text: str):
        self.newline_end = text.endswith("\n")
        self.lines = text.split("\n")
        if self.newline_end:
            self.lines.pop()

    @property
    def text(self) -> str:
        return "\n".join(self.lines) + ("\n" if self.newline_end else "")

    # ------------------------------------------------------------------ 구조

    def _comment_lines(self) -> set[int]:
        inside, out = False, set()
        for i, line in enumerate(self.lines):
            if inside or "<!--" in line:
                out.add(i)
            if "<!--" in line and "-->" not in line.split("<!--", 1)[1]:
                inside = True
            elif inside and "-->" in line:
                inside = False
        return out

    def theme_heads(self) -> list[tuple[str, int]]:
        skip = self._comment_lines()
        out = []
        for i, line in enumerate(self.lines):
            m = _THEME.match(line.strip()) if i not in skip else None
            if m:
                out.append((m.group("name").strip().strip("`'\""), i))
        return out

    def regions(self) -> list[tuple[str, int, int]]:
        """[(테마 이름('' = 공통), 시작 줄, 끝 줄(포함 안 함))]."""
        heads = self.theme_heads()
        out = [("", 0, heads[0][1] if heads else len(self.lines))]
        for n, (name, start) in enumerate(heads):
            end = heads[n + 1][1] if n + 1 < len(heads) else len(self.lines)
            out.append((name, start, end))
        return out

    def theme_names(self) -> list[str]:
        return [name for name, _ in self.theme_heads()]

    def region(self, theme: str | None) -> tuple[str, int, int]:
        regions = self.regions()
        names = [r[0] for r in regions[1:]]
        if not names:
            if theme and _norm(theme) not in COMMON_WORDS:
                raise EditError(f"관심사를 테마로 나누지 않았는데 '테마: {theme}' 를 적었습니다. '테마:' 줄을 빼고 다시 보내 주세요.")
            return regions[0]
        if not theme:
            raise EditError("관심사가 테마로 나뉘어 있어 어느 테마에 더할지 정해야 합니다. "
                            f"'테마: 이름' 줄을 함께 보내 주세요 (테마: {', '.join(names)} / 모든 테마에 넣으려면 '테마: 공통').")
        if _norm(theme) in COMMON_WORDS:
            return regions[0]
        for r in regions[1:]:
            if _norm(r[0]) == _norm(theme):
                return r
        raise EditError(f"'{theme}' 테마가 없습니다 (있는 테마: {', '.join(names)}).")

    def sections(self, start: int, end: int) -> list[_Section]:
        skip = self._comment_lines()
        heads = [i for i in range(start, end) if i not in skip and self.lines[i].strip().startswith("#")]
        out = []
        for n, h in enumerate(heads):
            s = self.lines[h].strip()
            stop = heads[n + 1] if n + 1 < len(heads) else end
            if s.startswith("##") and not s.startswith("###"):
                key = _section_of(s.lstrip("#").strip())
                if key == "groups":
                    key = "keywords"
                if key:
                    out.append(_Section(key, h, stop))
        return out

    def items(self, sec: _Section) -> list[tuple[int, str]]:
        """[(줄 번호, 항목)]: interests.parse 가 읽는 것과 같은 줄."""
        skip = self._comment_lines()
        out = []
        for i in range(sec.heading + 1, sec.end):
            s = self.lines[i].strip()
            if i in skip or not s or s.startswith(">") or re.fullmatch(r"[-*_]{3,}", s) or _BLANK_ITEM.fullmatch(s):
                continue
            item = _ITEM.sub("", s, count=1).strip()
            if item:
                out.append((i, item))
        return out

    # ------------------------------------------------------------------ 같은 항목

    def _duplicate(self, section: str, value: str, existing: list[str]) -> bool:
        name, terms, _ = _parts(section, value)
        for e in existing:
            if _norm(e) == _norm(value):
                return True
            if section == "authors" and _same_author(terms[0], _parts(section, e)[1][0]):
                return True
            if section in ("keywords", "exclude"):
                en, et, _ = _parts(section, e)
                if (name and en and _norm(name) == _norm(en)) or \
                        (not name and {_norm(t) for t in terms} <= {_norm(t) for t in et}):
                    return True
            if section in ("topics", "claims") and _same_text(value, e):
                return True
        return False

    # ------------------------------------------------------------------ 더하기

    def add(self, section: str, values: list[str], theme: str | None = None, edit: Edit | None = None) -> Edit:
        """section: keywords/groups/authors/topics/claims/exclude."""
        edit = edit or Edit()
        target = "keywords" if section == "groups" else section
        if target not in LIST_SECTIONS:
            raise EditError(f"알 수 없는 칸: {section}")
        name, start, end = self.region(theme)
        secs = [s for s in self.sections(start, end) if s.key == target]
        existing = [it for s in secs for _, it in self.items(s)]
        new: list[str] = []
        for v in values:
            if self._duplicate(target, v, existing + new):
                edit.duplicates.setdefault(target, []).append(v)
            else:
                new.append(v)
        if not new:
            return edit
        bullets = [f"- {v}" for v in new]
        if secs:
            sec = secs[0]
            items = self.items(sec)
            if items:
                at, block = items[-1][0] + 1, bullets
            else:
                at = sec.heading + 1
                for i in range(sec.heading + 1, sec.end):     # 설명 줄(>) 다음에 (빈칸 줄 '- ' 보다는 앞에)
                    if self.lines[i].strip() and not _BLANK_ITEM.fullmatch(self.lines[i].strip()):
                        at = i + 1
                block = bullets
            if at < len(self.lines) and self.lines[at].strip().startswith("#"):
                block = block + [""]
        else:
            at = end
            while at > start and not self.lines[at - 1].strip():
                at -= 1
            block = ["", f"## {SECTION_KO[target]}"] + bullets
            if at < len(self.lines):
                block = block + [""]
        self.lines[at:at] = block
        edit.added.setdefault(target, []).extend(new)
        edit._theme(name)
        return edit

    # ------------------------------------------------------------------ 빼기

    def remove(self, values: list[str], section: str = "", theme: str | None = None, edit: Edit | None = None) -> Edit:
        """values 와 같은 항목을 지운다. 키워드·제외어 줄에 말이 여럿이면 그 말만 뺀다.
        section 이 비면 모든 목록 칸에서, theme 이 비면 모든 테마에서."""
        edit = edit or Edit()
        for v in values:
            hit = False
            while True:
                found = self._find(v, section, theme)
                if found is None:
                    break
                i, key, item, name, removed, rest = found
                if rest is None:
                    del self.lines[i]
                else:
                    self.lines[i] = self.lines[i][:self.lines[i].rindex(item)] + rest
                edit.removed.setdefault(key, []).append(removed)
                edit._theme(name)
                hit = True
            if not hit:
                edit.not_found.append(v)
        return edit

    def _find(self, v: str, section: str, theme: str | None):
        regions = [self.region(theme)] if theme else self.regions()
        for name, start, end in regions:
            for sec in self.sections(start, end):
                if sec.key not in LIST_SECTIONS or (section and sec.key != section):
                    continue
                for i, item in self.items(sec):
                    result = self._remove_from(sec.key, item, v)
                    if result is not None:
                        return (i, sec.key, item, name) + result
        return None

    def _remove_from(self, section: str, item: str, v: str) -> tuple[str, str | None] | None:
        """item 에서 v 를 뺀 결과 → (지운 것, 남은 줄 (None 이면 줄째 지움)). 안 맞으면 None."""
        if _norm(item) == _norm(v):
            return item, None
        name, terms, tail = _parts(section, item)
        if section == "authors":
            return (item, None) if _same_author(v, terms[0]) else None
        if section in ("topics", "claims"):
            return (item, None) if _same_text(v, item) else None
        if name and _norm(name) == _norm(v):
            return item, None
        keep = [t for t in terms if _norm(t) != _norm(v)]
        if len(keep) == len(terms):
            return None
        if not keep:
            return item, None
        rest = ", ".join(keep)
        if name:
            rest = f"{name}: {rest}"
        if tail:
            rest = f"{rest} {tail}"
        return v, rest

    # ------------------------------------------------------------------ 보기

    def overview(self) -> list[tuple[str, dict[str, list[str]]]]:
        """[(테마 이름('' = 공통), {칸: [항목]})]."""
        out = []
        for name, start, end in self.regions():
            lists: dict[str, list[str]] = {}
            for sec in self.sections(start, end):
                if sec.key in LIST_SECTIONS:
                    lists.setdefault(sec.key, []).extend(item for _, item in self.items(sec))
            if lists or not name:
                out.append((name, {k: lists[k] for k in LIST_SECTIONS if lists.get(k)}))
        return out
