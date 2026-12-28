"""메일 만들기: 카드형 HTML (모든 스타일을 태그 안에 써서 Gmail·휴대폰에서도 같게 보임) + 글자만 있는 판."""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass, field

from typing import TYPE_CHECKING, Callable

from . import affiliation, impact
from .abstract import abstract_view
from .config import Config
from .interests import Profile
from .lookup import LIMIT as LOOKUP_LIMIT
from .lookup import SHOW as LOOKUP_SHOW
from .mailcmd import HELP, HELP_INTRO, HELP_ITEMS, HELP_NOTES, SECTION_KO, clean_subject
from .match import Matcher, points, score_text
from .models import Paper
from .periods import DAILY_MAIL, Period, korean_date
from .review import related_floor

if TYPE_CHECKING:
    from .inbox import Outcome
    from .lookup import Found

FONT = ("-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR','Segoe UI',"
        "Roboto,Helvetica,Arial,sans-serif")
INTERESTS_FILE = "관심사.md"


@dataclass
class Mail:
    subject: str
    html: str
    text: str
    attachments: list[tuple[str, bytes, str]] = field(default_factory=list)   # (파일 이름, 내용, MIME)
    to: list[str] = field(default_factory=list)          # 비면 받는 사람 모두(DIGEST_TO, 숨은 참조). 답장은 요청한 사람만
    headers: dict[str, str] = field(default_factory=dict)


def esc(s) -> str:
    return html.escape(str(s or ""), quote=True)


BOLD = '<b style="font-weight:700;color:#111827;">'
MARK = ('<span style="background-color:#fef3c7;border-radius:3px;padding:0 2px;'
        '-webkit-box-decoration-break:clone;box-decoration-break:clone;">')


def marked(text, marks: list[re.Pattern[str]] | None, on_bold: bool = False) -> str:
    """글을 HTML 로 바꾸며 관심사 키워드·주목 저자가 나온 곳을 강조한다 (Matcher.marks).
    보통 글에서는 굵게, 이미 굵은 글(제목·결론)에서는 형광펜으로."""
    s = str(text or "")
    spans = sorted(m.span() for pat in (marks or []) for m in pat.finditer(s) if m.end() > m.start())
    if not spans:
        return esc(s)
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    start, end = (MARK, "</span>") if on_bold else (BOLD, "</b>")
    out, pos = [], 0
    for a, b in merged:
        out.append(esc(s[pos:a]) + start + esc(s[a:b]) + end)
        pos = b
    return "".join(out) + esc(s[pos:])


def subject_line(name: str, count: int, when: str, theme: str = "", test: bool = False) -> str:
    """메일 제목: 메일 이름을 맨 앞에 ('일일 새 논문 4편 · 12월 18일', '주간 주목 논문 3편 · 12월 14~20일')."""
    return (("[시험] " if test else "") + f"{name} {f'{count}편' if count else '없음'} · {when}"
            + (f" · {theme}" if theme else ""))


# --------------------------------------------------------------------------- 조각


def pill(text: str, bg: str, fg: str) -> str:
    return (f'<span style="display:inline-block;background:{bg};color:{fg};border-radius:999px;padding:5px 11px;'
            f'margin:0 6px 6px 0;font-size:12.5px;font-weight:700;line-height:1.2;">{esc(text)}</span>')


def spacer(h: int = 14) -> str:
    return f'<tr><td style="height:{h}px;line-height:{h}px;font-size:0;">&nbsp;</td></tr>'


def label(text: str, top: int = 14) -> str:
    return f'<div style="font-size:13.5px;font-weight:700;color:#6b7280;margin:{top}px 0 6px;">{esc(text)}</div>'


def section_head(title: str, count: int | None = None, icon: str = "") -> str:
    n = f' <span style="font-size:15px;font-weight:500;color:#6b7280;">{count}편</span>' if count is not None else ""
    return (f'<tr><td style="padding:8px 2px 12px;"><div style="font-size:19px;font-weight:800;color:#111827;'
            f'border-bottom:2px solid #e5e7eb;padding-bottom:9px;letter-spacing:-0.2px;">'
            f'{esc(icon + " " if icon else "")}{esc(title)}{n}</div></td></tr>')


def box(title: str, inner: str, bg: str = "#ffffff", border: str = "#e5e7eb") -> str:
    head = f'<div style="font-size:13.5px;font-weight:700;color:#6b7280;margin-bottom:8px;">{esc(title)}</div>' \
        if title else ""
    return (f'<tr><td style="background:{bg};border:1px solid {border};border-radius:14px;padding:16px 20px;">'
            f'{head}{inner}</td></tr>' + spacer())


def notice(text: str, tone: str = "blue") -> str:
    bg, border, fg = {"blue": ("#eff6ff", "#bfdbfe", "#1e3a8a"), "yellow": ("#fdf6dd", "#f1d27a", "#5c3d00"),
                      "red": ("#fef2f2", "#fecaca", "#7f1d1d")}[tone]
    return (f'<tr><td style="background:{bg};border:1px solid {border};border-radius:12px;padding:12px 16px;'
            f'font-size:14px;line-height:1.65;color:{fg};">{text}</td></tr>' + spacer())


def shown_authors(p: Paper, hits: list[bool]) -> list[int]:
    """메일에 보일 저자 차례: 8명까지는 모두, 더 많으면 앞 세 명, 끝 두 명(교신저자 자리), 주목 저자."""
    n = len(p.authors)
    return sorted(range(n) if n <= 8 else {0, 1, 2, n - 2, n - 1} | {i for i, h in enumerate(hits) if h})


def _join_authors(shown: list[int], name: Callable[[int], str], dots: str) -> str:
    """이웃한 저자는 쉼표로, 건너뛴 자리는 '…' 로 잇는다."""
    out = name(shown[0])
    for prev, i in zip(shown, shown[1:]):
        out += (", " if i == prev + 1 else dots) + name(i)
    return out


def _sup(numbers: list[int]) -> str:
    return f'<sup style="font-size:70%;line-height:0;">{",".join(map(str, numbers))}</sup>' if numbers else ""


