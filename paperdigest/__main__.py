"""명령줄.

  python3 -m paperdigest workflow [자동|점검|시험 메일|지금 보내기]   GitHub Actions 가 부르는 명령
  python3 -m paperdigest review pending                            Claude 예약 작업: 요약을 기다리는 일일·정기 메일
  python3 -m paperdigest review collect                            (새벽) 오늘 논문 모으기가 끝나기를 기다림, 아직이면 Actions 를 깨움
  python3 -m paperdigest review start <이름>                        후보 보기 + review/<이름>.json 틀 만들기
  python3 -m paperdigest review check <이름>                        검사 (요약할 논문 정하고 요약 칸 더하기)
  python3 -m paperdigest interests                                 관심사.md·config.toml 이 읽히는지 확인
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import statistics
import sys
from pathlib import Path

from . import config as config_mod
from . import (affiliation, details, europepmc, impact, inbox, interests as interests_mod, mailer, periods, review, run,
               wake)
from .config import WEEKDAY_NAMES, Config, ConfigError
from .interests import MAIL_NAMES, Interests, InterestsError
from .match import Matcher, score_text
from .models import Paper
from .store import Store, StoreError, open_data

log = logging.getLogger("paperdigest")
ACTIONS = {"자동": "auto", "auto": "auto", "점검": "check", "check": "check", "시험 메일": "test", "시험메일": "test",
           "test": "test", "지금 보내기": "now", "지금보내기": "now", "now": "now"}


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)


def in_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path and lines:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def error(msg: str) -> None:
    if in_actions():
        print("::error::" + msg.replace("\n", "%0A"))
    log.error("✘ %s", msg)


def warning(msg: str) -> None:
    if in_actions():
        print("::warning::" + msg.replace("\n", "%0A"))
    log.warning("⚠ %s", msg)


def load_settings(repo: Path) -> tuple[Config, Interests]:
    cfg = config_mod.load(repo / "config.toml")
    ints = interests_mod.load(repo / "관심사.md")
    for w in ints.warnings:
        if in_actions():
            print("::warning::" + w)
        log.warning("! %s", w)
    return cfg, ints


# --------------------------------------------------------------------------- 점검


def describe_settings(cfg: Config, ints: Interests) -> list[str]:
    def onoff(kind):
        return cfg.enabled(kind)

    parts = [f"메일 시각 {cfg.send_time.strftime('%H:%M')} ({cfg.timezone})",
             "매일 메일 " + ("끔" if not onoff("daily") else f"켬 (Claude 요약 최대 {cfg.daily_summaries}편)"
                          if cfg.daily_reviewed else "켬 (Claude 요약 끔)")]
    if onoff("weekly"):
        parts.append(f"주간 {WEEKDAY_NAMES[cfg.weekly_day]}요일 {cfg.weekly.count_label}")
    if onoff("monthly"):
        parts.append(f"월간 1일 {cfg.monthly.count_label}")
    if onoff("quarterly"):
        parts.append(f"분기 {cfg.quarterly.count_label}")
    lines = ["✔ 설정 파일(config.toml): " + " · ".join(parts)]
    for p in ints.profiles:
        head = f"테마 '{p.name}'" if p.name else "관심사.md"
        mails = "·".join(MAIL_NAMES[k] for k in ("daily", "weekly", "monthly", "quarterly") if k in p.mails)
        lines.append(f"✔ {head}: 키워드 줄 {len(p.keywords)} · 주목 저자 {len(p.authors)} · 제외어 {len(p.exclude)} · "
                     f"연구 주제 {len(p.topics)} · 주장 {len(p.claims)} · 연구 요약 {len(p.summary)}자 · 받을 메일 {mails or '없음'}")
    lines.append(describe_search(ints))
    return lines


CHECK_SHOW = 15     # '점검'에서 보여 줄 논문 수
MANY_SEARCHES = 8   # 한 번 모을 때 Europe PMC 에 나눠 묻는 수가 이보다 많으면 알림 (모으기가 느려지고 서버 오류에 약해짐)


def describe_search(ints: Interests) -> str:
    """키워드·주목 저자로 만든 검색식이 Europe PMC 에 몇 번 나눠 묻게 되는지 (관심사를 늘릴 때 보는 눈금)."""
    clauses = europepmc.interest_clauses(ints.profiles)
    n = len(europepmc.chunk_groups(clauses))
    head = f"검색식: 키워드 줄·주목 저자 {len(clauses)}개 → 한 번 모을 때 Europe PMC 에 {n}번 나눠 찾음"
    if n > MANY_SEARCHES:
        return (f"⚠ {head}. 많으면 모으기가 느려지고 검색 서버 오류에 약해집니다 ({MANY_SEARCHES}번 이하 권장). "
                "같은 뜻의 줄을 합치거나 덜 중요한 키워드·저자를 빼 보세요.")
    return f"✔ {head}"


def paper_note(p: Paper) -> str:
    """점검에 보일 논문 정보: '(Genes Dev · IF 7.4 · 2026-12-18 · University of Toronto, Canada)'. 소속은 마지막 저자의 것."""
    last = len(p.authors) - 1
    places = affiliation.numbered(p, [last])[0] if p.authors else []
    return f"({' · '.join(filter(None, [p.journal, p.impact.label if p.impact else '', p.pub_date, *places[:1]]))})"


def describe_details(papers: list[Paper], journals: impact.Journals, today: dt.date) -> list[str]:
    """저자 소속과 학술지 IF 를 얼마나 찾았는지."""
    articles = [p for p in papers if not p.preprint]
    official = sum(1 for p in articles if p.impact and p.impact.year)
    estimated = sum(1 for p in articles if p.impact and not p.impact.year)
    table = f"에 {journals.year}년 값 {len(journals.official)}종" if journals.year else "비어 있음"
    lines = [f"✔ 저자 소속·학술지 IF: {len(papers)}편 중 소속 {sum(1 for p in papers if p.affiliations)}편 · "
             f"학술지 논문 {len(articles)}편의 IF 는 공식 {official} · 추정 {estimated} · "
             f"못 찾음 {len(articles) - official - estimated} ({impact.TABLE_FILE} {table})"]
    if impact.outdated(journals.year, today):
        lines.append(f"· 새 학술지 IF 가 나왔습니다. Claude 에게 '{impact.TABLE_FILE} 를 올해 IF 로 고쳐 줘' 라고 해 보세요")
    return lines


def cmd_check(repo: Path) -> int:
    out: list[str] = ["## 점검 결과", ""]
    try:
        cfg, ints = load_settings(repo)
    except (ConfigError, InterestsError) as e:
        error(f"설정 오류: {e}")
        summary(out + [f"- ✘ 설정 오류: {e}"])
        return 1
    lines = describe_settings(cfg, ints)
    sec = mailer.secrets_from_env()
    probs = mailer.problems(sec)
    lines.append("✔ 메일 비밀값: " + " · ".join(f"{n} {'없음' if n in sec.missing() else '있음'}"
                                           for n in ("SMTP_USER", "SMTP_PASSWORD", "DIGEST_TO"))
                 + (f" (받는 사람 {len(sec.to)}명)" if sec.to else ""))
    for p in probs:
        lines.append(f"✘ {p}")
    now = run.now_local(cfg)
    reads_inbox = cfg.inbox_enabled and bool(inbox.allowed_senders(sec, os.environ.get("INBOX_ALLOW", "")))
    if sec.ready and not probs and not reads_inbox:      # 받은편지함을 열지 않으면 앱 비밀번호가 맞는지 여기서 본다
        try:
            mailer.check_login(sec, cfg)
            lines.append("✔ 메일 로그인: 됨")
        except mailer.MailError as e:
            lines.append(f"✘ {e}")
    if not cfg.inbox_enabled:
        lines.append("· 메일 창구: 꺼 둠 (config.toml 의 [inbox] enabled)")
    elif not sec.ready or probs:
        lines.append("· 메일 창구: 메일 비밀값을 넣은 뒤 확인합니다")
    elif not reads_inbox:
        lines.append("· 메일 창구: 보내는 주소와 받는 주소가 같아 쓰지 않음 (받은편지함을 열지 않음)")
    else:
        try:
            lines.append("✔ 메일 창구: " + inbox.probe(cfg, sec, now.date()))
        except inbox.InboxError as e:
            lines.append(f"✘ 메일 창구: {e}")
    end = now.astimezone(dt.timezone.utc).date()
    start = end - dt.timedelta(days=cfg.first_run_days)
    found: list = []
    searched = False
    try:
        found, hits = europepmc.find(ints.profiles, start, end, cfg.include_preprints, min_year=now.year - 1)
        found = europepmc.unique_by_title(found)      # 매일 메일처럼 같은 제목의 다른 서버 프리프린트는 한 번만
        searched = True
        lines.append(f"✔ 시험 검색 (Europe PMC, {start} ~ {end} 에 들어온 논문): 검색식에 맞는 {hits}편")
    except europepmc.SourceError as e:
        if e.transient:   # 서버 사정: 설정 문제가 아니므로 점검은 실패로 치지 않는다
            lines.append(f"⚠ 시험 검색: Europe PMC(논문 검색 서버)가 잠시 응답하지 않습니다 ({e}). 설정 문제는 아닙니다. "
                         "몇 분 뒤 점검을 다시 실행해 보세요. 자동 실행은 다음 실행에서 알아서 다시 찾습니다.")
        else:
            lines.append(f"✘ 시험 검색 실패: {e}")
    kept_all = []
    shown: dict[str, Paper] = {}
    journals = impact.Journals(repo, {}, now.date())
    for profile in ints.profiles if searched else []:
        m = Matcher(profile)
        kept, excluded = [], []
        for p in found:
            tm = m.evaluate(p)
            if tm:
                p.themes[profile.name] = tm
                kept.append(p)
            elif m.excluded_by(p):
                excluded.append((p, m.excluded_by(p)))
        kept.sort(key=lambda p: -p.match(profile.name).score)
        kept_all.extend(kept)
        head = f"테마 '{profile.name}'" if profile.name else "관심 논문"
        lines.append(f"  {head}: {len(kept)}편" + (f" (제외어로 뺀 논문 {len(excluded)}편)" if excluded else ""))
        details.complete(kept[:CHECK_SHOW], journals, 60)
        shown.update((p.key, p) for p in kept[:CHECK_SHOW])
        for i, p in enumerate(kept[:CHECK_SHOW], 1):
            t = p.match(profile.name)
            lines.append(f"   {i:>2}. [{score_text(t.score)}] {p.title[:110]} {paper_note(p)} — "
                         f"{', '.join(t.labels[:4])} · 유사도 {t.similarity}")
        if len(kept) > CHECK_SHOW:
            lines.append(f"   … 외 {len(kept) - CHECK_SHOW}편")
        sims = [p.match(profile.name).similarity for p in kept]
        if sims:
            lines.append(f"   유사도 분포: 최소 {min(sims)} · 중간 {statistics.median(sims):.3f} · 최대 {max(sims)}")
        for p, term in excluded[:5]:
            lines.append(f"   (뺌: '{term}') {p.title[:100]}")
    if shown:
        lines += describe_details(list(shown.values()), journals, now.date())
    try:
        data = open_data(repo, create=False)
        st = Store(data, now.date()).state
        lines.append(f"✔ 실행 기록(data 갈래): 시작 {st.get('started')} · 마지막 모으기 {max(st['batches'], default='없음')} "
                     "· 매일 메일 " + (", ".join(f"{k or '기본'} {v}" for k, v in st["daily"].items()) or "아직"))
    except StoreError as e:
        lines.append(f"· 실행 기록: {e}")
    nxt = [p for p in periods.recent(now.date(), cfg, back=0, ahead=35)]
    if nxt:
        lines.append("· 다음 정기 메일: " + ", ".join(f"{periods.korean_date(p.send_date)} {p.name}" for p in nxt[:4]))
    for line in lines:
        log.info(line)
        if line.startswith("⚠") and in_actions():
            print("::warning::" + line[1:].strip())
    if in_actions() and kept_all:
        print("::group::개발용 자료 (찾은 논문 JSON)")
        print(run.dump(kept_all))
        print("::endgroup::")
    summary(out + [f"- {x.strip()}" for x in lines])
    return 1 if any(x.startswith("✘") for x in lines) else 0


# --------------------------------------------------------------------------- 워크플로


def cmd_workflow(repo: Path, action_name: str) -> int:
    action = ACTIONS.get(action_name.strip(), "")
    if not action:
        error(f"모르는 할 일: {action_name!r} (자동, 점검, 시험 메일, 지금 보내기)")
        return 2
    if action == "check":
        return cmd_check(repo)
    sec = mailer.secrets_from_env()
    if action == "auto" and not (sec.user or sec.password or sec.to):   # 설정하는 중: 관심사.md 가 아직 비어 있어도 실패로 알리지 않는다
        msg = ("메일 비밀값(SMTP_USER, SMTP_PASSWORD, DIGEST_TO)을 아직 넣지 않아 쉽니다. "
               "저장소 Settings → Secrets and variables → Actions 에 넣으면 다음 자동 실행부터 시작합니다.")
        if in_actions():
            print("::notice::" + msg)
        log.info(msg)
        summary(["## 쉬는 중", "", f"- {msg}"])
        return 0
    try:
        cfg, ints = load_settings(repo)
    except (ConfigError, InterestsError) as e:
        error(f"설정 오류: {e}\n'점검'을 돌리면 자세히 볼 수 있습니다.")
        summary(["## 실행 실패", "", f"- ✘ 설정 오류: {e}"])
        return 1
    now = run.now_local(cfg)
    sched = run.schedule_note(os.environ.get("SCHEDULE", ""), now)   # GitHub 예약 실행이 늦게 시작했는지 기록에 남김
    if sched:
        log.info(sched)
    if action == "test":
        probs = mailer.problems(sec)
        if probs:
            for p in probs:
                error(p)
            return 1
        try:
            sent = run.test_mail(repo, cfg, ints, sec, now)
        except europepmc.SourceError as e:
            msg = (f"Europe PMC(논문 검색 서버)가 잠시 응답하지 않아 시험 메일을 만들지 못했습니다 ({e}). "
                   "몇 분 뒤 다시 실행해 보세요." if e.transient else f"시험 메일 실패: {e}")
            error(msg)
            summary(["## 시험 메일", "", f"- ✘ {msg}"])
            return 1
        except mailer.MailError as e:
            error(str(e))
            summary(["## 시험 메일", "", f"- ✘ {e}"])
            return 1
        for s in sent:
            log.info("✔ 보냄: %s", s)
        summary(["## 시험 메일", ""] + [f"- ✔ {s}" for s in sent])
        return 0

    try:
        ctx = run.run_once(repo, cfg, ints, sec, now, force=(action == "now"))
    except (StoreError, europepmc.SourceError) as e:
        error(str(e))
        summary(["## 실행 실패", "", f"- ✘ {e}"])
        return 1
    report = ctx.report or ["할 일이 없었습니다."]
    summary(["## 이번 실행", ""] + [f"- {x}" for x in report] + [f"- ⚠ {x}" for x in ctx.warnings]
            + [f"- ✘ {x}" for x in ctx.errors])
    for w in ctx.warnings:
        warning(w)
    for e in ctx.errors:
        error(e)
    return 1 if ctx.errors else 0


# --------------------------------------------------------------------------- review (Claude 예약 작업)


def _review_setup(repo: Path) -> tuple[Config, Interests, Store, dt.datetime]:
    cfg, ints = load_settings(repo)
    now = run.now_local(cfg)
    store = Store(open_data(repo, create=False), now.date())
    return cfg, ints, store, now


def cmd_review(repo: Path, sub: str, period_id: str | None) -> int:
    try:
        cfg, ints, store, now = _review_setup(repo)
    except (ConfigError, InterestsError, StoreError) as e:
        print(f"✘ {e}")
        return 1
    if sub == "collect":
        if not cfg.daily_reviewed:
            print("매일 메일의 Claude 요약을 꺼 두어 기다리지 않습니다. 이제 `python3 -m paperdigest review pending` 을 실행하세요.")
            return 0
        try:
            print(wake.collect(repo, cfg, now))
        except StoreError as e:
            print(f"✘ {e}")
            return 1
        return 0
    if sub == "pending":
        waiting = cfg.daily_reviewed and wake.collecting(store, cfg, now)
        if waiting:
            print("오늘 논문을 아직 다 모으지 않았습니다. 먼저 `python3 -m paperdigest review collect` 를 실행하세요 "
                  "(GitHub Actions 가 모을 때까지 기다립니다. 이미 해 봤는데 그만 기다린다고 나왔으면 건너뛰세요).")
        items = review.pending(repo, store, cfg, ints, now.date(), collecting=waiting)
        if not items:
            if not waiting:
                print("기다리는 메일이 없습니다. 할 일이 없습니다.")
            return 0
        print("요약을 기다리는 메일 (위에서부터 하나씩, 하나를 끝낼 때마다 올리세요):")
        for period, sections in items:
            n = sum(len(s.candidates) for s in sections)
            ft = sum(1 for s in sections for p in s.candidates if store.fulltext(p.key))
            themes = ", ".join(s.theme for s in sections if s.theme)
            print(f"- {period.id}  ({period.name} · {period.range_label} · 받는 날 {periods.korean_date(period.send_date)}"
                  f" · 후보 {n}편 · 전문 {ft}편{' · 테마 ' + themes if themes else ''})"
                  + (f"  ← 오늘 {cfg.send_time:%H:%M} 메일. 그 전에 올려야 실립니다" if period.kind == "daily" else ""))
        print("\n각각 `python3 -m paperdigest review start <이름>` 으로 시작하세요.")
        return 0
    if not period_id:
        print("메일 이름을 함께 적어 주세요 (예: daily-2026-12-16, weekly-2026-12-21).")
        return 2
    try:
        period = periods.parse_id(period_id)
    except ValueError as e:
        print(f"✘ {e}")
        return 2
    sections = review.build_sections(store, cfg, ints, period)
    if not sections:
        print(f"{period.id}: 이 기간에 모은 관심 논문이 없어 요약할 것이 없습니다.")
        return 0
    path = review.review_file(repo, period.id)
    if sub == "start":
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        data = review.skeleton(period, sections, existing)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"# {period.name} 메일 {period.id} · {period.range_label} · 받는 날 {periods.korean_date(period.send_date)}")
        print(f"틀을 만들었습니다: {path.relative_to(repo)}")
        print("1) 모든 후보의 scores 에 score(0~10 정수)와 reason(한국어 한 줄)을 채우세요.")
        print(f"2) python3 -m paperdigest review check {period.id} 로 요약할 논문을 정하고, 더해진 요약 칸"
              + ("을" if period.kind == "daily" else "과 topics 를") + " 채우세요.")
        print("3) check 가 '통과'할 때까지 고친 뒤 그 파일만 커밋해 지금 작업 갈래(claude/…)에 push 하세요.\n")
        for s in sections:
            print(review.describe(s, store, cfg))
            print()
        return 0
    if sub == "check":
        if not path.exists():
            print(f"✘ {path.relative_to(repo)} 이(가) 없습니다. 먼저 review start {period.id} 를 하세요.")
            return 1
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            print(f"✘ JSON 형식 오류: {e}")
            return 1
        problems, notes = review.validate(data, sections, cfg, fill=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        for n in notes:
            print(f"· {n}")
        picks = {s.get("theme", ""): s.get("picks") for s in data.get("sections", []) if isinstance(s, dict)}
        for theme, keys in picks.items():
            if keys is not None:
                print(f"{'요약할' if period.kind == 'daily' else '꼭 볼'} 논문{' (테마 ' + theme + ')' if theme else ''}: "
                      f"{', '.join(keys) or '없음'}")
        if problems:
            print(f"\n고칠 점 {len(problems)}개:")
            for p in problems:
                print(f"- {p}")
            return 1
        print(f"\n✔ 통과. 이제 {path.relative_to(repo)} 만 커밋해 지금 작업 갈래(claude/…)에 push 하세요.")
        return 0
    print(f"모르는 명령: review {sub}")
    return 2


def cmd_interests(repo: Path) -> int:
    """관심사.md·config.toml 이 읽히는지만 본다 (검색은 안 함)."""
    try:
        cfg, ints = load_settings(repo)
    except (ConfigError, InterestsError) as e:
        print(f"✘ 설정 오류: {e}")
        return 1
    for line in describe_settings(cfg, ints):
        print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    ap = argparse.ArgumentParser(prog="python3 -m paperdigest", description="관심 논문 메일")
    sp = ap.add_subparsers(dest="cmd", required=True)
    w = sp.add_parser("workflow", help="GitHub Actions 실행 (자동/점검/시험 메일/지금 보내기)")
    w.add_argument("action", nargs="?", default="자동")
    r = sp.add_parser("review", help="일일·정기 메일 요약 (Claude 예약 작업용)")
    r.add_argument("sub", choices=["pending", "collect", "start", "check"])
    r.add_argument("period", nargs="?")
    sp.add_parser("interests", help="관심사.md·config.toml 이 읽히는지 확인 (검색 안 함)")
    args = ap.parse_args(argv)
    repo = Path.cwd()
    if args.cmd == "workflow":
        return cmd_workflow(repo, args.action)
    if args.cmd == "interests":
        return cmd_interests(repo)
    return cmd_review(repo, args.sub, args.period)


if __name__ == "__main__":
    sys.exit(main())
