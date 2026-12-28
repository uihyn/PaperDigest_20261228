"""메일 창구: 보내는 Gmail 계정의 받은편지함에서 요청 메일을 읽어 관심사를 고치거나 논문을 찾아 답장한다.

  - IMAP 으로 읽기만 한다 (읽음 표시·라벨은 그대로). 로그인은 메일 보낼 때와 같은 앱 비밀번호(SMTP_USER/SMTP_PASSWORD).
  - 받는 사람(DIGEST_TO)에서 온 메일만 읽는다. INBOX_ALLOW 를 넣으면 그 주소에서 온 메일만 읽는다.
  - 보낸 사람은 Gmail 이 붙인 인증 결과(DMARC·DKIM·SPF)로 확인한다. 주소만 흉내 낸 메일은 버린다.
  - 자동 응답·메일링 리스트·이 프로그램이 보낸 메일은 읽지 않는다 (메일이 끝없이 오가지 않게).
  - 처리한 메일은 Message-ID 의 해시만 data 갈래에 적는다 (주소·제목·본문은 남기지 않는다).
  - 관심사를 고치면 관심사.md 를 main 갈래에 커밋한다 (다음 자동 실행부터 매일·정기 메일에 반영).
"""

from __future__ import annotations

import datetime as dt
import email
import hashlib
import imaplib
import logging
import os
import re
import ssl
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Protocol

from . import details, europepmc, lookup, mailcmd, render
from . import interests as interests_mod
from .edit import Edit, EditError, InterestsDoc
from .interests import InterestsError, Profile
from .mailer import MailError, Secrets, recipients
from .store import StoreError

if TYPE_CHECKING:
    from .run import Context

log = logging.getLogger("paperdigest")

INTERESTS_PATH = "관심사.md"
AUTHSERV = "mx.google.com"            # Gmail 이 받은 메일에 붙이는 인증 결과의 이름
FIRST_LOOKBACK_DAYS = 1               # 처음 켤 때 이만큼 전 메일부터 읽는다
MAX_LOOKBACK_DAYS = 14                # 오래 쉬었어도 이보다 오래된 메일은 읽지 않는다
KEEP_DONE_DAYS = 20                   # 처리한 메일 해시를 이만큼 간직 (MAX_LOOKBACK_DAYS 보다 길게)
PER_SENDER_DAY = 20                   # 한 사람이 하루에 보낼 수 있는 요청 수
MAX_BYTES = 3_000_000                 # 이보다 큰 메일(첨부 등)은 본문을 읽지 않는다
MAX_HEADERS = 300                     # 한 번에 살펴볼 최근 메일 수
DETAILS_SECONDS = 20                  # '찾기' 하나에서 저자 소속·학술지 IF 를 찾는 데 쓸 최대 초
BOT_NAME = "paper-digest"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class InboxError(RuntimeError):
    pass


# --------------------------------------------------------------------------- 받은편지함


class Mailbox(Protocol):
    def since(self, day: dt.date) -> list[tuple[str, int, bytes]]:
        """day 이후 받은 메일 → [(UID, 크기, 머리글 바이트)]."""

    def fetch(self, uid: str) -> bytes:
        """메일 전체."""

    def close(self) -> None:
        ...


def _literals(resp: list) -> list[tuple[bytes, bytes]]:
    """imaplib FETCH 응답 → [(메타 줄, 내용)]. UID 가 내용 뒤에 붙어 오면 메타에 이어 붙인다."""
    out: list[tuple[bytes, bytes]] = []
    for item in resp or []:
        if isinstance(item, tuple) and len(item) >= 2:
            out.append((item[0] or b"", item[1] or b""))
        elif isinstance(item, bytes) and out and b"UID" in item and b"UID" not in out[-1][0]:
            out[-1] = (out[-1][0] + b" " + item, out[-1][1])
    return out