def authors_html(p: Paper, hits: list[bool]) -> str:
    """저자 줄과 소속 줄: 'Tillman E¹, Sharma R² … Claycomb J¹ (12명)' 아래에 '¹ University of Toronto, Canada · ² …'."""
    shown = shown_authors(p, hits)
    if not shown:
        return ""
    places, numbers, more = affiliation.numbered(p, shown)
    one = len(places) == 1 and all(numbers.values())       # 모두 같은 곳이면 번호를 달지 않는다

    def name(i: int) -> str:
        text = esc(p.authors[i].short)
        if i < len(hits) and hits[i]:
            text = f'<b style="color:#b4235a;">{text}</b>'
        return text + ("" if one else _sup(numbers[i]))

    line = _join_authors(shown, name, ' <span style="color:#9ca3af;">…</span> ')
    if len(shown) < len(p.authors):
        line += f' <span style="color:#9ca3af;">({len(p.authors)}명)</span>'
    out = f'<div style="margin-top:9px;font-size:13.5px;line-height:1.6;color:#4b5563;">{line}</div>'
    if places:
        line = " · ".join(esc(x) if one else f"{_sup([i])} {esc(x)}" for i, x in enumerate(places, 1))
        out += (f'<div style="font-size:12.5px;line-height:1.55;color:#6b7280;margin:1px 0 2px;">{line}'
                + (f" · 외 {more}곳" if more else "") + "</div>")
    return out


def authors_text(p: Paper) -> list[str]:
    """글자만 있는 판의 저자 줄과 소속 줄 (번호는 [1] 처럼)."""
    shown = shown_authors(p, [])
    if not shown:
        return []
    places, numbers, more = affiliation.numbered(p, shown)
    one = len(places) == 1 and all(numbers.values())
    line = _join_authors(shown, lambda i: p.authors[i].short
                         + (f" [{','.join(map(str, numbers[i]))}]" if numbers[i] and not one else ""), " … ")
    out = [f"저자: {line}" + (f" ({len(p.authors)}명)" if len(shown) < len(p.authors) else "")]
    if places:
        out.append("소속: " + "; ".join(x if one else f"[{i}] {x}" for i, x in enumerate(places, 1))
                   + (f" 외 {more}곳" if more else ""))
    return out


def journal_text(p: Paper) -> str:
    return (p.journal or "출처 미상") + (f" · {p.impact.label}" if p.impact else "")


def journal_html(p: Paper, strong: bool = False) -> str:
    """학술지 이름과 IF: 'Genes Dev · IF 7.4'. strong 이면 공식 IF 를 굵게 (추정치는 그대로)."""
    out = f"<i>{esc(p.journal or '출처 미상')}</i>"
    if p.impact:
        label = esc(p.impact.label)
        out += " · " + (f'<b style="color:#374151;">{label}</b>' if strong and p.impact.year else label)
    return out


def venue_line(p: Paper) -> str:
    bits = [journal_html(p, strong=True)]
    if p.pub_date:
        bits.append(esc(p.pub_date))
    if p.is_review:
        bits.append("리뷰")
    return " · ".join(bits)


def impact_note(papers: list[Paper], day: dt.date) -> str:
    """꼬리말에 적을 IF 설명 (IF 를 보인 논문이 없으면 "")."""
    shown = [p.impact for p in papers if p.impact]
    years = sorted({i.year for i in shown if i.year})
    bits = []
    if years:
        bits.append(f"{'~'.join(map(str, dict.fromkeys((years[0], years[-1]))))}년 공식 값 (Journal Impact Factor)")
    if any(not i.year for i in shown):
        bits.append("'추정 IF'는 공식 값을 확인하지 못한 학술지를 인용 수(OpenAlex)로 어림한 것 (대개 25% 안에서 맞음)")
    note = f"<br><b>IF</b> · {'. '.join(bits)}" if bits else ""
    if years and impact.outdated(years[-1], day):
        note += f". 새 IF 가 나왔으니 Claude 에게 '{impact.TABLE_FILE} 를 올해 IF 로 고쳐 줘' 라고 해 보세요"
    return note


def links_html(p: Paper, basis: str) -> str:
    out = "".join(f'<a href="{esc(url)}" style="color:#2563eb;text-decoration:none;margin-right:14px;'
                  f'white-space:nowrap;">{esc(name)} ↗</a>' for name, url in p.links)
    return (f'<div style="margin-top:14px;font-size:13.5px;line-height:1.8;">{out}'
            f'<span style="color:#9ca3af;white-space:nowrap;">요약 근거: {esc(basis)}</span></div>')


def bullets(items: list[str], ordered: bool = False, size: int = 15, marks: list[re.Pattern[str]] | None = None) -> str:
    tag = "ol" if ordered else "ul"
    lis = "".join(f'<li style="margin:4px 0;">{marked(x, marks)}</li>' for x in items)
    return (f'<{tag} style="margin:0;padding-left:{22 if ordered else 20}px;font-size:{size}px;line-height:1.65;'
            f'color:#374151;">{lis}</{tag}>')


def title_list(items: list[tuple[str, str, str]]) -> str:
    """(제목, 링크, 덧붙임) 목록."""
    rows = []
    for i, (title, url, extra) in enumerate(items):
        border = "border-bottom:1px solid #f1f3f5;" if i < len(items) - 1 else ""
        rows.append(f'<div style="padding:9px 0;{border}"><a href="{esc(url)}" style="color:#111827;'
                    f'text-decoration:none;font-weight:600;font-size:14px;line-height:1.5;">{esc(title)}</a>'
                    f'<div style="font-size:12.5px;line-height:1.55;color:#6b7280;margin-top:2px;">{extra}</div></div>')
    return "".join(rows)


