"""config.toml 읽기: 메일 시각, 정기 메일 편수 같은 설정. 빠진 값은 기본값을 쓴다."""

from __future__ import annotations

import datetime as dt
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

WEEKDAYS = {
    "월": 0, "월요일": 0, "mon": 0, "monday": 0,
    "화": 1, "화요일": 1, "tue": 1, "tuesday": 1,
    "수": 2, "수요일": 2, "wed": 2, "wednesday": 2,
    "목": 3, "목요일": 3, "thu": 3, "thursday": 3,
    "금": 4, "금요일": 4, "fri": 4, "friday": 4,
    "토": 5, "토요일": 5, "sat": 5, "saturday": 5,
    "일": 6, "일요일": 6, "sun": 6, "sunday": 6,
}
WEEKDAY_NAMES = "월화수목금토일"


class ConfigError(ValueError):
    pass


@dataclass
class PeriodConfig:
    enabled: bool = True
    min_papers: int = 2
    max_papers: int = 5

    @property
    def count_label(self) -> str:
        if not self.min_papers:
            return f"최대 {self.max_papers}편"
        if self.min_papers == self.max_papers:
            return f"{self.max_papers}편"
        return f"{self.min_papers}~{self.max_papers}편"


@dataclass
class Config:
    timezone: str = "Asia/Seoul"
    send_time: dt.time = dt.time(7, 0)
    daily_enabled: bool = True
    daily_max_cards: int = 15
    daily_min_card_score: float = 3.0
    daily_send_when_empty: bool = False
    daily_summaries: int = 10              # 매일 메일에서 Claude 가 요약할 최대 편수 (0 이면 요약 없이 초록 발췌만)
    weekly_day: int = 0
    weekly: PeriodConfig = field(default_factory=lambda: PeriodConfig(True, 2, 5))
    monthly: PeriodConfig = field(default_factory=lambda: PeriodConfig(True, 3, 10))
    quarterly: PeriodConfig = field(default_factory=lambda: PeriodConfig(True, 10, 10))
    must_read_score: int = 7
    wait_until: dt.time = dt.time(18, 0)
    review_candidates: int = 40
    review_full_text: int = 10
    first_run_days: int = 7
    include_preprints: bool = True
    sender_name: str = "논문 알리미"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    inbox_enabled: bool = True             # 메일 창구: 보내는 계정 받은편지함의 요청 메일 읽기
    inbox_max_per_run: int = 10
    imap_host: str = "imap.gmail.com"

    @property
    def tz(self) -> dt.tzinfo:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(self.timezone)
        except Exception:
            if self.timezone == "Asia/Seoul":
                return dt.timezone(dt.timedelta(hours=9), "KST")
            raise ConfigError(f"timezone '{self.timezone}' 을(를) 알 수 없습니다 (예: Asia/Seoul).") from None

    def period(self, kind: str) -> PeriodConfig:
        if kind == "daily":     # 최소 편수 없음: 요약할 만한 논문이 없으면 요약도 없다
            return PeriodConfig(self.daily_reviewed, 0, self.daily_summaries)
        return {"weekly": self.weekly, "monthly": self.monthly, "quarterly": self.quarterly}[kind]

    @property
    def daily_reviewed(self) -> bool:
        """매일 메일도 Claude 가 평가·요약하는지."""
        return self.daily_enabled and self.daily_summaries > 0

    def enabled(self, kind: str) -> bool:
        return self.daily_enabled if kind == "daily" else self.period(kind).enabled


def _time(value, name: str) -> dt.time:
    m = re.fullmatch(r"\s*(\d{1,2})[:시]\s*(\d{2})\s*분?\s*", str(value))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ConfigError(f"{name} 은(는) \"07:00\" 처럼 24시간 형식으로 적어 주세요 (지금: {value!r}).")
    return dt.time(int(m.group(1)), int(m.group(2)))


def _papers(value, name: str) -> tuple[int, int]:
    s = str(value).strip()
    m = re.fullmatch(r"(\d{1,2})\s*(?:[-~]\s*(\d{1,2}))?\s*편?", s)
    if not m:
        raise ConfigError(f"{name}.papers 는 \"2-5\" 또는 10 처럼 적어 주세요 (지금: {value!r}).")
    lo = int(m.group(1))
    hi = int(m.group(2) or lo)
    if not 1 <= lo <= hi <= 30:
        raise ConfigError(f"{name}.papers 는 1~30 사이, 작은 수-큰 수 순서로 적어 주세요 (지금: {value!r}).")
    return lo, hi