class ImapMailbox:
    def __init__(self, host: str, user: str, password: str, timeout: int = 60):
        try:
            self.imap = imaplib.IMAP4_SSL(host, 993, ssl_context=ssl.create_default_context(), timeout=timeout)
        except (OSError, imaplib.IMAP4.error) as e:
            raise InboxError(f"{host} 에 연결하지 못했습니다: {e}") from None
        try:
            self.imap.login(user, password)
        except (imaplib.IMAP4.error, OSError):
            self.close()
            raise InboxError("받은편지함 로그인 실패: SMTP_USER·SMTP_PASSWORD(앱 비밀번호)를 확인하세요. "
                             "메일 보내기와 같은 값을 씁니다.") from None
        typ, _ = self.imap.select("INBOX", readonly=True)
        if typ != "OK":
            self.close()
            raise InboxError("받은편지함(INBOX)을 열지 못했습니다.")

    def since(self, day: dt.date) -> list[tuple[str, int, bytes]]:
        date = f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"
        try:
            typ, data = self.imap.uid("SEARCH", None, "SINCE", date)
            if typ != "OK":
                raise InboxError("받은편지함을 찾아보지 못했습니다.")
            uids = (data[0] or b"").split()[-MAX_HEADERS:]
            out = []
            for i in range(0, len(uids), 50):
                chunk = b",".join(uids[i:i + 50]).decode()
                typ, resp = self.imap.uid("FETCH", chunk, "(RFC822.SIZE BODY.PEEK[HEADER])")
                if typ != "OK":
                    raise InboxError("메일 머리글을 받지 못했습니다.")
                for meta, raw in _literals(resp):
                    m_uid = re.search(rb"UID (\d+)", meta)
                    m_size = re.search(rb"RFC822\.SIZE (\d+)", meta)
                    if m_uid:
                        out.append((m_uid.group(1).decode(), int(m_size.group(1)) if m_size else 0, raw))
            return out
        except (imaplib.IMAP4.error, OSError) as e:
            raise InboxError(f"받은편지함을 읽지 못했습니다: {e}") from None

    def fetch(self, uid: str) -> bytes:
        try:
            typ, resp = self.imap.uid("FETCH", uid, "(BODY.PEEK[])")
        except (imaplib.IMAP4.error, OSError) as e:
            raise InboxError(f"메일을 받지 못했습니다: {e}") from None
        parts = _literals(resp) if typ == "OK" else []
        if not parts:
            raise InboxError("메일을 받지 못했습니다.")
        return parts[0][1]

    def close(self) -> None:
        try:
            self.imap.logout()
        except Exception:   # 이미 끊겼으면 그만
            pass


def open_mailbox(cfg, sec: Secrets) -> Mailbox:
    return ImapMailbox(cfg.imap_host, sec.user, sec.password)


# --------------------------------------------------------------------------- 보낸 사람 확인


def normalize_address(addr: str) -> str:
    """비교용 주소: 소문자, Gmail 은 점과 +꼬리를 뗀다 (a.b+x@gmail.com = ab@gmail.com)."""
    addr = (addr or "").strip().strip("<>").lower()
    if addr.count("@") != 1:
        return ""
    local, domain = addr.split("@")
    if not local or "." not in domain:
        return ""
    if domain in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def allowed_senders(sec: Secrets, extra: str = "") -> set[str]:
    """요청을 받을 주소: INBOX_ALLOW 가 있으면 그 주소들만, 없으면 받는 사람(DIGEST_TO) 모두.
    보내는 계정(SMTP_USER) 자신은 뺀다: 이 프로그램이 보낸 메일에 스스로 답하지 않게."""
    raw = recipients(extra) if (extra or "").strip() else sec.to
    return {normalize_address(x) for x in raw} - {"", normalize_address(sec.user)}


def sender_of(msg: EmailMessage) -> str:
    """From 주소 (하나일 때만). 비교용으로 정리하지 않은 그대로."""
    try:
        header = msg["From"]
        addrs = getattr(header, "addresses", ()) if header is not None else ()
    except (IndexError, ValueError, TypeError):
        return ""
    if len(addrs) != 1:
        return ""
    return (addrs[0].addr_spec or "").strip()


_COMMENT = re.compile(r"\([^()]*\)")


def auth_results(msg: EmailMessage) -> tuple[str, list[tuple[str, str, dict[str, str]]]]:
    """맨 위(가장 나중에 붙은) Authentication-Results → (붙인 서버, [(방법, 결과, 속성)])."""
    try:
        values = msg.get_all("Authentication-Results") or []
    except (IndexError, ValueError, TypeError):
        return "", []
    if not values:
        return "", []
    text = " ".join(str(values[0]).split())
    for _ in range(3):
        text = _COMMENT.sub("", text)
    parts = [x.strip() for x in text.split(";")]
    head = parts[0].split()
    serv = head[0].lower() if head else ""
    results = []
    for part in parts[1:]:
        m = re.match(r"([a-z0-9-]+)\s*=\s*([a-z]+)\s*(.*)$", part, re.IGNORECASE)
        if not m:
            continue
        props = {k.lower(): v.strip('"').lower()
                 for k, v in re.findall(r"([a-z0-9-]+\.[a-z0-9-]+)\s*=\s*(\S+)", m.group(3), re.IGNORECASE)}
        results.append((m.group(1).lower(), m.group(2).lower(), props))
    return serv, results


