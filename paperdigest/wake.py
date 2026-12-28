"""새벽에 도는 Claude 예약 작업이 '오늘 논문 모으기'가 끝나기를 기다린다 (`review collect`).

모으기는 언제나 GitHub Actions 가 한다 (Claude 작업이 도는 곳에서는 논문 검색 서버에 닿지 않고, 기록은 한곳에서만 쓴다).
보통은 새벽 예약 실행이 이미 모아 두었지만 GitHub 예약 실행은 몇 시간씩 늦기도 해서, 아직이면 Actions 를 깨우고 기다린다.
깨우기는 GitHub 명령줄 도구 gh 로 한다 (Claude 클라우드 작업에는 저장소에 맞춰 이미 연결되어 있다).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from .config import Config
from .run import COLLECT_LEAD
from .store import Store, git, open_data

log = logging.getLogger(__name__)

WORKFLOW = "paper-digest.yml"
WAIT = 90               # 한 번 부를 때 기다리는 최대 초. 덜 끝났으면 같은 명령을 다시 부르면 이어서 기다린다 (명령 하나가 2분을 넘지 않게)
POLL = 10
MAX_FAILED = 3          # 오늘 새벽에 실행이 이만큼 끝났는데도 모으지 못했으면 (검색 서버 장애 등) 그만 기다린다


class WakeError(RuntimeError):
    pass


def window(cfg: Config, now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """오늘 논문을 모아 매일 메일에 요약을 실을 수 있는 시간: 모으기 시작하는 시각 ~ 보내는 시각."""
    send_at = dt.datetime.combine(now.date(), cfg.send_time, tzinfo=cfg.tz)
    return send_at - COLLECT_LEAD, send_at


def collecting(store: Store, cfg: Config, now: dt.datetime) -> bool:
    """지금이 오늘 논문을 모을 시간인데 아직 다 모으지 (전문까지 받아 두지) 않았는지."""
    start, end = window(cfg, now)
    return start <= now < end and not (store.batch(now.date().isoformat()) or {}).get("prepared")


def slug(repo: Path) -> str:
    """원격 주소에서 '주인/저장소' (https, ssh, Claude 클라우드의 중계 주소 모두 끝 두 마디)."""
    url = git("remote", "get-url", "origin", cwd=repo, check=False).stdout.strip()
    m = re.search(r"([\w.-]+)[/:]([\w.-]+?)(?:\.git)?/?$", url)
    if not m:
        raise WakeError("원격 저장소 주소를 알 수 없습니다")
    return f"{m.group(1)}/{m.group(2)}"


def gh_api(*args: str) -> str:
    try:
        proc = subprocess.run(["gh", "api", *args], text=True, capture_output=True, timeout=60)
    except FileNotFoundError:
        raise WakeError("GitHub 명령줄 도구(gh)가 없습니다") from None
    except subprocess.TimeoutExpired:
        raise WakeError("GitHub 가 응답하지 않습니다") from None
    if proc.returncode != 0:
        raise WakeError((proc.stderr or proc.stdout).strip().split("\n")[-1][:200] or "gh 오류")
    return proc.stdout


def collect(repo: Path, cfg: Config, now: dt.datetime, api: Callable[..., str] = gh_api,
            sleep: Callable[[float], None] = time.sleep, timer: Callable[[], float] = time.monotonic) -> str:
    """오늘 논문이 준비될 때까지 (최대 WAIT 초) 기다린다. → Claude 에게 보일 한두 줄."""
    start, end = window(cfg, now)
    go = "이제 `python3 -m paperdigest review pending` 을 실행하세요."
    if not start <= now < end:
        return f"지금은 오늘 논문을 모으는 시간({start:%H:%M}~{end:%H:%M})이 아니어서 기다리지 않습니다. {go}"
    today = now.date()
    deadline = timer() + WAIT
    woke = False
    while True:
        batch = Store(open_data(repo, create=False), today).batch(today.isoformat())
        if (batch or {}).get("prepared"):
            return f"✔ 오늘 논문을 모아 두었습니다 (새 관심 논문 {batch.get('kept', 0)}편). {go}"
        if not woke:
            try:
                running, failed = _runs(repo, start, api)
                if not running and failed >= MAX_FAILED:
                    return (f"오늘 새벽 실행이 {failed}번 끝났지만 논문을 모으지 못했습니다 (논문 검색 서버가 잠시 안 되는 것 같습니다). "
                            f"그만 기다립니다. 매일 메일은 서버가 돌아오면 요약 없이 나갑니다. {go}")
                if not running:
                    api("-X", "POST", f"repos/{slug(repo)}/actions/workflows/{WORKFLOW}/dispatches",
                        "-f", "ref=main", "-f", "inputs[action]=자동")
                    log.info("GitHub Actions 를 깨웠습니다 (오늘 논문 모으기, 보통 1~5분).")
            except WakeError as e:
                return (f"GitHub Actions 를 깨우지 못했습니다: {e}. 다음 자동 실행이 모으면 매일 메일은 요약 없이 나갑니다. {go}")
            woke = True
        if timer() + POLL > deadline:
            return "아직 모으는 중입니다. 같은 명령(`python3 -m paperdigest review collect`)을 한 번 더 실행해 이어서 기다리세요."
        sleep(POLL)


def _runs(repo: Path, since: dt.datetime, api: Callable[..., str]) -> tuple[int, int]:
    """논문 메일 실행 가운데 (지금 돌거나 기다리는 수, since 뒤에 시작해 끝난 수)."""
    try:
        runs = json.loads(api(f"repos/{slug(repo)}/actions/workflows/{WORKFLOW}/runs?per_page=20"))["workflow_runs"]
    except (ValueError, KeyError, TypeError):
        raise WakeError("실행 목록을 읽지 못했습니다") from None
    running = sum(1 for r in runs if r.get("status") != "completed")
    done = sum(1 for r in runs if r.get("status") == "completed"
               and dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= since)
    return running, done