def _bool(value, name: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ConfigError(f"{name} 은(는) true 또는 false 로 적어 주세요 (따옴표 없이, 지금: {value!r}).")


def _int(value, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise ConfigError(f"{name} 은(는) {lo}~{hi} 사이의 수로 적어 주세요 (지금: {value!r}).")
    return int(value)


def parse(text: str) -> Config:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"config.toml 형식 오류: {e}. 따옴표·= 기호를 확인하세요.") from None
    cfg = Config()
    if "timezone" in raw:
        cfg.timezone = str(raw["timezone"])
        _ = cfg.tz  # 알 수 없는 시간대면 여기서 ConfigError
    if "send_time" in raw:
        cfg.send_time = _time(raw["send_time"], "send_time")

    daily = raw.get("daily", {})
    if "enabled" in daily:
        cfg.daily_enabled = _bool(daily["enabled"], "daily.enabled")
    if "max_cards" in daily:
        cfg.daily_max_cards = _int(daily["max_cards"], "daily.max_cards", 1, 100)
    if "min_card_score" in daily:
        cfg.daily_min_card_score = float(_int(daily["min_card_score"], "daily.min_card_score", 0, 20))
    if "send_when_empty" in daily:
        cfg.daily_send_when_empty = _bool(daily["send_when_empty"], "daily.send_when_empty")
    if "summaries" in daily:
        cfg.daily_summaries = _int(daily["summaries"], "daily.summaries", 0, 30)

    for kind in ("weekly", "monthly", "quarterly"):
        sec = raw.get(kind, {})
        pc = cfg.period(kind)
        if "enabled" in sec:
            pc.enabled = _bool(sec["enabled"], f"{kind}.enabled")
        if "papers" in sec:
            pc.min_papers, pc.max_papers = _papers(sec["papers"], kind)
        if kind == "weekly" and "weekday" in sec:
            w = str(sec["weekday"]).strip().lower()
            if w not in WEEKDAYS:
                raise ConfigError(f"weekly.weekday 는 \"월\" ~ \"일\" 가운데 하나로 적어 주세요 (지금: {sec['weekday']!r}).")
            cfg.weekly_day = WEEKDAYS[w]

    review = raw.get("review", {})
    if "must_read_score" in review:
        cfg.must_read_score = _int(review["must_read_score"], "review.must_read_score", 0, 10)
    if "wait_until" in review:
        cfg.wait_until = _time(review["wait_until"], "review.wait_until")
    if "candidates" in review:
        cfg.review_candidates = _int(review["candidates"], "review.candidates", 5, 100)
    if "full_text" in review:
        cfg.review_full_text = _int(review["full_text"], "review.full_text", 0, 30)

    search = raw.get("search", {})
    if "first_run_days" in search:
        cfg.first_run_days = _int(search["first_run_days"], "search.first_run_days", 1, 60)
    if "preprints" in search:
        cfg.include_preprints = _bool(search["preprints"], "search.preprints")

    mail = raw.get("mail", {})
    if "sender_name" in mail:
        cfg.sender_name = str(mail["sender_name"])
    if "smtp_host" in mail:
        cfg.smtp_host = str(mail["smtp_host"])
    if "smtp_port" in mail:
        cfg.smtp_port = _int(mail["smtp_port"], "mail.smtp_port", 1, 65535)

    inbox = raw.get("inbox", {})
    if "enabled" in inbox:
        cfg.inbox_enabled = _bool(inbox["enabled"], "inbox.enabled")
    if "max_per_run" in inbox:
        cfg.inbox_max_per_run = _int(inbox["max_per_run"], "inbox.max_per_run", 1, 50)
    if "imap_host" in inbox:
        cfg.imap_host = str(inbox["imap_host"])

    if cfg.wait_until <= cfg.send_time:
        raise ConfigError("review.wait_until 은 send_time 보다 늦어야 합니다.")
    return cfg


def load(path: Path) -> Config:
    if not path.exists():
        return Config()
    return parse(path.read_text(encoding="utf-8"))