def _aligned(a: str, b: str) -> bool:
    a, b = a.lower().strip("."), b.lower().strip(".")
    return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def verified(msg: EmailMessage, sender: str) -> bool:
    """Gmail 이 확인한 보낸 사람인가: DMARC 통과, 또는 보낸 사람 도메인과 맞는 DKIM·SPF 통과."""
    domain = sender.rsplit("@", 1)[-1]
    serv, results = auth_results(msg)
    if serv != AUTHSERV:
        return False
    for method, result, props in results:
        if result != "pass":
            continue
        if method == "dmarc" and _aligned(props.get("header.from", ""), domain):
            return True
        if method == "dkim":
            d = props.get("header.d") or props.get("header.i", "").rsplit("@", 1)[-1]
            if _aligned(d, domain):
                return True
        if method == "spf" and _aligned(props.get("smtp.mailfrom", "").rsplit("@", 1)[-1], domain):
            return True
    return False


def automatic(msg: EmailMessage) -> bool:
    """사람이 쓴 요청이 아닌 메일: 이 프로그램이 보낸 메일, 자동 응답, 메일링 리스트, 반송."""
    def h(name: str) -> str:
        try:
            return str(msg.get(name, "") or "").strip().lower()
        except (IndexError, ValueError, TypeError):
            return ""
    if h("X-Paper-Digest"):
        return True
    if h("Auto-Submitted") not in ("", "no"):
        return True
    if h("Precedence") in ("bulk", "junk", "list", "auto_reply"):
        return True
    if h("List-Id") or h("List-Unsubscribe") or h("X-Autoreply") or h("X-Autorespond"):
        return True
    return h("Return-Path") == "<>"


def message_key(msg: EmailMessage) -> str:
    try:
        mid = str(msg.get("Message-ID", "") or "").strip()
        basis = mid or f"{msg.get('Date', '')}|{msg.get('From', '')}|{msg.get('Subject', '')}"
    except (IndexError, ValueError, TypeError):
        basis = repr(msg.items())
    return hashlib.sha256(basis.encode("utf-8", "replace")).hexdigest()[:20]


_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub(text: str) -> str:
    """로그·기록에 남길 글에서 메일 주소를 가린다."""
    return _ADDRESS.sub("(메일 주소)", str(text))


def _sender_key(addr: str) -> str:
    return hashlib.sha256(addr.encode()).hexdigest()[:12]


def _date_of(msg: EmailMessage) -> float:
    try:
        return parsedate_to_datetime(str(msg.get("Date", ""))).timestamp()
    except (TypeError, ValueError, IndexError):
        return 0.0


# --------------------------------------------------------------------------- 관심사.md 고치기