def page(subject: str, kicker: str, heading: str, sub: str, rows: list[str], footer: str, theme: str = "",
         preheader: str = "") -> str:
    theme_pill = (f' <span style="display:inline-block;margin-left:4px;padding:2px 10px;border-radius:999px;'
                  f'background:#ede9fe;color:#5b21b6;font-size:12px;font-weight:700;">테마 · {esc(theme)}</span>'
                  if theme else "")
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light"><title>{esc(subject)}</title></head>
<body style="margin:0;padding:0;background:#f3f4f6;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{esc(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f3f4f6;">
<tr><td align="center" style="padding:24px 10px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:680px;font-family:{FONT};color:#111827;">
<tr><td style="padding:2px 4px 18px;">
<div style="font-size:13px;font-weight:600;color:#6b7280;">{esc(kicker)}{theme_pill}</div>
<div style="font-size:25px;font-weight:800;margin-top:6px;letter-spacing:-0.4px;line-height:1.3;">{esc(heading)}</div>
<div style="font-size:14.5px;color:#4b5563;margin-top:8px;line-height:1.6;">{sub}</div>
</td></tr>
{''.join(rows)}
<tr><td style="padding:8px 4px 0;font-size:12px;line-height:1.8;color:#6b7280;">{footer}
<div style="margin-top:6px;color:#9ca3af;">paper-digest 가 자동으로 보낸 메일입니다. 키워드·주장·저자는 저장소의 {INTERESTS_FILE} 에서 바꿉니다.</div>
</td></tr>
</table></td></tr></table></body></html>"""


# --------------------------------------------------------------------------- 카드


def _common_pills(p: Paper, theme: str) -> str:
    m = p.match(theme)
    out = "".join(pill(f"주목 저자 · {n}", "#fde8ef", "#b4235a") for n in m.noted)
    if p.preprint:
        out += pill("프리프린트", "#fdf0c4", "#8a5300")
    if p.published_from:
        out += pill("학술지 출판 · 전에 프리프린트로 소개", "#ede9fe", "#5b21b6")
    return out


def _card_shell(inner: str) -> str:
    return (f'<tr><td style="background:#ffffff;border:1px solid #e5e7eb;border-radius:14px;padding:20px 22px 16px;">'
            f'{inner}</td></tr>' + spacer())


def _title_block(p: Paper, hits: list[bool], marks: list[re.Pattern[str]] | None = None, size: int = 19) -> str:
    out = (f'<a href="{esc(p.url)}" style="display:block;margin-top:6px;font-size:{size}px;font-weight:700;'
           f'line-height:1.4;color:#1d4ed8;text-decoration:none;">{marked(p.title, marks, on_bold=True)}</a>')
    return (out + authors_html(p, hits)
            + f'<div style="font-size:13.5px;line-height:1.6;color:#6b7280;">{venue_line(p)}</div>')


def _number(n: int) -> str:
    return f'<div style="font-size:12.5px;font-weight:700;color:#9ca3af;margin-bottom:6px;">#{n}</div>' if n else ""


def extract_card(p: Paper, theme: str, matcher: Matcher, marks: list[re.Pattern[str]] | None = None,
                 n: int = 0, review: dict | None = None) -> str:
    """매일 메일 카드: 초록에서 고른 결론·배경·주요 결과 (AI 요약 아님). 관심사 키워드·주목 저자는 굵게.
    review 는 Claude 가 점수만 매기고 요약하지 않은 논문일 때 {"score", "reason"}."""
    m = p.match(theme)
    marks = matcher.marks(p) if marks is None else marks
    score = score_pill(review["score"]) if review else pill(f"관심사 점수 {score_text(m.score)}", "#f1f3f5", "#374151")
    inner = _number(n) + score + _common_pills(p, theme)
    inner += _title_block(p, matcher.author_hits(p), marks)
    v = abstract_view(p.abstract, relevance=matcher.mentions)
    if v.empty:
        inner += ('<div style="margin-top:14px;font-size:14.5px;color:#6b7280;">초록이 없습니다. 링크에서 원문을 '
                  '확인하세요.</div>')
    else:
        if v.conclusion:
            inner += (f'<div style="margin-top:14px;font-size:15.5px;font-weight:700;line-height:1.6;color:#111827;">'
                      f'{marked(v.conclusion, marks, on_bold=True)}</div>')
        if v.background:
            inner += (f'<div style="margin-top:10px;font-size:14.5px;line-height:1.65;color:#374151;">'
                      f'<b style="color:#6b7280;">배경</b>&nbsp; {marked(v.background, marks)}</div>')
        if v.results:
            inner += label("주요 결과", 10) + bullets(v.results, size=14.5, marks=marks)
    if review and review.get("reason"):
        inner += _reason_line(review["reason"], marks)
    elif m.labels:
        inner += (f'<div style="margin-top:12px;font-size:13px;line-height:1.6;color:#6b7280;">'
                  f'<b>내 관심사와 겹침</b> · {esc(" · ".join(m.labels))}</div>')
    return _card_shell(inner + links_html(p, "초록 발췌 (AI 요약 아님)"))


def _reason_line(reason: str, marks: list[re.Pattern[str]]) -> str:
    return (f'<div style="margin-top:11px;font-size:13px;line-height:1.6;color:#6b7280;"><b>평가</b> · '
            f'{marked(reason, marks)}</div>')


def score_pill(score: int) -> str:
    if score >= 9:
        return pill(f"Claude {score}/10", "#dcfce7", "#166534")
    if score >= 7:
        return pill(f"Claude {score}/10", "#dbeafe", "#1e40af")
    return pill(f"Claude {score}/10", "#f1f3f5", "#4b5563")


def summary_card(p: Paper, theme: str, matcher: Matcher, n: int, score: int, reason: str, summary: dict) -> str:
    """Claude 요약 카드: 핵심 결론·주요 결과·내 연구와의 관련성."""
    marks = matcher.marks(p)
    inner = (_number(n) + score_pill(score) + _common_pills(p, theme)
             + _title_block(p, matcher.author_hits(p), marks))
    conclusions = summary.get("conclusions") or []
    if len(conclusions) == 1:
        inner += (f'<div style="margin-top:14px;font-size:15.5px;font-weight:700;line-height:1.6;color:#111827;">'
                  f'{marked(conclusions[0], marks, on_bold=True)}</div>')
    elif conclusions:
        inner += ('<ul style="margin:14px 0 0;padding-left:20px;font-size:15.5px;font-weight:700;line-height:1.6;'
                  'color:#111827;">' + "".join(f'<li style="margin:3px 0;">{marked(c, marks, on_bold=True)}</li>'
                                               for c in conclusions) + "</ul>")
    if summary.get("results"):
        inner += label("주요 결과") + bullets(summary["results"], ordered=True, size=14.5, marks=marks)
    if summary.get("relevance"):
        rel = "".join(f'<div style="font-size:14.5px;line-height:1.65;color:#1f2937;margin:3px 0;">'
                      f'{marked(r, marks)}</div>' for r in summary["relevance"])
        inner += (f'<div style="background:#eff6ff;border-left:4px solid #3b82f6;border-radius:8px;padding:11px 15px;'
                  f'margin-top:14px;"><div style="font-size:13.5px;font-weight:700;color:#1e40af;margin-bottom:3px;">'
                  f'내 연구와의 관련성</div>{rel}</div>')
    if reason:
        inner += _reason_line(reason, marks)
    basis = "전문 (Claude 요약)" if summary.get("basis") == "full_text" else \
        "초록 (Claude 요약)" if p.abstract else "제목만 (공개된 초록·전문 없음)"
    return _card_shell(inner + links_html(p, basis))


# --------------------------------------------------------------------------- 매일 메일


Group = tuple[str, str, list[Paper]]      # (아이콘, 이름, 카드로 보일 논문)


def _keyword_groups(papers: list[Paper], theme: str, cfg: Config) -> tuple[list[Group], list[Paper]]:
    """요약이 없는 날: 주목 저자 논문을 먼저, 나머지는 관심 키워드 묶음별로. → (카드 묶음, 제목만 보일 논문)."""
    cards = [p for p in papers if points(p.match(theme).score) >= cfg.daily_min_card_score][:cfg.daily_max_cards]
    groups: list[Group] = []
    noted = [p for p in cards if p.match(theme).noted]
    if noted:
        groups.append(("⭐", "주목 저자의 새 논문", noted))
    others = [p for p in cards if p not in noted]
    by_name: dict[str, list[Paper]] = {}
    for p in others:
        by_name.setdefault((p.match(theme).groups or ["관심 키워드"])[0], []).append(p)
    if len(by_name) >= 2 or (by_name and noted):
        for g, ps in sorted(by_name.items(), key=lambda kv: -max(p.match(theme).score for p in kv[1])):
            groups.append(("📌", g, ps))
    elif others:
        groups.append(("", "새 논문", others))
    return groups, [p for p in papers if p not in cards]


def _review_groups(papers: list[Paper], reviews: dict[str, dict], theme: str, cfg: Config) -> tuple[list[Group], list[Paper]]:
    """Claude 가 평가한 날: 꼭 볼 논문 → 관련 논문 → 주목 저자의 다른 논문 → 아직 평가 전인 논문. 나머지는 제목만."""
    names = [("⭐", "꼭 볼 논문"), ("📌", "관련 논문"), ("👤", "주목 저자의 다른 논문"), ("", "아직 평가 전인 논문")]

    def place(p: Paper) -> int:
        r = reviews.get(p.key)
        if r is None:
            return 3
        return 0 if r["score"] >= cfg.must_read_score else 1 if r["score"] >= related_floor(cfg) else 2 if p.match(theme).noted else 4

    def order(p: Paper) -> tuple[int, int]:      # 같은 점수면 받은 차례(관심사 점수 순) 그대로
        return place(p), -reviews.get(p.key, {"score": 0})["score"]

    ranked = sorted(papers, key=order)
    cards = [p for p in ranked if place(p) < 4][:cfg.daily_max_cards]
    groups = [(icon, name, [p for p in cards if place(p) == i]) for i, (icon, name) in enumerate(names)]
    return [g for g in groups if g[2]], [p for p in ranked if p not in cards]


def daily(papers: list[Paper], profile: Profile, cfg: Config, day: dt.date, next_review: str = "",
          test: bool = False, late: str = "", reviews: dict[str, dict] | None = None, missing: bool = False) -> Mail:
    """reviews: Claude 평가 {논문 key: {"score", "reason", "summary"}} (review.daily_results). 비면 초록에서 고른 문장으로.
    missing: 늘 오던 Claude 요약이 오늘은 제시간에 오지 않았음 (까닭을 한 줄 적는다)."""
    theme = profile.name
    matcher = Matcher(profile)
    papers = sorted(papers, key=lambda p: (-p.match(theme).score, p.key))
    reviews = {p.key: reviews[p.key] for p in papers if p.key in reviews} if reviews else {}
    groups, rest = _review_groups(papers, reviews, theme, cfg) if reviews else _keyword_groups(papers, theme, cfg)
    cards = [p for _, _, ps in groups for p in ps]
    n = len(papers)
    subject = subject_line(DAILY_MAIL, n, korean_date(day, False), theme, test)
    rows: list[str] = []
    if test:
        rows.append(notice(f"<b>시험 메일입니다.</b> 지난 {cfg.first_run_days}일 동안 들어온 논문으로 만들었고, 실행 기록에는 "
                           "남지 않습니다. 이렇게 매일 아침 새 논문이 옵니다.", "yellow"))
    if late:
        rows.append(notice(esc(late), "yellow"))

    if len(cards) >= 4:
        toc, k = [], 0
        for icon, title, ps in groups:
            toc.append(f'<div style="margin-top:{4 if not toc else 10}px;font-size:12.5px;font-weight:700;'
                       f'color:#374151;">{esc(icon)} {esc(title)} · {len(ps)}편</div>')
            for p in ps:
                k += 1
                toc.append(f'<div style="font-size:13.5px;line-height:1.5;margin-top:4px;">'
                           f'<span style="color:#9ca3af;">{k}.</span> <a href="{esc(p.url)}" style="color:#111827;'
                           f'text-decoration:none;">{marked(p.title, matcher.marks(p))}</a></div>')
        rows.append(box("한눈에 보기", "".join(toc)))
    number = 0
    for icon, title, ps in groups:
        rows.append(section_head(title, len(ps), icon))
        for p in ps:
            number += 1
            r = reviews.get(p.key)
            rows.append(summary_card(p, theme, matcher, number, r["score"], r["reason"], r["summary"])
                        if r and r.get("summary") else
                        extract_card(p, theme, matcher, n=number if reviews else 0, review=r))
    if rest:
        items = []
        for p in rest[:60]:
            r = reviews.get(p.key)
            why = (f'<b>{r["score"]}/10</b> · {journal_html(p)} · {esc(r["reason"])}' if r else
                   f"{journal_html(p)} · 관심사 점수 {score_text(p.match(theme).score)} · "
                   f"{esc(' · '.join(p.match(theme).labels[:3]))}")
            items.append((p.title, p.url, why))
        more = f" (이 밖에 {len(rest) - 60}편)" if len(rest) > 60 else ""
        name = ("그 밖에 관심사가 조금 겹친 논문" if not reviews else "키워드만 겹친 논문"
                if all(reviews.get(p.key, {"score": 10})["score"] < related_floor(cfg) for p in rest) else "그 밖의 논문")
        rows.append(box(f"{name} {len(rest)}편{more}", title_list(items)))
    if not papers:
        rows.append(box("", '<div style="font-size:14.5px;line-height:1.7;color:#4b5563;">새로 들어온 관심 논문이 '
                            '없었습니다.</div>'))
    if reviews:
        about = "점수·결론·관련성은 Claude 가 내 연구 요약과 주장을 기준으로 쓴 것입니다. 중요한 내용은 원문으로 확인하세요."
        tail = (f" 한 주의 꼭 볼 논문은 {esc(next_review)} 메일에서 모두 견줘 다시 고릅니다." if next_review else "")
    else:
        about = ("오늘은 Claude 요약이 제시간에 오지 않아, " if missing else "") + \
            "카드의 결론·배경·주요 결과는 초록에서 문장을 그대로 고른 것입니다 (AI 요약 아님)."
        tail = (f" 이 가운데 꼭 볼 논문은 {esc(next_review)} 메일에서 Claude 가 골라 요약합니다." if next_review else "")
    rows.append(notice(about + tail))
    sub = f"새로 들어온 관심 논문 <b style=\"color:#111827;\">{n}편</b>"
    if reviews:
        must = sum(1 for r in reviews.values() if r["score"] >= cfg.must_read_score)
        sub += f" · 꼭 볼 논문 {must}편" if must else " · 꼭 볼 논문 없음"
        sub += " · Claude 평가가 높은 순" if n > 1 else ""
    elif n > 1:
        sub += " · 관심사 점수(20점 만점)가 높은 순"
    footer = "<b>출처</b> · Europe PMC (PubMed 학술지 논문, bioRxiv 등 프리프린트), 프리프린트 저자 소속은 Crossref"
    if reviews:
        footer += f"<br><b>평가·요약</b> · Claude (구독 예약 작업) · 10점 만점, {cfg.must_read_score}점 이상이 꼭 볼 논문"
    footer += impact_note(papers, day)
    pre = " / ".join(_headline(p, reviews.get(p.key)) for p in cards[:3])
    html_out = page(subject, f"{korean_date(day)} · {DAILY_MAIL}", f"새 논문 {n}편", sub, rows, footer, theme, pre)
    return Mail(subject, html_out, _daily_text(subject, cards + rest, theme, test, late, reviews))


def _headline(p: Paper, review: dict | None) -> str:
    """받은편지함 미리보기에 보일 한 마디: Claude 가 쓴 첫 결론, 없으면 제목."""
    conclusions = ((review or {}).get("summary") or {}).get("conclusions")
    return conclusions[0] if conclusions else p.title


def _daily_text(subject: str, papers: list[Paper], theme: str, test: bool, late: str, reviews: dict[str, dict]) -> str:
    lines = [subject, ""]
    if test:
        lines += ["시험 메일입니다 (실행 기록에 남지 않음).", ""]
    if late:
        lines += [late, ""]
    for i, p in enumerate(papers, 1):
        m = p.match(theme)
        r = reviews.get(p.key)
        lines += [f"{i}. {p.title}", *(f"   {x}" for x in authors_text(p)), f"   {journal_text(p)} · {p.pub_date} · "
                  + (f"Claude {r['score']}/10" if r else f"관심사 점수 {score_text(m.score)}")
                  + (f" · 주목 저자 {', '.join(m.noted)}" if m.noted else ""), f"   {p.url}"]
        lines += _summary_text((r or {}).get("summary") or {})
        if r and not r.get("summary"):
            lines.append(f"   평가: {r['reason']}")
        lines.append("")
    if not papers:
        lines.append("새로 들어온 관심 논문이 없었습니다.")
    return "\n".join(lines)


def _summary_text(summary: dict) -> list[str]:
    """글자만 있는 판의 요약: ◆ 결론, 번호 매긴 결과, → 관련성."""
    return ([f"   ◆ {c}" for c in summary.get("conclusions") or []]
            + [f"   {j}) {r}" for j, r in enumerate(summary.get("results") or [], 1)]
            + [f"   → {r}" for r in summary.get("relevance") or []])


# --------------------------------------------------------------------------- 정기 메일


def periodic(period: Period, profile: Profile, cfg: Config, candidates: list[Paper], review_sec: dict | None,
             picks: list[str], late: bool = False, test: bool = False) -> Mail:
    """review_sec 이 있으면 Claude 요약 메일, 없으면 관심사 점수로 고른 후보 메일 (+ Claude 채팅용 첨부)."""
    theme = profile.name
    matcher = Matcher(profile)
    by_key = {p.key: p for p in candidates}
    rule = cfg.period(period.kind)
    kicker = f"{korean_date(period.send_date)} · {period.mail_name}"
    rows: list[str] = []
    attachments: list[tuple[str, bytes, str]] = []

    if review_sec is not None:
        scores = {k: v for k, v in (review_sec.get("scores") or {}).items() if isinstance(v, dict)}
        summaries = review_sec.get("summaries") or {}
        chosen = [by_key[k] for k in picks if k in by_key]
        subject = subject_line(period.mail_name, len(chosen), period.short_label, theme, test)
        heading = f"{period.title} 꼭 볼 논문 {len(chosen)}편" if chosen else f"{period.title} 꼭 볼 논문 없음"
        sub = f"{esc(period.range_label)} 관심 논문 {len(candidates)}편을 Claude 가 평가해 골랐습니다."
        if late:
            rows.append(notice("Claude 요약이 늦게 도착해 후보 메일을 먼저 보냈던 정기 메일의 <b>요약본</b>입니다."))
        number = {p.key: i for i, p in enumerate(chosen, 1)}
        topics = review_sec.get("topics") or []
        if topics:
            parts = []
            for i, t in enumerate(topics):
                refs = "".join(
                    '<div style="font-size:12.5px;line-height:1.55;color:#6b7280;margin-top:3px;">'
                    + (f'<b style="color:#1d4ed8;">#{number[r]}</b> · ' if r in number else
                       f'{scores.get(r, {}).get("score", "?")}/10 · ')
                    + f'{esc(by_key[r].title)}</div>' for r in (t.get("papers") or []) if r in by_key)
                sep = "border-top:1px solid #f1f3f5;" if i else ""
                marks = matcher.marks(*(by_key[r] for r in (t.get("papers") or []) if r in by_key))
                parts.append(f'<div style="{sep}padding:{12 if i else 2}px 0 {10 if i < len(topics) - 1 else 0}px;">'
                             f'<div style="font-size:15.5px;font-weight:700;color:#4338ca;">{esc(t.get("name"))}</div>'
                             f'<div style="font-size:14.5px;line-height:1.65;color:#374151;margin-top:3px;">'
                             f'{marked(t.get("summary"), marks)}</div>{refs}</div>')
            rows.append(box("핵심 주제", "".join(parts)))
        if chosen:
            rows.append(section_head("꼭 볼 논문", len(chosen), "⭐"))
            for i, p in enumerate(chosen, 1):
                s = scores.get(p.key, {})
                rows.append(summary_card(p, theme, matcher, i, int(s.get("score", 0)), str(s.get("reason", "")),
                                         summaries.get(p.key) or {}))
        else:
            rows.append(box("", '<div style="font-size:14.5px;line-height:1.7;color:#4b5563;">이번에는 기준을 넘는 '
                                '꼭 볼 논문이 없었습니다. 아래 평가 목록을 참고하세요.</div>'))
        rest = sorted((p for p in candidates if p.key not in picks),
                      key=lambda p: (-(scores.get(p.key, {}).get("score") or -1), -p.match(theme).score))
        if rest:
            items = []
            for p in rest:
                s = scores.get(p.key, {})
                sc = s.get("score")
                color = "#166534" if (sc or 0) >= 9 else "#1e40af" if (sc or 0) >= 7 else "#6b7280"
                extra = (f'<b style="color:{color};">{sc}/10</b> · ' if isinstance(sc, int) else "평가 전 · ") + \
                    journal_html(p) + (f" · {esc(s.get('reason'))}" if s.get("reason") else "")
                items.append((p.title, p.url, extra))
            rows.append(box(f"함께 평가한 논문 {len(rest)}편", title_list(items)))
        footer = (f"<b>평가·요약</b> · Claude (구독 예약 작업) · {cfg.must_read_score}점 이상 {rule.count_label}. "
                  "AI 가 쓴 요약이니 중요한 내용은 원문으로 확인하세요.")
    else:
        ranked = sorted(candidates, key=lambda p: (-p.match(theme).score, p.key))
        chosen = ranked[:rule.max_papers]
        kicker += " 후보"
        subject = subject_line(f"{period.mail_name} 후보", len(chosen), period.short_label, theme, test)
        heading = f"{period.title} 관심 논문 상위 {len(chosen)}편"
        sub = f"{esc(period.range_label)} 관심 논문 {len(candidates)}편 가운데 관심사 점수가 높은 순입니다."
        rows.append(notice(f"Claude 요약이 {cfg.wait_until.strftime('%H:%M')}까지 오지 않아 관심사 점수로 고른 후보를 먼저 "
                           "보냅니다. 요약이 나중에 오면 요약 메일을 한 번 더 보냅니다. 기다리지 않으려면 첨부 파일을 Claude "
                           "채팅에 올려 맨 아래 요청문으로 정리를 받으세요.", "yellow"))
        rows.append(section_head("후보 논문", len(chosen)))
        rows.extend(extract_card(p, theme, matcher) for p in chosen)
        rest = ranked[len(chosen):]
        if rest:
            items = [(p.title, p.url, f"{journal_html(p)} · 관심사 점수 {score_text(p.match(theme).score)}")
                     for p in rest[:40]]
            rows.append(box(f"다음 순위 후보 {len(rest)}편", title_list(items)))
        fname = f"papers-for-claude-{period.id}.txt"
        prompt = chat_prompt(period, cfg, fname)
        attachments.append((fname, chat_file(period, profile, ranked[:40], cfg).encode("utf-8"), "text/plain"))
        rows.append(box("Claude 채팅으로 정리하기",
                        f'<div style="font-size:13.5px;color:#4b5563;line-height:1.65;margin:0 0 10px;">① 첨부 파일 '
                        f'<b>{esc(fname)}</b> 을 Claude 채팅에 올리고 ② 아래 요청문을 복사해 붙여 넣으세요. 무료 Claude 로도 '
                        f'됩니다.</div><div style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;'
                        f'padding:12px 14px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12.5px;'
                        f'line-height:1.6;white-space:pre-wrap;word-break:break-word;color:#111827;">'
                        f'{esc(prompt)}</div>'))
        footer = ("<b>고른 기준</b> · 관심사 점수 (20점 만점: 키워드 10 · 주목 저자 5 · 연구 요약과 겹치는 정도 5). "
                  "Claude 요약 전입니다.")
    footer += impact_note(candidates, period.send_date)
    pre = " / ".join(p.title for p in chosen[:3])
    html_out = page(subject, kicker, heading, sub, rows, footer, theme, pre)
    text = _periodic_text(subject, chosen, candidates, review_sec)
    return Mail(subject, html_out, text, attachments)


def _periodic_text(subject: str, chosen: list[Paper], candidates: list[Paper], review_sec: dict | None) -> str:
    lines = [subject, ""]
    summaries = (review_sec or {}).get("summaries") or {}
    for i, p in enumerate(chosen, 1):
        lines += [f"#{i} {p.title}", *(f"   {x}" for x in authors_text(p)), f"   {journal_text(p)} · {p.pub_date} · {p.url}",
                  *_summary_text(summaries.get(p.key) or {}), ""]
    lines.append(f"(관심 논문 {len(candidates)}편 중)")
    return "\n".join(lines)


def chat_prompt(period: Period, cfg: Config, fname: str) -> str:
    rule = cfg.period(period.kind)
    return (f"첨부한 {fname} 은 내 연구 관심사와 {period.title}({period.range_label}) 후보 논문이야.\n"
            f"1) 파일의 [내 연구]를 기준으로 후보마다 0~10점과 한 줄 이유를 매겨 줘 (학술지 IF 와 저자 소속은 점수에 넣지 마).\n"
            f"2) {cfg.must_read_score}점 이상에서 꼭 볼 논문 {rule.count_label}을 점수 순으로 골라 줘 "
            f"(모자라면 다음 점수 순으로 채우고 그렇다고 밝혀 줘).\n"
            "3) 꼭 볼 논문마다 한국어로: 논문 정보(저자와 소속·학술지와 IF·날짜·DOI), 핵심 결론 1~3개, 주요 결과 5개, "
            "내 연구와의 관련성 1~2개. 유전자·단백질 이름은 원문 표기 그대로.\n"
            "4) 마지막에 이 기간의 핵심 주제 2~4개를 한두 문장씩 정리해 줘.\n"
            "PubMed 커넥터가 있으면 공개 전문도 읽고, 근거에 없는 수치는 지어내지 마.")


def chat_file(period: Period, profile: Profile, papers: list[Paper], cfg: Config) -> str:
    lines = [f"# {period.name} 후보 논문 · {period.range_label}", "", "[내 연구]", profile.research_text(), "",
             f"[후보 {len(papers)}편] (관심사 점수 높은 순)", ""]
    for i, p in enumerate(papers, 1):
        lines += [f"## P{i}. {p.title}", *authors_text(p),
                  f"출처: {journal_text(p)} · {p.pub_date}" + (" · 프리프린트(동료심사 전)" if p.preprint else ""),
                  f"링크: {p.url}",
                  f"관심사 점수: {score_text(p.match(profile.name).score)} ({', '.join(p.match(profile.name).labels)})",
                  "초록:", p.abstract or "(없음)", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- 메일 창구 답장

REPLY_CARDS = 5      # 찾은 논문 가운데 카드로 보여 줄 편수 (나머지는 제목만)


def _section_lists(lists: dict[str, list[str]], size: int = 14.5) -> str:
    out = ""
    for key, items in lists.items():
        out += (f'<div style="font-size:13px;font-weight:700;color:#374151;margin:8px 0 3px;">{esc(SECTION_KO[key])}</div>'
                + bullets(items, size=size))
    return out


def _tag(text: str, color: str, top: int) -> str:
    return f'<div style="font-size:14px;font-weight:800;color:{color};margin:{top}px 0 2px;">{esc(text)}</div>'


def _reply_subject(original: str) -> str:
    s = " ".join(clean_subject(original).split())[:150]
    return f"Re: {s}" if s else "메일 창구 답장"


def _found_rows(f: "Found") -> list[str]:
    theme = f.scoring.name if f.scoring else ""
    matcher = Matcher(f.scoring) if f.scoring else None
    terms = ", ".join(f.terms)
    terms = terms if len(terms) <= 90 else terms[:88] + "…"
    shown = f.papers[:LOOKUP_SHOW]
    rows = [section_head(f"찾기 · {terms}", len(shown) if not f.problem else None, "🔎")]
    order = "그 문장과 가까운 순" if f.sentences else "찾은 말·주목 저자·연구 요약과 가까운 순"
    scope = (f"최근 {f.days}일 · Europe PMC 에서 {f.total:,}편"
             + (f" (관련도 상위 {LOOKUP_LIMIT}편을 살펴봄)" if f.total > LOOKUP_LIMIT else "") + f" · {order}")
    if f.problem:
        rows.append(notice(f"{esc(f.problem)}<br>잠시 뒤 다시 보내 주세요.", "red"))
        return rows
    if not shown:
        rows.append(box("", f'<div style="font-size:14.5px;line-height:1.7;color:#4b5563;">{esc(scope)}<br>찾은 논문이 '
                            '없습니다. 말을 줄이거나 기간을 늘려 보세요 (예: <b>기간: 90일</b>).</div>'))
        return rows
    rows.append(f'<tr><td style="padding:0 4px 10px;font-size:13px;line-height:1.6;color:#6b7280;">{esc(scope)}</td></tr>')
    mine = Matcher(f.interests) if f.interests else None     # 찾은 말과 함께 내 관심사 키워드도 굵게
    rows.extend(extract_card(p, theme, matcher, matcher.marks(p) + (mine.marks(p) if mine else []))
                for p in shown[:REPLY_CARDS])
    rest = shown[REPLY_CARDS:]
    if rest:
        items = [(p.title, p.url, f"{journal_html(p)} · {esc(p.pub_date)} · 점수 {score_text(p.match(theme).score)}"
                 + (" · 프리프린트" if p.preprint else "")) for p in rest]
        rows.append(box(f"다음 {len(rest)}편", title_list(items)))
    rows.append(f'<tr><td style="padding:0 4px 16px;font-size:13.5px;"><a href="{esc(f.url)}" style="color:#2563eb;'
                f'text-decoration:none;">Europe PMC 에서 모두 보기 ↗</a></td></tr>')
    return rows


def _help_html() -> str:
    rows = "".join(
        f'<tr><td style="padding:7px 0;border-bottom:1px solid #f1f3f5;vertical-align:top;">'
        f'<div style="font-family:ui-monospace,Menlo,Consolas,monospace;font-size:13px;color:#111827;'
        f'word-break:break-word;">{esc(ex)}</div>'
        f'<div style="font-size:13px;line-height:1.55;color:#6b7280;margin-top:2px;">{esc(what)}</div></td></tr>'
        for ex, what in HELP_ITEMS)
    notes = "".join(f'<li style="margin:3px 0;">{esc(n)}</li>' for n in HELP_NOTES)
    return (f'<div style="font-size:14px;line-height:1.65;color:#374151;margin-bottom:8px;">{esc(HELP_INTRO)}</div>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{rows}</table>'
            f'<ul style="margin:10px 0 0;padding-left:18px;font-size:13px;line-height:1.6;color:#4b5563;">{notes}</ul>')


def reply(original_subject: str, out: "Outcome", cfg: Config, now: dt.datetime, repo_url: str = "") -> Mail:
    """메일 창구 답장: 고친 것, 찾은 논문, 지금 관심사, 쓰는 법."""
    req = out.request
    subject = _reply_subject(original_subject)
    rows: list[str] = []
    file_link = (f' <a href="{esc(repo_url)}/blob/main/{INTERESTS_FILE}" style="color:#2563eb;text-decoration:none;">'
                 f'{INTERESTS_FILE} 보기 ↗</a>') if repo_url else ""
    if out.error:
        rows.append(notice(f"<b>요청을 처리하다 문제가 생겼습니다.</b> 잠시 뒤 다시 보내 주세요. ({esc(out.error)})", "red"))
    if out.too_big:
        rows.append(notice("메일이 너무 커서(첨부 파일 등) 읽지 않았습니다. 첨부 없이 글로만 다시 보내 주세요.", "yellow"))
    if req.problems:
        rows.append(notice("<b>읽지 못한 줄</b><br>" + "<br>".join(esc(p) for p in req.problems), "yellow"))
    if out.edit_error:
        rows.append(notice(f"<b>관심사를 고치지 못했습니다.</b> {esc(out.edit_error)}", "red"))
    e = out.edit
    if e is not None:
        inner = ""
        if e.added:
            inner += _tag("＋ 더한 것", "#166534", 0) + _section_lists(e.added)
        if e.removed:
            inner += _tag("－ 뺀 것", "#991b1b", 12 if inner else 0) + _section_lists(e.removed)
        if e.duplicates:
            inner += _tag("이미 있어 그대로 둔 것", "#6b7280", 12 if inner else 0) + _section_lists(e.duplicates, 13.5)
        if e.not_found:
            inner += (_tag("관심사에 없어 빼지 못한 것", "#92400e", 12 if inner else 0)
                      + bullets(e.not_found, size=13.5))
        if e.themes:
            inner += f'<div style="font-size:13px;color:#6b7280;margin-top:8px;">테마 · {esc(", ".join(e.themes))}</div>'
        if out.saved:
            inner += ('<div style="margin-top:12px;font-size:13.5px;line-height:1.65;color:#4b5563;">다음 자동 실행부터 '
                      "매일·정기 메일에 반영됩니다. 잘못 들어갔으면 <b>빼기: …</b> 로 보내 주세요." + file_link + "</div>")
        rows.append(box("관심사 고침" if out.saved else "관심사 그대로", inner))
    for f in out.found:
        rows.extend(_found_rows(f))
    if out.overview is not None:
        parts = []
        for name, lists in out.overview:
            head = (f'<div style="font-size:14.5px;font-weight:800;color:#5b21b6;margin:10px 0 2px;">테마 · {esc(name)}'
                    '</div>') if name else ""
            parts.append(head + (_section_lists(lists, 13.5) if lists else
                                 '<div style="font-size:13.5px;color:#6b7280;">(목록 없음)</div>'))
        rows.append(box("지금 관심사", "".join(parts) + (
            f'<div style="margin-top:10px;font-size:13px;">{file_link}</div>' if file_link else "")))
    if out.help:
        if req.empty and not req.help and not out.too_big:
            rows.append(notice("메일에서 명령을 찾지 못했습니다. 아래처럼 한 줄에 하나씩 '이름: 값' 으로 적어 주세요."))
        rows.append(box("메일 창구 쓰는 법", _help_html()))

    n_found = sum(min(len(f.papers), LOOKUP_SHOW) for f in out.found)
    if out.error:
        heading = "요청을 처리하지 못했어요"
    elif out.saved:
        heading = "관심사를 고쳤어요"
    elif out.edit_error:
        heading = "관심사를 고치지 못했어요"
    elif e is not None:
        heading = "관심사는 그대로예요"
    elif out.found:
        heading = f"찾은 논문 {n_found}편"
    elif out.overview is not None:
        heading = "지금 관심사"
    else:
        heading = "메일 창구 쓰는 법"
    bits = []
    if e is not None:
        add_n = sum(len(v) for v in e.added.values())
        rm_n = sum(len(v) for v in e.removed.values())
        if add_n:
            bits.append(f"{add_n}개 더함")
        if rm_n:
            bits.append(f"{rm_n}개 뺌")
    if out.found and heading != f"찾은 논문 {n_found}편":
        bits.append(f"찾은 논문 {n_found}편")
    if bits:
        sub = esc(" · ".join(bits))
    elif out.error:
        sub = "잠시 뒤 다시 보내 주세요."
    elif heading == "메일 창구 쓰는 법":
        sub = "이 주소로 메일을 보내면 관심사를 고치거나 바로 논문을 찾아 답장해 드려요."
    else:
        sub = "보내 주신 메일을 이렇게 처리했습니다."
    kicker = f"{korean_date(now.date())} {now.strftime('%H:%M')} · 메일 창구"
    footer = "<b>메일 창구</b> · 받은 메일을 규칙대로 읽어 처리합니다 (AI 아님). 찾기 출처는 Europe PMC 입니다."
    footer += impact_note([p for f in out.found for p in f.papers[:LOOKUP_SHOW]], now.date())
    pre = " / ".join(p.title for f in out.found for p in f.papers[:2]) or heading
    html_out = page(subject, kicker, heading, sub, rows, footer, "", pre)
    return Mail(subject, html_out, _reply_text(subject, out))


def _reply_text(subject: str, out: "Outcome") -> str:
    lines = [subject, ""]
    req = out.request
    if out.error:
        lines += [f"요청을 처리하다 문제가 생겼습니다. 잠시 뒤 다시 보내 주세요. ({out.error})", ""]
    if out.too_big:
        lines += ["메일이 너무 커서 읽지 않았습니다. 첨부 없이 글로만 다시 보내 주세요.", ""]
    for p in req.problems:
        lines.append(f"! {p}")
    if out.edit_error:
        lines += [f"관심사를 고치지 못했습니다: {out.edit_error}", ""]
    e = out.edit
    if e is not None:
        for title, lists in (("더한 것", e.added), ("뺀 것", e.removed), ("이미 있어 그대로 둔 것", e.duplicates)):
            for key, items in lists.items():
                lines += [f"[{title} · {SECTION_KO[key]}]"] + [f"- {x}" for x in items]
        if e.not_found:
            lines += ["[관심사에 없어 빼지 못한 것]"] + [f"- {x}" for x in e.not_found]
        lines.append("")
    for f in out.found:
        lines.append(f"[찾기 · {', '.join(f.terms)} · 최근 {f.days}일 · Europe PMC {f.total}편]")
        if f.problem:
            lines.append(f"! {f.problem}")
        for i, p in enumerate(f.papers[:LOOKUP_SHOW], 1):
            lines += [f"{i}. {p.title}", f"   {journal_text(p)} · {p.pub_date} · {p.url}"]
        if not f.papers and not f.problem:
            lines.append("찾은 논문이 없습니다.")
        lines += [f"모두 보기: {f.url}", ""]
    if out.overview is not None:
        lines.append("[지금 관심사]")
        for name, lists in out.overview:
            if name:
                lines.append(f"# 테마: {name}")
            for key, items in lists.items():
                lines += [f"## {SECTION_KO[key]}"] + [f"- {x}" for x in items]
        lines.append("")
    if out.help:
        lines.append(HELP)
    return "\n".join(lines)
