"""일일 메일과 정기 메일(주간·월간·분기)의 평가·요약을 Claude 예약 작업과 주고받는다 (Claude API 없이 구독으로).

Claude 예약 작업은 이 저장소를 열고 이렇게 일한다 (.claude/skills/paper-review/SKILL.md):

  python3 -m paperdigest review pending          요약을 기다리는 메일 (예: daily-2026-12-16, weekly-2026-12-21)
  python3 -m paperdigest review collect          새벽에 오늘 논문을 아직 모으지 않았으면 Actions 를 깨워 모은다 (wake.py)
  python3 -m paperdigest review start <이름>      후보와 기준을 보여 주고 review/<이름>.json 틀을 만든다
      → Claude 가 모든 후보의 점수(0~10)와 한 줄 이유를 채운다
  python3 -m paperdigest review check <이름>      점수대로 요약할 논문을 정하고 요약 칸을 더한다
      → Claude 가 요약(핵심 결론·주요 결과·내 연구와의 관련성)과 핵심 주제(정기 메일만)를 채운다
  python3 -m paperdigest review check <이름>      '통과'가 나오면 review/<이름>.json 만 claude/ 갈래에 올린다

Actions 는 claude/ 갈래의 review/*.json 을 검사해 data 갈래(reviews/)로 옮기고, 요약만 담긴 갈래는 지운다.
일일 메일은 요약을 기다리지 않는다: 보내는 시각까지 온 요약만 싣고, 늦게 온 요약은 주간 메일의 평가에 이어 쓴다.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from . import periods
from .config import Config, PeriodConfig
from .interests import Interests, Profile
from .match import score_text
from .models import Paper
from .periods import Period
from .store import Store, git

log = logging.getLogger(__name__)

REVIEW_DIR = "review"
FILL_FLOOR = 4          # 정기 메일에서 최소 편수를 채울 때도 이 점수 아래는 고르지 않는다. 일일 메일은 이 점수부터 요약한다
BASES = ("full_text", "abstract")


# --------------------------------------------------------------------------- 후보와 고르기


@dataclass
class Section:
    """메일 하나의 테마 하나 (테마를 나누지 않았으면 테마 "")."""

    period: Period
    profile: Profile
    candidates: list[Paper]
    earlier_scores: dict[str, dict] = field(default_factory=dict)      # 앞선 메일(일일·주간·월간)에서 매긴 점수
    earlier_summaries: dict[str, dict] = field(default_factory=dict)   # 앞선 메일에서 쓴 요약
    full_text: set[str] = field(default_factory=set)                   # 전문을 받아 둔 후보

    @property
    def theme(self) -> str:
        return self.profile.name

    def keyword_score(self, key: str) -> float:
        p = next((x for x in self.candidates if x.key == key), None)
        return p.match(self.theme).score if p else 0.0


def _earlier(store: Store, theme: str, before: str) -> tuple[dict[str, dict], dict[str, dict]]:
    """앞선 메일의 점수와 요약. 같은 논문이 여럿에 있으면 더 넓게 견준 쪽(일일 < 주간 < 월간 < 분기)을 쓴다."""
    def breadth(item: tuple[str, dict]) -> tuple[int, str]:
        kind, _, day = item[0].partition("-")
        return (periods.KINDS.index(kind) if kind in periods.KINDS else -1, day)

    scores: dict[str, dict] = {}
    summaries: dict[str, dict] = {}
    for pid, data in sorted(store.reviews(), key=breadth):
        if pid == before:
            continue
        for sec in data.get("sections", []):
            if sec.get("theme", "") != theme:
                continue
            for key, v in (sec.get("scores") or {}).items():
                if isinstance(v, dict) and isinstance(v.get("score"), int):
                    scores[key] = {"score": v["score"], "reason": v.get("reason", ""), "from": pid}
            for key, v in (sec.get("summaries") or {}).items():
                if isinstance(v, dict) and v.get("conclusions") and v.get("results"):
                    summaries[key] = dict(v, **{"from": pid})
    return scores, summaries


def section_data(data: dict | None, theme: str) -> dict | None:
    """review 파일에서 이 테마의 섹션."""
    secs = (data or {}).get("sections")
    return next((s for s in secs if isinstance(s, dict) and s.get("theme", "") == theme), None) \
        if isinstance(secs, list) else None


def build_section(store: Store, cfg: Config, profile: Profile, period: Period, data: dict | None = None) -> Section:
    """이 메일의 후보. data(이미 쓴 review 파일)를 주면 거기서 평가한 논문은 꼭 넣는다
    (평가한 뒤에 다른 요약이 도착해 후보 순위가 달라져도 고른 논문이 바뀌지 않게)."""
    papers = [p for p in store.papers(period.start, period.end) if profile.name in p.themes]
    papers.sort(key=lambda p: (-p.match(profile.name).score, p.day, p.key))
    scores, summaries = ({}, {}) if period.kind == "daily" else _earlier(store, profile.name, period.id)
    scored = sorted((p for p in papers if p.key in scores), key=lambda p: (-scores[p.key]["score"], p.key))
    unscored = [p for p in papers if p.key not in scores][:cfg.review_candidates]
    limit = cfg.review_candidates if period.kind == "weekly" else max(cfg.period(period.kind).max_papers * 3, 20)
    chosen = scored[:limit] + unscored
    reviewed = (section_data(data, profile.name) or {}).get("scores") or {}
    have = {p.key for p in chosen}
    chosen += [p for p in papers if p.key in reviewed and p.key not in have]
    return Section(period, profile, chosen, earlier_scores=scores, earlier_summaries=summaries,
                   full_text={p.key for p in chosen if store.has_fulltext(p.key)})


def build_sections(store: Store, cfg: Config, interests: Interests, period: Period,
                   data: dict | None = None) -> list[Section]:
    out = []
    for profile in interests.profiles:
        if period.kind not in profile.mails:
            continue
        sec = build_section(store, cfg, profile, period, data)
        if sec.candidates:
            out.append(sec)
    return out


def reading_list(sec: Section, limit: int) -> list[Paper]:
    """전문을 받아 두면 좋은 논문: 앞서 FILL_FLOOR 점 이상 받은 논문(점수 순)과 아직 점수가 없는 논문(관심사 점수 순)을
    limit 편씩. 이미 전문을 읽고 요약한 논문은 뺀다."""
    def score(p: Paper) -> int:
        return sec.earlier_scores[p.key]["score"]

    scored = sorted((p for p in sec.candidates if p.key in sec.earlier_scores), key=lambda p: -score(p))
    again = [p for p in scored if score(p) >= FILL_FLOOR][:limit]
    fresh = [p for p in sec.candidates if p.key not in sec.earlier_scores][:limit]
    return [p for p in again if sec.earlier_summaries.get(p.key, {}).get("basis") != "full_text"] + fresh


def _ranked(section: Section, scores: dict[str, int]) -> list[str]:
    """점수를 매긴 후보, 점수 높은 순 (같으면 관심사 점수 순)."""
    keys = [p.key for p in section.candidates if isinstance(scores.get(p.key), int)]
    return sorted(keys, key=lambda k: (-scores[k], -section.keyword_score(k), k))


def choose(section: Section, scores: dict[str, int], rule: PeriodConfig, threshold: int) -> list[str]:
    """점수대로 꼭 볼 논문: 기준 이상을 최대 편수까지, 모자라면 다음 점수 순으로 최소 편수까지 (FILL_FLOOR 이상만)."""
    ranked = _ranked(section, scores)
    picks = [k for k in ranked if scores[k] >= threshold][:rule.max_papers]
    if len(picks) < rule.min_papers:   # 기준 이상이 모자라면 (점수 순이라 기준 이상은 이미 앞에 있음)
        picks = [k for k in ranked if scores[k] >= FILL_FLOOR][:rule.min_papers]
    return picks


def related_floor(cfg: Config) -> int:
    """일일 메일에서 '관련 논문'으로 요약하는 가장 낮은 점수."""
    return min(FILL_FLOOR, cfg.must_read_score)


def picks_of(section: Section, sec_data: dict, cfg: Config) -> list[str]:
    """review 파일의 점수로 정한 요약할 논문. 정기 메일은 꼭 볼 논문만, 일일 메일은 관련 논문과 주목 저자의 논문까지
    (주목 저자는 사용자가 소식을 받겠다고 적은 사람이므로 주제가 달라도 무엇을 냈는지는 알려 준다)."""
    scores, rule = scores_of(sec_data), cfg.period(section.period.kind)
    if section.period.kind != "daily":
        return choose(section, scores, rule, cfg.must_read_score)
    noted = {p.key for p in section.candidates if p.match(section.theme).noted}
    return [k for k in _ranked(section, scores) if scores[k] >= related_floor(cfg) or k in noted][:rule.max_papers]


def scores_of(sec_data: dict) -> dict[str, int]:
    out = {}
    for key, v in (sec_data.get("scores") or {}).items():
        if isinstance(v, dict) and isinstance(v.get("score"), int) and not isinstance(v.get("score"), bool):
            out[key] = v["score"]
    return out


# --------------------------------------------------------------------------- 검사


def _strings(value, lo: int, hi: int, name: str, key: str, problems: list[str], max_len: int = 400) -> None:
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        problems.append(f"{key}: {name} 은(는) 비어 있지 않은 문장들의 목록이어야 합니다.")
        return
    if not lo <= len(value) <= hi:
        problems.append(f"{key}: {name} 은(는) {lo}~{hi}개여야 합니다 (지금 {len(value)}개).")
    for x in value:
        if len(x) > max_len:
            problems.append(f"{key}: {name} 의 문장이 너무 깁니다 ({len(x)}자, {max_len}자 이하로).")


def validate(data: dict, sections: list[Section], cfg: Config, fill: bool = False) -> tuple[list[str], list[str]]:
    """review 파일 검사. → (고칠 점, 알림). fill=True 면(Claude 가 쓰는 중) 요약할 논문의 요약 칸을 data 에 더한다."""
    problems: list[str] = []
    notes: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        return ["파일 맨 위에 \"sections\": [...] 가 있어야 합니다. review start 로 틀을 다시 만드세요."], notes
    by_theme = {s.get("theme", ""): s for s in data["sections"] if isinstance(s, dict)}
    for sec in sections:
        name = f"[테마 {sec.theme}] " if sec.theme else ""
        sd = by_theme.get(sec.theme)
        if sd is None:
            problems.append(f"{name}이 테마의 섹션이 없습니다. review start 로 틀을 다시 만드세요.")
            continue
        daily = sec.period.kind == "daily"
        papers = {p.key: p for p in sec.candidates}
        raw_scores = sd.get("scores") or {}
        # 요약을 쓴 뒤에 후보가 된 논문은 (받는 쪽에서 볼 때) 틀에 없다: 그 논문만 '평가 전'으로 두고 나머지는 살린다
        absent = set() if fill or not any(k in raw_scores for k in papers) else {k for k in papers if k not in raw_scores}
        for key in sorted(absent):
            notes.append(f"{name}{key}: 평가한 뒤에 들어온 후보라 점수 없이 둡니다.")
        cand_keys = [k for k in papers if k not in absent]
        for key in cand_keys:
            v = raw_scores.get(key)
            if not isinstance(v, dict) or not isinstance(v.get("score"), int) or isinstance(v.get("score"), bool) \
                    or not 0 <= v["score"] <= 10:
                problems.append(f"{name}{key}: score 에 0~10 정수를 넣으세요.")
            elif not str(v.get("reason", "")).strip():
                problems.append(f"{name}{key}: reason 에 한 줄 이유를 넣으세요.")
        for key in raw_scores:
            if key not in cand_keys:
                notes.append(f"{name}{key}: 후보가 아니라 무시합니다.")
        scores = scores_of(sd)
        if any(k not in scores for k in cand_keys):
            continue   # 점수를 다 채운 뒤에 요약할 논문을 정한다
        picks = picks_of(sec, sd, cfg)
        summaries = sd.setdefault("summaries", {}) if fill else (sd.get("summaries") or {})
        for key in picks:
            s = summaries.get(key)
            must = not daily or scores[key] >= cfg.must_read_score
            want = 5 if must else 3      # 권하는 주요 결과 수
            if not isinstance(s, dict):
                if fill:
                    earlier = sec.earlier_summaries.get(key)
                    summaries[key] = ({k: earlier[k] for k in ("basis", "conclusions", "results", "relevance")
                                       if k in earlier} if earlier else
                                      {"basis": "", "conclusions": [], "results": [], "relevance": []})
                    if earlier:
                        notes.append(f"{name}{key}: {earlier.get('from')} 의 요약을 옮겨 두었습니다 (고쳐도 됩니다).")
                what = "꼭 볼 논문" if must else "관련 논문" if scores[key] >= related_floor(cfg) else "주목 저자의 논문"
                problems.append(f"{name}{key}: {what}입니다. summaries 에 요약을 채우세요 (주요 결과 {want}개).")
                continue
            if s.get("basis") not in BASES:
                problems.append(f"{name}{key}: basis 는 \"full_text\"(전문을 읽음) 또는 \"abstract\"(초록만) 입니다.")
            # 초록도 전문도 없는 논문: 지어내지 않도록 결론·결과를 비워 두어도 된다
            blind = not papers[key].abstract and s.get("basis") != "full_text"
            _strings(s.get("conclusions"), 0 if blind else 1, 3, "conclusions(핵심 결론)", f"{name}{key}", problems)
            _strings(s.get("results"), 0 if blind else 3, 5, "results(주요 결과)", f"{name}{key}", problems)
            _strings(s.get("relevance"), 1, 2, "relevance(내 연구와의 관련성)", f"{name}{key}", problems)
            if isinstance(s.get("results"), list) and 3 <= len(s["results"]) < want:
                notes.append(f"{name}{key}: 주요 결과는 {want}개를 권합니다 (지금 {len(s['results'])}개).")
            if s.get("basis") == "abstract" and key in sec.full_text:
                notes.append(f"{name}{key}: 전문을 받아 두었습니다. 읽고 요약을 고친 뒤 basis 를 \"full_text\" 로 바꾸기를 권합니다.")
        for key in summaries:
            if key not in picks:
                notes.append(f"{name}{key}: 요약할 논문으로 뽑히지 않아 이 요약은 메일에 나오지 않습니다.")
        topics = sd.get("topics")
        if len(cand_keys) >= 2 and not daily:     # 일일 메일에는 핵심 주제가 없다
            if not isinstance(topics, list) or not 1 <= len(topics) <= 5:
                problems.append(f"{name}topics(핵심 주제)를 2~4개 쓰세요 (최대 5개).")
            else:
                for i, t in enumerate(topics, 1):
                    if not isinstance(t, dict) or not str(t.get("name", "")).strip() or \
                            not str(t.get("summary", "")).strip():
                        problems.append(f"{name}topics {i}번째: name(이름)과 summary(한두 문장)를 채우세요.")
                        continue
                    refs = t.get("papers") or []
                    if not isinstance(refs, list) or not refs or any(r not in cand_keys for r in refs):
                        problems.append(f"{name}topics {i}번째: papers 에 이 주제에 속한 후보 id 를 적으세요.")
        if fill:
            sd["picks"] = picks
    return problems, notes


# --------------------------------------------------------------------------- 파일


def skeleton(period: Period, sections: list[Section], existing: dict | None = None) -> dict:
    old = {s.get("theme", ""): s for s in (existing or {}).get("sections", []) if isinstance(s, dict)}
    out = {"period": period.id, "kind": period.kind,
           "range": f"{period.start.isoformat()} ~ {period.end.isoformat()}", "by": "Claude 예약 작업",
           "sections": []}
    for sec in sections:
        prev = old.get(sec.theme, {})
        prev_scores = prev.get("scores") or {}
        scores = {}
        for p in sec.candidates:
            if isinstance(prev_scores.get(p.key), dict):
                scores[p.key] = prev_scores[p.key]
            elif p.key in sec.earlier_scores:
                e = sec.earlier_scores[p.key]
                scores[p.key] = {"score": e["score"], "reason": e["reason"], "from": e["from"]}
            else:
                scores[p.key] = {"score": None, "reason": ""}
        out["sections"].append({"theme": sec.theme, "scores": scores, "summaries": prev.get("summaries") or {}})
        if period.kind != "daily":
            out["sections"][-1]["topics"] = prev.get("topics") or []
    return out


def review_file(repo: Path, period_id: str) -> Path:
    return repo / REVIEW_DIR / f"{period_id}.json"


# --------------------------------------------------------------------------- 일일 메일에 실을 결과


def daily_results(store: Store, cfg: Config, profile: Profile, papers: list[Paper]) -> dict[str, dict]:
    """일일 메일에 실을 Claude 평가: {논문 key: {"score", "reason", "summary"}}. 논문을 모은 날의 요약(daily-<날짜>)에서
    찾으므로 며칠 치를 모아 보내도 된다. 요약하지 않은 논문은 summary 가 None, 평가 전인 논문은 빠진다."""
    out: dict[str, dict] = {}
    if not cfg.daily_reviewed:
        return out
    for day in sorted({p.day for p in papers if p.day}):
        period = periods.daily(dt.date.fromisoformat(day))
        data = store.review(period.id)
        sd = section_data(data, profile.name)
        if sd is None:
            continue
        sec = build_section(store, cfg, profile, period, data)
        picks = picks_of(sec, sd, cfg)
        for key, score in scores_of(sd).items():
            out[key] = {"score": score, "reason": str(sd["scores"][key].get("reason", "")),
                        "summary": (sd.get("summaries") or {}).get(key) if key in picks else None}
    shown = {p.key for p in papers}
    return {k: v for k, v in out.items() if k in shown}


def daily_in_use(store: Store, today: dt.date, days: int = 14) -> bool:
    """요즘 일일 요약이 오고 있었는지 (그런데 오늘만 늦었으면 메일에 한 줄 적는다)."""
    return any(store.review_path(periods.daily(today - dt.timedelta(days=i)).id).exists() for i in range(1, days + 1))


# --------------------------------------------------------------------------- claude/ 갈래


def fetch_claude_branches(repo: Path) -> list[str]:
    git("fetch", "-q", "--no-tags", "--depth=50", "origin", "+refs/heads/claude/*:refs/remotes/origin/claude/*",
        cwd=repo, check=False)
    out = git("for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/claude/", cwd=repo, check=False)
    return [b for b in out.stdout.split() if b]


def branch_reviews(repo: Path, branch: str) -> dict[str, str]:
    """갈래 안의 review/<이름>.json → {이름: 파일 내용}."""
    out = git("ls-tree", "-r", "--name-only", branch, "--", f"{REVIEW_DIR}/", cwd=repo, check=False)
    found = {}
    for path in out.stdout.split("\n"):
        path = path.strip()
        if path.startswith(f"{REVIEW_DIR}/") and path.endswith(".json") and path.count("/") == 1:
            show = git("show", f"{branch}:{path}", cwd=repo, check=False)
            if show.returncode == 0:
                found[Path(path).stem] = show.stdout
    return found


def only_reviews(repo: Path, branch: str) -> bool:
    """claude/ 갈래가 main 과 견줘 review/ 파일만 바꿨는지 (그래야 지워도 안전)."""
    git("fetch", "-q", "--no-tags", "--depth=50", "origin", "main", cwd=repo, check=False)
    diff = git("diff", "--name-only", f"FETCH_HEAD...{branch}", cwd=repo, check=False)
    if diff.returncode != 0:
        return False
    files = [f for f in diff.stdout.split("\n") if f.strip()]
    return bool(files) and all(f.startswith(f"{REVIEW_DIR}/") for f in files)


def pushed_reviews(repo: Path) -> set[str]:
    names: set[str] = set()
    for b in fetch_claude_branches(repo):
        names |= set(branch_reviews(repo, b))
    return names


def import_reviews(repo: Path, store: Store, cfg: Config, interests: Interests) -> list[str]:
    """claude/ 갈래의 요약을 검사해 data 갈래로 옮긴다. → 옮긴 메일 이름들. 다 옮긴 갈래는 지운다."""
    imported: list[str] = []
    for branch in fetch_claude_branches(repo):
        found = branch_reviews(repo, branch)
        if not found:
            continue
        settled = True
        for pid, text in found.items():
            try:
                period = periods.parse_id(pid)
                data = json.loads(text)
                if store.review(pid) == data:
                    continue
                problems, _ = validate(data, build_sections(store, cfg, interests, period, data), cfg)
            except Exception as e:   # 모양이 어긋난 파일 하나 때문에 메일 보내기까지 멈추지 않게
                log.warning("%s 의 review/%s.json 을 읽지 못했습니다: %s", branch, pid, e)
                settled = False
                continue
            if problems:
                log.warning("%s 의 %s 요약에 고칠 점이 있어 옮기지 않았습니다:\n  %s", branch, pid,
                            "\n  ".join(problems[:10]))
                settled = False
                continue
            store.save_review(pid, data)
            imported.append(pid)
            log.info("Claude 요약을 옮겼습니다: %s (%s)", pid, branch)
        if settled and only_reviews(repo, branch):
            name = branch.split("/", 1)[1]
            seen = git("rev-parse", branch, cwd=repo, check=False).stdout.strip()
            # 읽은 뒤에 새 요약이 더 올라왔으면(일일을 먼저, 주간을 나중에 올릴 때) 지우지 않고 다음 실행에 맡긴다
            if git("push", "-q", f"--force-with-lease=refs/heads/{name}:{seen}", "origin", f":refs/heads/{name}",
                   cwd=repo, check=False).returncode == 0:
                log.info("요약만 담긴 갈래를 지웠습니다: %s", name)
    return imported


# --------------------------------------------------------------------------- Claude 가 쓰는 명령


def _status(store: Store, period: Period) -> dict:
    return store.state["periodic"].get(period.id, {})


def pending(repo: Path, store: Store, cfg: Config, interests: Interests, today: dt.date,
            collecting: bool = False) -> list[tuple[Period, list[Section]]]:
    """요약을 기다리는 메일, 먼저 할 것부터 (일일은 보내는 시각까지 와야 실리므로 맨 앞).
    collecting: 오늘 논문을 곧 모을 참이면 True. 받는 날이 내일인 정기 메일은 오늘 논문까지 다루므로 모은 뒤로 미룬다."""
    pushed = pushed_reviews(repo)
    out = []
    day = periods.daily(today)
    if cfg.daily_reviewed and store.batch(today.isoformat()) is not None \
            and store.review(day.id) is None and day.id not in pushed:
        sections = build_sections(store, cfg, interests, day)
        if any(store.state["daily"].get(s.theme, "") < today.isoformat() for s in sections):   # 아직 안 보낸 메일이 있을 때만
            out.append((day, sections))
    for period in periods.recent(today, cfg, back=6, ahead=1):
        if store.review(period.id) is not None or period.id in pushed:
            continue
        if collecting and period.send_date > today:
            continue
        status = _status(store, period)
        sections = [s for s in build_sections(store, cfg, interests, period)
                    if status.get(s.theme, {}).get("mode") != "review"]
        if sections:
            out.append((period, sections))
    return out


def _full_text_line(store: Store, key: str) -> str:
    path = store.fulltext_path(key).relative_to(store.root.parent)
    return f"{path} ({len(store.fulltext(key)):,}자)"


def _rule_text(sec: Section, cfg: Config) -> str:
    rule = cfg.period(sec.period.kind)
    if sec.period.kind == "daily":
        floor = related_floor(cfg)
        return (f"[요약할 논문 규칙] {floor}점 이상과 주목 저자의 논문을 점수 높은 순으로 {rule.count_label} 요약합니다. "
                f"{cfg.must_read_score}점 이상은 '꼭 볼 논문'(주요 결과 5개), 나머지는 주요 결과 3개로 짧게 씁니다. 주목 저자가 없는 "
                f"{floor}점 미만 논문은 점수와 이유만 메일 맨 아래에 실립니다. 고르는 일은 프로그램이 점수로 합니다.")
    return (f"[꼭 볼 논문 규칙] {rule.count_label}: {cfg.must_read_score}점 이상을 점수 높은 순으로 최대 "
            f"{rule.max_papers}편, 모자라면 {FILL_FLOOR}점 이상에서 다음 점수 순으로 {rule.min_papers}편까지 채움. "
            "고르는 일은 프로그램이 점수로 합니다.")


def _earlier_lines(sec: Section, store: Store, p: Paper) -> list[str]:
    """앞선 메일에서 평가한 후보 하나: 점수·이유·결론. 새로 읽어야 할 것이 있으면 그것도."""
    e = sec.earlier_scores[p.key]
    s = sec.earlier_summaries.get(p.key)
    lines = [f"- {p.key} · {e['score']}점 ({e['from']}) · {p.title} — {e['reason']}"]
    if s:
        read = s.get("basis") == "full_text"
        lines.append(f"    앞선 결론({'전문' if read else '초록'} 기준): " + " / ".join(s["conclusions"]))
        if not read and p.key in sec.full_text:
            lines.append(f"    전문이 그 뒤에 들어왔습니다: {_full_text_line(store, p.key)}. 꼭 볼 논문이 되면 이 파일을 읽고 요약을 "
                         "고친 뒤 basis 를 \"full_text\" 로 바꾸세요.")
    elif e["score"] >= FILL_FLOOR:      # 아직 요약이 없는 논문: 꼭 볼 논문이 될 수 있으니 읽을거리를 준다
        if p.key in sec.full_text:
            lines.append(f"    전문: {_full_text_line(store, p.key)}, 이 파일을 읽으세요")
        lines += ["    초록: " + (p.abstract or "(초록 없음)").replace("\n", " ")]
    return lines


def describe(sec: Section, store: Store, cfg: Config) -> str:
    """Claude 가 읽을 후보 설명."""
    lines = []
    head = f"## 테마: {sec.theme}" if sec.theme else "## 내 관심사"
    lines += [head, "", "[내 연구] (평가·요약의 기준)", sec.profile.research_text() or "(연구 요약이 비어 있음)", ""]
    lines.append(_rule_text(sec, cfg))
    earlier = [p for p in sec.candidates if p.key in sec.earlier_scores]
    fresh = [p for p in sec.candidates if p.key not in sec.earlier_scores]
    if earlier:
        lines += ["", f"[앞선 메일에서 이미 점수를 매긴 후보 {len(earlier)}편] 점수가 틀에 채워져 있습니다. "
                      "이 기간 전체를 견줘 보고 고칠 점수만 고치세요."]
        for p in earlier:
            lines += _earlier_lines(sec, store, p)
    lines += ["", f"[새로 평가할 후보 {len(fresh)}편]"]
    for i, p in enumerate(fresh, 1):
        m = p.match(sec.theme)
        names = [a.short for a in p.authors]
        authors = ", ".join(names[:8]) + (f" … 외 {len(names) - 8}명" if len(names) > 8 else "")
        have = p.key in sec.full_text
        lines += [
            "",
            f"### {i}. {p.key}",
            f"제목: {p.title}",
            f"저자: {authors or '(없음)'}",
            f"출처: {p.journal or '?'} · {p.pub_date or p.index_date} · "
            + ("프리프린트 (동료심사 전)" if p.preprint else ("리뷰 논문" if p.is_review else "학술지 논문"))
            + (f" · 공개 전문 {p.pmcid}" if p.pmcid and not have else ""),
            f"관심사 점수: {score_text(m.score)} · 겹친 관심사: {', '.join(m.labels) or '-'}",
            f"전문: {_full_text_line(store, p.key)}, 이 파일을 읽으세요" if have else "전문: 없음 (초록만)",
            "초록:",
            p.abstract or "(초록 없음. 전문도 읽을 수 없으면 결론·결과는 비워 두고, 관련성에 제목만 보고 판단했다고 쓰세요)",
        ]
    return "\n".join(lines)
