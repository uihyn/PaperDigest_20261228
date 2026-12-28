"""자동 실행. 실행할 때마다 '그때까지 안 한 일'만 한다. 같은 일을 두 번 하지 않는다.

  1. Claude 예약 작업이 claude/ 갈래에 올린 요약을 data 갈래로 옮긴다
  2. 오늘 아직 안 모았으면 (보내는 시각 3시간 전부터) 새 논문을 모은다 (Europe PMC 가 잠시 안 되면 다음 실행에서 다시)
     모은 논문에 빠진 저자 소속과 학술지 IF 도 찾아 둔다 (details.py)
  3. Claude 가 요약할 때 읽을 전문을 받아 둔다: 오늘 매일 메일의 논문, 받는 날이 다가온 정기 메일의 후보
     (모은 뒤에 PMC 에 올라온 전문도 찾도록 PMC 번호를 하루 한 번 다시 확인한다)
  4. 보내는 시각(기본 07:00)이 되면 매일 메일을 보낸다 (25분 안이면 기다렸다가). 그때까지 온 Claude 요약이 있으면 싣고,
     없으면 초록에서 고른 문장으로 보낸다 (요약을 기다리느라 늦추지 않음)
  5. 정기 메일: Claude 요약이 있으면 요약 메일, 저녁(review.wait_until)까지 없으면 후보 메일
  그 앞에 메일 창구: 받은편지함의 요청('키워드: …', '찾기: …')을 처리하고 답장한다 (inbox.py)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import details, europepmc, impact, inbox, mailer, periods, render, review
from .config import Config
from .interests import Interests
from .mailer import MailError, Secrets
from .match import Matcher
from .models import Paper
from .periods import korean_date
from .store import Store, normalize_title, open_data

log = logging.getLogger("paperdigest")

COLLECT_LEAD = dt.timedelta(hours=3)       # 보내는 시각 3시간 전부터 모은다 (GitHub 예약 실행이 늦어 새벽에 와도 미리 모아 둠)
MAX_WAIT = dt.timedelta(minutes=25)        # 보내는 시각까지 이만큼 안이면 기다렸다 보낸다
DAILY_CATCHUP_DAYS = 7                     # 매일 메일을 며칠 놓쳤으면 그 논문까지 모아 보낸다
DOWN_ALARM = dt.timedelta(hours=24)        # Europe PMC 가 이만큼 계속 안 되면 실패(빨간 X)로 알린다 (하루 한 번). 그보다 짧으면 ⚠ 만
LATE_NOTE = dt.timedelta(minutes=30)       # 매일 메일이 보내는 시각보다 이만큼 늦고 그 까닭이 검색 서버면 메일에 적는다
FULLTEXT_TRIES = 4                         # 서버가 바빠 못 받은 전문을 하루에 다시 묻는 횟수. 공개된 전문이 없으면 다음 날 다시
FULLTEXT_BUDGET = 8 * 60                   # 한 번 실행에서 전문 받기에 쓸 최대 초 (나머지는 다음 실행에서)
FULLTEXT_MARGIN = 3 * 60                   # 보내는 시각 앞에서는 이만큼 남기고 멈춘다 (매일 메일이 늦지 않게)
DETAILS_BUDGET = 3 * 60                    # 한 번 실행에서 저자 소속·학술지 IF 찾기에 쓸 최대 초
DETAILS_BUDGET_LATE = 60                   # 메일 보낼 시각이 코앞이거나 지났으면 이만큼만
PMCID_DAYS = 100                           # 모은 지 이만큼 안 된 논문은 PMC 번호가 생겼는지 다시 본다 (분기 메일까지)


def now_local(cfg: Config) -> dt.datetime:
    fixed = os.environ.get("PAPERDIGEST_NOW", "").strip()   # 시험용: 2026-12-21T07:00
    if fixed:
        t = dt.datetime.fromisoformat(fixed)
        return t if t.tzinfo else t.replace(tzinfo=cfg.tz)
    return dt.datetime.now(cfg.tz)


@dataclass
class Context:
    repo: Path
    cfg: Config
    interests: Interests
    store: Store
    secrets: Secrets
    now: dt.datetime
    finder: Callable = europepmc.find
    pmcids: Callable[[list[str]], dict[str, str]] = europepmc.find_pmcids
    fulltext: Callable[[Paper], str] = field(default_factory=europepmc.FullText)
    affiliations: Callable = details.fill_affiliations
    approximate: Callable[[list[str]], float | None] = impact.approximate
    sender: Callable = mailer.send
    sleep: Callable[[float], None] = time.sleep
    timer: Callable[[], float] = time.monotonic
    mailbox: Callable | None = None        # 메일 창구 받은편지함 (시험용으로 바꿔 끼움)
    searcher: Callable = europepmc.quick_search  # 메일 창구 '찾기'
    push: bool = True
    report: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)   # 실패는 아니지만 알릴 것 (다음 실행에서 알아서 다시 함)
    errors: list[str] = field(default_factory=list)
    mail_off: bool = False                 # 메일 비밀값이 없으면 보내지 않고 모으기만 한다

    def __post_init__(self) -> None:
        self._t0 = self.timer()
        self.journals = impact.Journals(self.repo, self.store.journals, self.today)

    @property
    def today(self) -> dt.date:
        return self.now.date()

    def clock(self) -> dt.datetime:
        """지금 시각 (now 는 실행을 시작한 때라, 모으기 등에 걸린 시간을 더한다)."""
        return self.now + dt.timedelta(seconds=self.timer() - self._t0)

    def wait_until(self, t: dt.datetime) -> None:
        left = (t - self.clock()).total_seconds()
        if left > 0:
            self.sleep(left)
        self.now, self._t0 = max(t, self.clock()), self.timer()

    def at(self, t: dt.time, day: dt.date | None = None) -> dt.datetime:
        return dt.datetime.combine(day or self.today, t, tzinfo=self.cfg.tz)

    def note(self, line: str) -> None:
        log.info(line)
        self.report.append(line)

    def commit(self, message: str) -> None:
        self.store.commit(message, push=self.push)


# --------------------------------------------------------------------------- 모으기


def matchers(interests: Interests) -> list[tuple[str, Matcher]]:
    return [(p.name, Matcher(p)) for p in interests.profiles]


def collect(ctx: Context) -> list[Paper]:
    st = ctx.store.state
    end = ctx.now.astimezone(dt.timezone.utc).date()
    if st.get("collected_through"):
        start = min(dt.date.fromisoformat(st["collected_through"]), end)
        start = max(start, end - dt.timedelta(days=30))
    else:
        start = end - dt.timedelta(days=ctx.cfg.first_run_days)
    found, hits = ctx.finder(ctx.interests.profiles, start, end, ctx.cfg.include_preprints,
                             min_year=ctx.today.year - 1)
    recent = ctx.store.recent(120)
    known = {p.key for p in recent}
    known_titles = {normalize_title(p.title) for p in recent}
    preprint_titles = {normalize_title(p.title): p.key for p in recent if p.preprint}
    kept: list[Paper] = []
    ms = matchers(ctx.interests)
    for p in europepmc.unique_by_title(found):
        if p.key in known:
            continue
        if p.preprint and normalize_title(p.title) in known_titles:
            continue   # 이미 소개한 논문의 다른 판·다른 서버 프리프린트
        themes = {}
        for name, m in ms:
            tm = m.evaluate(p)
            if tm:
                themes[name] = tm
        if not themes:
            continue
        p.themes = themes
        p.day = ctx.today.isoformat()
        if not p.preprint:
            p.published_from = preprint_titles.get(normalize_title(p.title), "")
        kept.append(p)
    ctx.store.add_papers(kept)
    batch = {"at": ctx.now.isoformat(timespec="minutes"), "from": start.isoformat(), "to": end.isoformat(),
             "hits": hits, "kept": len(kept)}
    down = st.pop("collect_down", None)    # 검색 서버가 안 되던 동안 (매일 메일에 늦은 까닭을 적을 때 씀)
    if down:
        batch["down_since"] = down.get("since", "")
    st["batches"][ctx.today.isoformat()] = batch
    st["collected_through"] = end.isoformat()
    ctx.note(f"모으기: Europe PMC {start} ~ {end} 에 들어온 논문 중 검색식에 맞는 {hits}편 → 새 관심 논문 {len(kept)}편")
    ctx.commit(f"모음 {ctx.today}: 새 관심 논문 {len(kept)}편")
    return kept


# --------------------------------------------------------------------------- 매일 메일


def next_periodic_label(ctx: Context) -> str:
    for i in range(1, 8):
        d = ctx.today + dt.timedelta(days=i)
        for period in periods.due_on(d, ctx.cfg):
            if period.kind == "weekly":
                return f"{korean_date(d)} {period.mail_name}"
    return ""


def send_mail(ctx: Context, mail: render.Mail) -> bool:
    if ctx.mail_off:
        ctx.note(f"보내지 못함 (메일 비밀값 없음): {mail.subject}")
        return False
    try:
        ctx.sender(mail, ctx.secrets, ctx.cfg)
    except MailError as e:
        ctx.errors.append(f"{mail.subject}: {e}")
        log.error("✘ %s", e)
        return False
    ctx.note(f"보냄: {mail.subject}")
    return True


def late_note(ctx: Context) -> str:
    """검색 서버(Europe PMC)가 안 돼 매일 메일이 늦었으면 그 까닭 한 줄 (아니면 "")."""
    send_at = ctx.at(ctx.cfg.send_time)
    since = (ctx.store.batch(ctx.today.isoformat()) or {}).get("down_since")
    if not since or ctx.now < send_at + LATE_NOTE:
        return ""
    try:
        t = dt.datetime.fromisoformat(since)
    except (TypeError, ValueError):
        return ""
    t = t.replace(tzinfo=ctx.cfg.tz) if t.tzinfo is None else t.astimezone(ctx.cfg.tz)
    when = t.strftime("%H:%M") if t.date() == ctx.today else f"{korean_date(t.date())} {t:%H:%M}"
    return (f"논문 검색 서버(Europe PMC)가 {when}부터 한동안 응답하지 않아 평소({send_at:%H:%M})보다 늦게 보냅니다. "
            "그사이 들어온 논문도 모두 담았습니다.")


def send_daily(ctx: Context) -> None:
    if not ctx.cfg.daily_enabled:
        return
    late = late_note(ctx)
    for profile in ctx.interests.profiles:
        if "daily" not in profile.mails:
            continue
        last = ctx.store.state["daily"].get(profile.name, "")
        if last >= ctx.today.isoformat():
            continue
        start = ctx.today - dt.timedelta(days=DAILY_CATCHUP_DAYS)
        if last:
            start = max(start, dt.date.fromisoformat(last) + dt.timedelta(days=1))
        papers = [p for p in ctx.store.papers(start, ctx.today) if profile.name in p.themes]
        reviews = review.daily_results(ctx.store, ctx.cfg, profile, papers)
        if papers or ctx.cfg.daily_send_when_empty:
            missing = bool(papers) and not reviews and ctx.cfg.daily_reviewed \
                and review.daily_in_use(ctx.store, ctx.today)      # 늘 오던 요약이 오늘만 안 왔으면 메일에 한 줄
            ctx.journals.label(papers)
            mail = render.daily(papers, profile, ctx.cfg, ctx.today, next_periodic_label(ctx), late=late,
                                reviews=reviews, missing=missing)
            if not send_mail(ctx, mail):
                continue
        else:
            ctx.note(f"매일 메일{' · ' + profile.name if profile.name else ''}: 새 관심 논문이 없어 보내지 않음")
        ctx.store.state["daily"][profile.name] = ctx.today.isoformat()
        ctx.commit(f"매일 메일 {ctx.today}{' · ' + profile.name if profile.name else ''}: {len(papers)}편"
                   + (f" (Claude 평가 {len(reviews)}편)" if reviews else ""))


# --------------------------------------------------------------------------- 전문 받아 두기


def _tries(ctx: Context) -> dict[str, int]:
    """오늘 전문(논문 key)과 PMC 번호("PMC")를 물어본 횟수. 날이 바뀌면 처음부터 다시 센다."""
    today = ctx.today.isoformat()
    if ctx.store.state.get("fulltext", {}).get("day") != today:
        ctx.store.state["fulltext"] = {"day": today, "tries": {}}
    return ctx.store.state["fulltext"]["tries"]


def refresh_pmcids(ctx: Context) -> None:
    """모은 뒤에 PMC 번호가 생긴 논문을 찾아 기록에 더한다 (하루 한 번). 학술지 논문은 모은 날에는 번호가 없다가 며칠 안에
    공개 전문이 올라오는 일이 많다. 번호가 있으면 전문을 받을 수 있고 메일에 '전문 (PMC)' 링크도 붙는다."""
    tries = _tries(ctx)
    papers = [p for p in ctx.store.recent(PMCID_DAYS) if p.pmid and not p.pmcid]
    if not papers or tries.get("PMC", 0) >= FULLTEXT_TRIES:
        return
    try:
        found = ctx.pmcids([p.pmid for p in papers])
    except europepmc.SourceError as e:
        log.info("PMC 번호를 확인하지 못했습니다 (다음 실행에서 다시): %s", e)
        tries["PMC"] = tries.get("PMC", 0) + 1
        return
    tries["PMC"] = FULLTEXT_TRIES
    n = ctx.store.update_papers({p.key: {"pmcid": found[p.pmid]} for p in papers if p.pmid in found})
    if n:
        ctx.note(f"PMC 번호 확인: 모은 뒤에 공개 전문이 올라온 논문 {n}편")


def _fulltext_wanted(ctx: Context):
    """전문을 받아 둘 논문, 먼저 읽을 것부터: 아직 안 보낸 오늘 매일 메일의 논문, 그다음 받는 날이 오늘·내일인 정기 메일의 후보."""
    due = periods.recent(ctx.today, ctx.cfg, back=0, ahead=1)
    unsent = any("daily" in p.mails and ctx.store.state["daily"].get(p.name, "") < ctx.today.isoformat()
                 for p in ctx.interests.profiles)
    if ctx.cfg.daily_reviewed and unsent:
        due.insert(0, periods.daily(ctx.today))
    tries = _tries(ctx)
    seen: set[str] = set()
    for period in due:
        if ctx.store.review(period.id) is not None:
            continue
        for sec in review.build_sections(ctx.store, ctx.cfg, ctx.interests, period):
            for p in review.reading_list(sec, ctx.cfg.review_full_text):
                if p.key in seen or ctx.store.has_fulltext(p.key) or tries.get(p.key, 0) >= FULLTEXT_TRIES:
                    continue
                seen.add(p.key)
                yield p


def prepare_fulltext(ctx: Context, budget: float = FULLTEXT_BUDGET) -> None:
    """Claude 가 요약할 때 읽을 전문을 받아 둔다. 끝나면 오늘 기록에 prepared 를 적는다 (예약 작업이 이것을 보고 시작함)."""
    if ctx.cfg.review_full_text > 0:
        deadline = ctx.timer() + budget
        refresh_pmcids(ctx)
        tries = _tries(ctx)
        got = 0
        for p in _fulltext_wanted(ctx):
            if ctx.timer() > deadline:     # 서버가 느릴 때 실행이 너무 길어지지 않게
                ctx.note("전문 받기: 오래 걸려 나머지는 다음 실행에서 받습니다")
                break
            try:
                text = ctx.fulltext(p)
            except europepmc.SourceError:  # 서버가 바쁨: 다음 실행에서 다시
                tries[p.key] = tries.get(p.key, 0) + 1
                continue
            tries[p.key] = FULLTEXT_TRIES  # 받았거나 공개된 전문이 없음: 오늘은 더 묻지 않는다
            if text:
                ctx.store.save_fulltext(p.key, text)
                got += 1
        if got:
            ctx.note(f"전문 받기: {got}편")
    batch = ctx.store.batch(ctx.today.isoformat())
    if batch is not None:
        batch["prepared"] = True
    ctx.commit("전문 받아 둠")


# --------------------------------------------------------------------------- 정기 메일


def send_periodic(ctx: Context, force: bool) -> None:
    send_at = ctx.at(ctx.cfg.send_time)
    wait_until = ctx.at(ctx.cfg.wait_until)
    for period in periods.recent(ctx.today, ctx.cfg, back=6):
        status = ctx.store.state["periodic"].setdefault(period.id, {})
        data = ctx.store.review(period.id)
        for profile in ctx.interests.profiles:
            if period.kind not in profile.mails:
                continue
            mode = status.get(profile.name, {}).get("mode")
            if mode in ("review", "empty"):
                continue
            sec = review.build_section(ctx.store, ctx.cfg, profile, period, data)
            label = f"{period.name} 메일 {period.id}" + (f" · {profile.name}" if profile.name else "")
            if not sec.candidates:
                status[profile.name] = {"mode": "empty", "at": ctx.now.isoformat(timespec="minutes")}
                ctx.note(f"{label}: 이 기간에 관심 논문이 없어 보내지 않음")
                ctx.commit(f"{period.id}: 관심 논문 없음")
                continue
            ctx.journals.label(sec.candidates)
            rsec = review.section_data(data, profile.name)
            due = force or period.send_date < ctx.today or ctx.now >= send_at
            if rsec is not None:
                if not due:
                    continue
                picks = review.picks_of(sec, rsec, ctx.cfg)
                mail = render.periodic(period, profile, ctx.cfg, sec.candidates, rsec, picks, late=(mode == "fallback"))
                if send_mail(ctx, mail):
                    status[profile.name] = {"mode": "review", "at": ctx.now.isoformat(timespec="minutes"),
                                            "papers": len(picks)}
                    ctx.commit(f"{period.id}: Claude 요약 메일 ({len(picks)}편)")
            elif mode == "fallback":
                continue   # 후보 메일은 보냈고 요약을 기다리는 중
            elif force or period.send_date < ctx.today or ctx.now >= wait_until:
                mail = render.periodic(period, profile, ctx.cfg, sec.candidates, None, [])
                if send_mail(ctx, mail):
                    status[profile.name] = {"mode": "fallback", "at": ctx.now.isoformat(timespec="minutes")}
                    ctx.commit(f"{period.id}: 후보 메일 (요약 전)")
            else:
                ctx.note(f"{label}: Claude 요약을 기다리는 중 (없으면 {ctx.cfg.wait_until.strftime('%H:%M')} 뒤 후보 메일)")


# --------------------------------------------------------------------------- 한 번 실행


def collect_failed(ctx: Context, e: europepmc.SourceError, force: bool) -> None:
    """모으기 실패. 일시 오류면 다음 자동 실행이 다시 모은다 (collected_through 가 그대로라 그사이 논문도 빠지지 않음).

    검색 서버 장애는 보통 몇 시간 안에 풀리고 따로 할 일도 없으므로 ⚠ 경고만 남긴다 (실행은 초록 체크).
    하루(DOWN_ALARM) 넘게 계속 안 될 때만 하루 한 번 실패(빨간 X)로 알린다."""
    st = ctx.store.state
    if not e.transient:
        ctx.errors.append(f"모으기 실패: {e}")
        return
    down = st.get("collect_down") or {}
    try:
        since = dt.datetime.fromisoformat(down["since"])
        if since.tzinfo is None:
            since = since.replace(tzinfo=ctx.cfg.tz)
    except (KeyError, TypeError, ValueError):
        since = ctx.now
    st["collect_down"] = {"since": since.isoformat(timespec="minutes"), "tries": int(down.get("tries", 0) or 0) + 1}
    if force:
        ctx.errors.append(f"모으기: Europe PMC(논문 검색 서버)가 잠시 응답하지 않아 이번에는 논문을 모으지 못했습니다 ({e}). "
                          "몇 분 뒤 다시 실행해 보세요.")
        return
    if ctx.now - since >= DOWN_ALARM and st.get("collect_alarm") != ctx.today.isoformat():
        st["collect_alarm"] = ctx.today.isoformat()
        t = since.astimezone(ctx.cfg.tz)
        ctx.errors.append(f"모으기: Europe PMC(논문 검색 서버)가 {korean_date(t.date())} {t:%H:%M}부터 하루 넘게 응답하지 않아 "
                          f"매일 메일을 보내지 못하고 있습니다 ({e}). 자동 실행마다 계속 다시 모으고, 서버가 돌아오면 그사이 "
                          "논문까지 빠짐없이 보냅니다. 며칠째 이어지면 Claude 에게 알려 주세요.")
        return
    ctx.warnings.append(f"모으기: Europe PMC(논문 검색 서버)가 잠시 응답하지 않아 다음 자동 실행에서 다시 모읍니다 ({e}). "
                        "그사이 나온 논문도 그때 함께 모읍니다.")


def schedule_note(cron: str, now: dt.datetime) -> str:
    """GitHub 예약 실행이면 원래 시각과 얼마나 늦게 시작했는지 한 줄 (실행 기록의 진단용). cron 은 'M H * * *' (세계 표준시)."""
    parts = cron.split()
    if len(parts) != 5 or parts[2:] != ["*", "*", "*"] or not (parts[0].isdigit() and parts[1].isdigit()):
        return ""
    utc = now.astimezone(dt.timezone.utc)
    try:
        planned = utc.replace(hour=int(parts[1]), minute=int(parts[0]), second=0, microsecond=0)
    except ValueError:
        return ""
    if planned > utc:
        planned -= dt.timedelta(days=1)
    late = int((utc - planned).total_seconds() // 60)
    when = planned.astimezone(now.tzinfo).strftime("%H:%M")
    if late < 10:
        return f"예약 실행: {when} 예정"
    gap = f"{late // 60}시간 {late % 60}분" if late >= 60 else f"{late}분"
    return f"예약 실행: {when} 예정이던 실행을 GitHub 가 {gap} 늦게 시작했습니다"


def take_reviews(ctx: Context) -> None:
    imported = review.import_reviews(ctx.repo, ctx.store, ctx.cfg, ctx.interests)
    if imported:
        ctx.note("Claude 요약 도착: " + ", ".join(imported))
        ctx.commit("Claude 요약 옮김: " + ", ".join(imported))


def tick(ctx: Context, force: bool = False) -> None:
    send_at = ctx.at(ctx.cfg.send_time)
    if ctx.store.batch(ctx.today.isoformat()) is None:
        if force or ctx.now >= send_at - COLLECT_LEAD:
            try:
                collect(ctx)
            except europepmc.SourceError as e:   # 검색 서버가 잠시 안 돼도 정기 메일 등 나머지 일은 한다
                log.warning("모으기 실패: %s", e)
                collect_failed(ctx, e, force)
        else:
            ctx.note(f"모으기: 아직 이릅니다 ({(send_at - COLLECT_LEAD).strftime('%H:%M')}부터)")
    has_batch = ctx.store.batch(ctx.today.isoformat()) is not None
    if has_batch:
        early = send_at - ctx.clock() > dt.timedelta(seconds=DETAILS_BUDGET + FULLTEXT_MARGIN)
        try:
            details.prepare(ctx, DETAILS_BUDGET if early else DETAILS_BUDGET_LATE)
        except Exception as e:   # 덧붙이는 정보 때문에 메일이 막히지 않게
            log.exception("저자 소속·학술지 IF 오류")
            ctx.warnings.append(f"저자 소속·학술지 IF 를 찾다 문제가 생겨 빠진 채로 보냅니다: {e}")
    prepared = False
    if has_batch and not force and ctx.now < send_at:
        left = (send_at - ctx.clock()).total_seconds()
        if left > FULLTEXT_MARGIN:      # 보내는 시각이 코앞이면 메일부터 보내고 받는다
            prepare_fulltext(ctx, min(FULLTEXT_BUDGET, left - FULLTEXT_MARGIN))
            prepared = True
        wait = send_at - ctx.clock()
        if wait <= MAX_WAIT:
            ctx.note(f"보내는 시각 {send_at.strftime('%H:%M')} 까지 {max(0, int(wait.total_seconds() // 60))}분 기다립니다")
            ctx.wait_until(send_at)
            take_reviews(ctx)           # 기다리는 동안 올라온 일일 요약까지 싣는다
    if has_batch and (force or ctx.now >= send_at):
        send_daily(ctx)
    if has_batch and not prepared:
        prepare_fulltext(ctx)
    send_periodic(ctx, force)


def run_once(repo: Path, cfg: Config, interests: Interests, secrets: Secrets, now: dt.datetime,
             force: bool = False, **overrides) -> Context:
    """Actions 한 번 실행: data 갈래 열기 → Claude 요약 옮기기 → tick → 기록 올리기."""
    store = Store(open_data(repo, create=True), now.date())
    ctx = Context(repo=repo, cfg=cfg, interests=interests, store=store, secrets=secrets, now=now, **overrides)
    take_reviews(ctx)
    if not secrets.ready:
        ctx.mail_off = True
        ctx.errors.append("메일 비밀값이 없어 메일을 보내지 못했습니다: " + ", ".join(secrets.missing())
                          + " (저장소 Settings → Secrets and variables → Actions 에 넣으세요. 논문 모으기는 계속합니다)")
    try:
        inbox.check(ctx, mailbox=ctx.mailbox, searcher=ctx.searcher)
    except Exception as e:   # 메일 창구에 문제가 있어도 매일·정기 메일은 보낸다
        log.exception("메일 창구 오류")
        ctx.errors.append(f"메일 창구 오류: {e}")
    tick(ctx, force)
    ctx.commit(f"기록 {ctx.now.strftime('%Y-%m-%d %H:%M')}")
    return ctx


def test_mail(repo: Path, cfg: Config, interests: Interests, secrets: Secrets, now: dt.datetime,
              finder: Callable = europepmc.find, sender: Callable = mailer.send,
              affiliations: Callable = details.fill_affiliations, approximate: Callable = impact.approximate) -> list[str]:
    """시험 메일: 지난 며칠의 실제 논문으로 [시험] 매일 메일을 보낸다. 기록은 바꾸지 않는다."""
    end = now.astimezone(dt.timezone.utc).date()
    start = end - dt.timedelta(days=cfg.first_run_days)
    found, hits = finder(interests.profiles, start, end, cfg.include_preprints, min_year=now.year - 1)
    journals = impact.Journals(repo, {}, now.date())
    sent = []
    for profile in interests.profiles:
        m = Matcher(profile)
        papers = []
        for p in found:
            tm = m.evaluate(p)
            if tm:
                p.themes[profile.name] = tm
                papers.append(p)
        papers.sort(key=lambda p: -p.match(profile.name).score)
        details.complete(papers, journals, DETAILS_BUDGET, cfg.daily_max_cards, affiliations, approximate)
        mail = render.daily(papers, profile, cfg, now.date(), test=True)
        sender(mail, secrets, cfg)
        sent.append(f"{mail.subject} (검색식에 맞는 {hits}편 중 관심 논문 {len(papers)}편)")
    return sent


def dump(papers: list[Paper], limit: int = 40) -> str:
    return "\n".join(json.dumps(p.to_dict(), ensure_ascii=False) for p in papers[:limit])