def _git(repo: Path, *args: str, data: bytes | None = None, env: dict | None = None,
         check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=repo, input=data, capture_output=True,
                          env={**os.environ, **(env or {})})
    if check and proc.returncode != 0:
        raise StoreError(f"git {' '.join(args[:2])} 실패: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc


class InterestsFile:
    """main 갈래의 관심사.md. 고칠 때는 언제나 원격 main 의 최신 글을 고쳐 그 위에 커밋해 올린다
    (Actions 가 claude/ 갈래에서 돌 때도, 그 사이 사람이 GitHub 에서 고쳤어도 main 에 맞게)."""

    def __init__(self, repo: Path, push: bool = True, branch: str = "main"):
        self.repo = repo
        self.push = push
        self.branch = branch

    def _remote(self) -> tuple[str, str]:
        ref = f"refs/remotes/origin/{self.branch}"
        _git(self.repo, "fetch", "-q", "origin", f"+refs/heads/{self.branch}:{ref}")
        base = _git(self.repo, "rev-parse", ref).stdout.decode().strip()
        proc = _git(self.repo, "show", f"{base}:{INTERESTS_PATH}", check=False)
        if proc.returncode != 0:
            raise StoreError(f"{self.branch} 갈래에 {INTERESTS_PATH} 이(가) 없습니다.")
        return base, proc.stdout.decode("utf-8")

    def text(self) -> str:
        if self.push:
            try:
                return self._remote()[1]
            except StoreError:
                pass
        path = self.repo / INTERESTS_PATH
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def _commit(self, base: str, text: str, message: str) -> str:
        blob = _git(self.repo, "hash-object", "-w", "--stdin", data=text.encode("utf-8")).stdout.decode().strip()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            _git(self.repo, "read-tree", base, env=env)
            _git(self.repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{INTERESTS_PATH}", env=env)
            tree = _git(self.repo, "write-tree", env=env).stdout.decode().strip()
        who = {"GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
               "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL}
        return _git(self.repo, "commit-tree", tree, "-p", base, "-m", message, env=who).stdout.decode().strip()

    def update(self, change: Callable[[str], str], message: Callable[[], str]) -> tuple[str, bool]:
        """change(지금 글) → 새 글. 바뀌었고 읽히면 커밋해 올린다 → (새 글, 올렸는지).
        새 글이 읽히지 않으면 InterestsError (저장하지 않음)."""
        if not self.push:
            path = self.repo / INTERESTS_PATH
            old = path.read_text(encoding="utf-8") if path.exists() else ""
            new = change(old)
            if new == old:
                return old, False
            interests_mod.parse(new)
            path.write_text(new, encoding="utf-8")
            return new, True
        last = ""
        for attempt in range(1, 4):
            base, old = self._remote()
            new = change(old)
            if new == old:
                return old, False
            interests_mod.parse(new)
            commit = self._commit(base, new, message())
            proc = _git(self.repo, "push", "-q", "origin", f"{commit}:refs/heads/{self.branch}", check=False)
            if proc.returncode == 0:
                (self.repo / INTERESTS_PATH).write_text(new, encoding="utf-8")   # 이번 실행의 나머지도 새 관심사로
                return new, True
            last = proc.stderr.decode("utf-8", "replace").strip()
            time.sleep(3 * attempt)    # 그 사이 누가 main 을 고쳤으면 다시 받아서 고친다
        raise StoreError(f"{INTERESTS_PATH} 을(를) 올리지 못했습니다: {last}")


# --------------------------------------------------------------------------- 요청 하나 처리


@dataclass
class Outcome:
    request: mailcmd.Request
    edit: Edit | None = None
    edit_error: str = ""
    saved: bool = False
    found: list[lookup.Found] = field(default_factory=list)
    overview: list | None = None
    help: bool = False
    too_big: bool = False
    error: str = ""            # 처리하다 생긴 뜻밖의 문제 (답장에 알림)

    @property
    def kinds(self) -> list[str]:
        out = []
        if self.error:
            out.append("처리 오류")
        if self.saved:
            out.append("관심사 고침")
        elif self.edit_error:
            out.append("관심사 못 고침")
        elif self.edit is not None:
            out.append("관심사 그대로")
        if self.found:
            out.append(f"찾기 {len(self.found)}")
        if self.overview is not None:
            out.append("관심사 보기")
        if self.help:
            out.append("도움말")
        return out


def _commit_message(edit: Edit) -> str:
    bits = []
    for key, items in edit.added.items():
        bits.append(f"{mailcmd.SECTION_KO[key]} +{len(items)}")
    for key, items in edit.removed.items():
        bits.append(f"{mailcmd.SECTION_KO[key]} −{len(items)}")
    return "메일 창구: 관심사 고침" + (f" ({' · '.join(bits)})" if bits else "")


def pick_profile(profiles: list[Profile], theme: str | None) -> Profile:
    if theme:
        want = " ".join(theme.split()).lower()
        for p in profiles:
            if " ".join(p.name.split()).lower() == want:
                return p
    return profiles[0]


def handle(ctx: "Context", msg: EmailMessage, ifile: InterestsFile, searcher: Callable | None = None,
           too_big: bool = False) -> Outcome:
    if too_big:
        return Outcome(mailcmd.Request(), help=True, too_big=True)
    req = mailcmd.parse_request(str(msg.get("Subject", "") or ""), mailcmd.body_text(msg))
    out = Outcome(req)
    text = ""
    if req.changes:
        holder: dict[str, Edit] = {}

        def change(old: str) -> str:
            doc = InterestsDoc(old)
            edit = Edit()
            for c in req.commands:
                if c.action == "add":
                    doc.add(c.section, c.values, req.theme, edit)
                elif c.action == "remove":
                    doc.remove(c.values, c.section, req.theme, edit)
            holder["edit"] = edit
            return doc.text

        try:
            text, out.saved = ifile.update(change, lambda: _commit_message(holder["edit"]))
            out.edit = holder.get("edit")
            if out.saved:
                ctx.interests = interests_mod.parse(text)
        except EditError as e:
            out.edit_error = str(e)
        except InterestsError as e:
            out.edit_error = f"고친 관심사.md 가 읽히지 않아 저장하지 않았습니다: {e}"
        except StoreError as e:
            out.edit_error = "관심사.md 를 저장하지 못했습니다. 잠시 뒤 다시 보내 주세요."
            ctx.errors.append(f"메일 창구: {e}")
    if req.searches:
        profile = pick_profile(ctx.interests.profiles, req.theme)
        for c in req.searches:
            found = lookup.find(c.values, req.period_days, profile, ctx.today, ctx.cfg.include_preprints,
                                searcher=searcher or europepmc.quick_search)
            details.complete(found.papers[:lookup.SHOW], ctx.journals, DETAILS_SECONDS, render.REPLY_CARDS,
                             ctx.affiliations, ctx.approximate)
            out.found.append(found)
    if req.show:
        try:
            out.overview = InterestsDoc(text or ifile.text()).overview()
        except StoreError:
            out.overview = []
    out.help = req.help or req.empty
    return out


def reply_headers(msg: EmailMessage) -> dict[str, str]:
    headers = {"Auto-Submitted": "auto-replied"}    # 받는 쪽 자동 응답이 이 메일에 다시 답하지 않게 (RFC 3834)
    try:
        mid = re.sub(r"\s+", "", str(msg.get("Message-ID", "") or ""))
        refs = " ".join(str(msg.get("References", "") or "").split())
    except (IndexError, ValueError, TypeError):
        mid, refs = "", ""
    if mid and re.fullmatch(r"<[^<>]{1,250}>", mid):
        headers["In-Reply-To"] = mid
        headers["References"] = f"{refs} {mid}".strip()[-900:]
    return headers


# --------------------------------------------------------------------------- 한 번 실행


def _repo_url() -> str:
    server, repo = os.environ.get("GITHUB_SERVER_URL", ""), os.environ.get("GITHUB_REPOSITORY", "")
    return f"{server}/{repo}" if server and repo else ""


def check(ctx: "Context", mailbox: Callable | None = None, searcher: Callable | None = None,
          ifile: InterestsFile | None = None) -> None:
    """받은편지함의 새 요청을 처리하고 답장한다. 문제가 생겨도 나머지 실행(매일 메일 등)은 막지 않는다."""
    cfg, sec = ctx.cfg, ctx.secrets
    if not cfg.inbox_enabled or ctx.mail_off:
        return
    allow = allowed_senders(sec, os.environ.get("INBOX_ALLOW", ""))
    if not allow:       # 평소 쓰는 Gmail 하나로 보내고 받는 사람: 요청이 올 다른 주소가 없으니 받은편지함을 열지 않는다
        return
    own = normalize_address(sec.user)
    st = ctx.store.state.setdefault("inbox", {})
    done: dict[str, str] = st.setdefault("done", {})
    counts: dict[str, dict[str, int]] = st.setdefault("count", {})
    today = ctx.today.isoformat()
    checked = st.get("checked", "")
    start = (dt.date.fromisoformat(checked) - dt.timedelta(days=1)) if checked \
        else ctx.today - dt.timedelta(days=FIRST_LOOKBACK_DAYS)
    start = max(start, ctx.today - dt.timedelta(days=MAX_LOOKBACK_DAYS))
    ifile = ifile or InterestsFile(ctx.repo, push=ctx.push)
    searcher = europepmc.Breaker(searcher or europepmc.quick_search)   # 검색 서버가 안 되면 남은 '찾기'는 기다리지 않음

    try:
        box = (mailbox or open_mailbox)(cfg, sec)
    except InboxError as e:
        ctx.errors.append(f"메일 창구: {e}")
        return
    skipped = {"자동·내 메일": 0, "허용 안 된 보낸 사람": 0, "보낸 사람 인증 안 됨": 0, "하루 요청 수 넘음": 0}
    handled: list[str] = []
    try:
        todo = []
        for uid, size, raw in box.since(start):
            head = email.message_from_bytes(raw, policy=policy.default)
            key = message_key(head)
            if key in done:
                continue
            addr = sender_of(head)
            norm = normalize_address(addr)
            reason = ""
            if not norm or norm == own or automatic(head):
                reason = "자동·내 메일"
            elif norm not in allow:
                reason = "허용 안 된 보낸 사람"
            elif not verified(head, norm):
                reason = "보낸 사람 인증 안 됨"
            if reason:
                done[key] = today
                skipped[reason] += 1
                continue
            todo.append((_date_of(head), uid, size, head, key, addr, norm))
        todo.sort(key=lambda t: (t[0], t[1]))
        left = 0
        for _, uid, size, head, key, addr, norm in todo:
            if len(handled) >= cfg.inbox_max_per_run:
                left += 1
                continue
            day_counts = counts.setdefault(today, {})
            skey = _sender_key(norm)
            if day_counts.get(skey, 0) >= PER_SENDER_DAY:
                done[key] = today
                skipped["하루 요청 수 넘음"] += 1
                continue
            too_big = size > MAX_BYTES
            msg = head if too_big else email.message_from_bytes(box.fetch(uid), policy=policy.default)
            day_counts[skey] = day_counts.get(skey, 0) + 1
            done[key] = today          # 받은 뒤 바로 적어 둔다: 처리하다 실패해도 같은 메일에 두 번 답하지 않게
            subject = str(msg.get("Subject", "") or "")
            try:
                out = handle(ctx, msg, ifile, searcher, too_big=too_big)
            except Exception as e:     # 메일 하나의 문제로 나머지 요청과 매일 메일을 막지 않는다
                log.exception("메일 창구: 요청 처리 오류")
                ctx.errors.append(scrub(f"메일 창구: 요청 처리 오류: {e}"))
                out = Outcome(mailcmd.Request(), error=scrub(str(e))[:300])
            mail = render.reply(subject, out, ctx.cfg, ctx.now, _repo_url())
            mail.to = [addr]
            mail.headers.update(reply_headers(msg))
            try:
                ctx.sender(mail, sec, cfg)
                sent = "답장 보냄"
            except (MailError, ValueError) as e:
                sent = "답장 못 보냄"
                ctx.errors.append(scrub(f"메일 창구 답장: {e}"))
            handled.append(f"{' · '.join(out.kinds) or '빈 요청'} ({sent})")
            ctx.commit(f"메일 창구: 요청 처리 ({' · '.join(out.kinds) or '빈 요청'})")
        st["checked"] = today
        if left:
            ctx.note(f"메일 창구: 이번에 다 못 읽은 요청 {left}통은 다음 실행에서 처리합니다")
    except InboxError as e:
        ctx.errors.append(f"메일 창구: {e}")
    finally:
        box.close()
    cutoff = (ctx.today - dt.timedelta(days=KEEP_DONE_DAYS)).isoformat()
    st["done"] = {k: v for k, v in done.items() if v >= cutoff}
    st["count"] = {d: c for d, c in counts.items() if d >= (ctx.today - dt.timedelta(days=1)).isoformat()}
    for i, line in enumerate(handled, 1):
        ctx.note(f"메일 창구: 요청 {i} · {line}")
    skips = [f"{k} {v}통" for k, v in skipped.items() if v]
    if skips:
        ctx.note("메일 창구: 읽지 않고 넘긴 메일 " + " · ".join(skips))
    if not handled and not skips:
        log.info("메일 창구: 새 요청 없음")
    ctx.commit("메일 창구 확인")


def probe(cfg, sec: Secrets, today: dt.date, mailbox: Callable | None = None) -> str:
    """점검: 받은편지함이 열리는지, 최근 이틀 메일 가운데 요청으로 읽을 메일이 몇 통인지."""
    allow = allowed_senders(sec, os.environ.get("INBOX_ALLOW", ""))
    box = (mailbox or open_mailbox)(cfg, sec)
    try:
        heads = box.since(today - dt.timedelta(days=1))
    finally:
        box.close()
    own = normalize_address(sec.user)
    ok = 0
    for _, _, raw in heads:
        head = email.message_from_bytes(raw, policy=policy.default)
        norm = normalize_address(sender_of(head))
        if norm and norm != own and not automatic(head) and norm in allow and verified(head, norm):
            ok += 1
    who = "INBOX_ALLOW" if os.environ.get("INBOX_ALLOW", "").strip() else "DIGEST_TO"
    return (f"받은편지함 열림 · 요청을 보낼 수 있는 주소 {len(allow)}개 ({who}) · 최근 이틀 메일 {len(heads)}통 중 "
            f"요청으로 읽을 메일 {ok}통")
