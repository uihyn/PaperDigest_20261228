"""메일의 받는 날과 다루는 기간. 이름(id)은 '종류-받는 날' 이고, Claude 요약 파일 이름으로도 쓴다.

  일일 daily-2026-12-16      2026-12-16 발송, 그날 새벽에 모은 논문
  주간 weekly-2026-12-21     2026-12-21(월) 발송, 12-14 ~ 12-20 에 모은 논문
  월간 monthly-2027-01-01    2027-01-01 발송, 2026년 12월에 모은 논문
  분기 quarterly-2027-01-01  2027-01-01 발송, 2026년 10~12월에 모은 논문

'모은 날'은 논문이 매일 메일에 실린 날(Paper.day)이다.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from .config import WEEKDAY_NAMES, Config

KINDS = ("daily", "weekly", "monthly", "quarterly")
KIND_NAMES = {"daily": "일일", "weekly": "주간", "monthly": "월간", "quarterly": "분기"}
DAILY_MAIL = "일일 새 논문"          # 메일 이름 (제목 맨 앞): 일일 새 논문 · 주간/월간/분기 주목 논문


def korean_date(d: dt.date, weekday: bool = True) -> str:
    s = f"{d.month}월 {d.day}일"
    return f"{s} ({WEEKDAY_NAMES[d.weekday()]})" if weekday else s


@dataclass(frozen=True)
class Period:
    kind: str
    send_date: dt.date
    start: dt.date
    end: dt.date

    @property
    def id(self) -> str:
        return f"{self.kind}-{self.send_date.isoformat()}"

    @property
    def name(self) -> str:
        return KIND_NAMES[self.kind]

    @property
    def mail_name(self) -> str:
        """메일 이름 (제목 맨 앞): '주간 주목 논문'."""
        return DAILY_MAIL if self.kind == "daily" else f"{self.name} 주목 논문"

    @property
    def title(self) -> str:
        return {"daily": "오늘", "weekly": "지난주", "monthly": "지난달", "quarterly": "지난 분기"}[self.kind]

    @property
    def short_label(self) -> str:
        """메일 제목에 쓰는 짧은 기간: '12월 14~20일', '2026년 12월', '2026년 4분기'."""
        if self.kind == "daily":
            return korean_date(self.start, False)
        if self.kind == "weekly":
            if self.start.month == self.end.month:
                return f"{self.start.month}월 {self.start.day}~{self.end.day}일"
            return f"{korean_date(self.start, False)}~{korean_date(self.end, False)}"
        if self.kind == "monthly":
            return f"{self.start.year}년 {self.start.month}월"
        return f"{self.start.year}년 {(self.start.month - 1) // 3 + 1}분기"

    @property
    def range_label(self) -> str:
        if self.kind == "daily":
            return korean_date(self.start)
        if self.kind == "weekly":
            if self.start.month == self.end.month:
                return f"{self.start.month}월 {self.start.day}일 ~ {self.end.day}일"
            return f"{korean_date(self.start, False)} ~ {korean_date(self.end, False)}"
        if self.kind == "monthly":
            return f"{self.start.year}년 {self.start.month}월"
        q = (self.start.month - 1) // 3 + 1
        return f"{self.start.year}년 {q}분기 ({self.start.month}~{self.end.month}월)"

    def contains(self, day: str) -> bool:
        return self.start.isoformat() <= day <= self.end.isoformat()


def daily(send_date: dt.date) -> Period:
    return Period("daily", send_date, send_date, send_date)


def weekly(send_date: dt.date) -> Period:
    return Period("weekly", send_date, send_date - dt.timedelta(days=7), send_date - dt.timedelta(days=1))


def monthly(send_date: dt.date) -> Period:
    first = send_date.replace(day=1)
    end = first - dt.timedelta(days=1)
    return Period("monthly", send_date, end.replace(day=1), end)


def quarterly(send_date: dt.date) -> Period:
    q_first = dt.date(send_date.year, 3 * ((send_date.month - 1) // 3) + 1, 1)
    end = q_first - dt.timedelta(days=1)
    start = dt.date(end.year, 3 * ((end.month - 1) // 3) + 1, 1)
    return Period("quarterly", send_date, start, end)


def due_on(d: dt.date, cfg: Config) -> list[Period]:
    """d 가 받는 날인 정기 메일 (설정에서 켠 것만)."""
    out = []
    if cfg.weekly.enabled and d.weekday() == cfg.weekly_day:
        out.append(weekly(d))
    if cfg.monthly.enabled and d.day == 1:
        out.append(monthly(d))
    if cfg.quarterly.enabled and d.day == 1 and d.month in (1, 4, 7, 10):
        out.append(quarterly(d))
    return out


def recent(today: dt.date, cfg: Config, back: int = 6, ahead: int = 0) -> list[Period]:
    """받는 날이 [today-back, today+ahead] 인 정기 메일, 받는 날 순."""
    out = []
    for i in range(-back, ahead + 1):
        out.extend(due_on(today + dt.timedelta(days=i), cfg))
    return out


def parse_id(pid: str) -> Period:
    m = re.fullmatch(r"(daily|weekly|monthly|quarterly)-(\d{4}-\d{2}-\d{2})", pid.strip())
    if not m:
        raise ValueError(f"'{pid}' 은(는) 메일 이름이 아닙니다 (예: daily-2026-12-16, weekly-2026-12-21).")
    d = dt.date.fromisoformat(m.group(2))
    return {"daily": daily, "weekly": weekly, "monthly": monthly, "quarterly": quarterly}[m.group(1)](d)
