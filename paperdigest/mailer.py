"""메일 보내기 (Gmail 앱 비밀번호, SMTP). 주소와 비밀번호는 GitHub Secrets 에서만 받는다."""

from __future__ import annotations

import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from .config import Config
from .render import Mail

_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
LOGIN_FAILED = "메일 로그인 실패: SMTP_PASSWORD 가 보내는 계정(SMTP_USER)의 앱 비밀번호인지, 그 계정의 2단계 인증이 켜져 있는지 확인하세요."


class MailError(RuntimeError):
    pass


@dataclass
class Secrets:
    user: str
    password: str
    to: list[str]

    @property
    def ready(self) -> bool:
        return bool(self.user and self.password and self.to)

    def missing(self) -> list[str]:
        out = []
        if not self.user:
            out.append("SMTP_USER")
        if not self.password:
            out.append("SMTP_PASSWORD")
        if not self.to:
            out.append("DIGEST_TO")
        return out


def recipients(raw: str) -> list[str]:
    return [x for x in re.split(r"[\s,;]+", raw or "") if x]


def secrets_from_env() -> Secrets:
    return Secrets(
        user=(os.environ.get("SMTP_USER") or "").strip(),
        password=re.sub(r"\s+", "", os.environ.get("SMTP_PASSWORD") or ""),   # 앱 비밀번호는 띄어 써도 됨
        to=recipients(os.environ.get("DIGEST_TO") or ""),
    )


def problems(sec: Secrets) -> list[str]:
    out = [f"GitHub Secrets 에 {name} 이(가) 없습니다." for name in sec.missing()]
    if sec.user and not _EMAIL.match(sec.user):
        out.append("SMTP_USER 는 보내는 Gmail 주소 전체여야 합니다 (예: name@gmail.com).")
    bad = [x for x in sec.to if not _EMAIL.match(x)]
    if bad:
        out.append(f"DIGEST_TO 에 메일 주소가 아닌 값이 {len(bad)}개 있습니다. 쉼표로 나눠 적어 주세요.")
    return out


def build(mail: Mail, sec: Secrets, cfg: Config) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = mail.subject
    msg["From"] = formataddr((cfg.sender_name, sec.user))
    if mail.to:
        msg["To"] = ", ".join(mail.to)                      # 메일 창구 답장: 요청한 사람에게만
    else:
        msg["To"] = formataddr((cfg.sender_name, sec.user))  # 받는 사람끼리 주소가 보이지 않게 숨은 참조로 보냄
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sec.user.split("@")[-1] if "@" in sec.user else None)
    msg["X-Paper-Digest"] = "1"
    for name, value in mail.headers.items():
        msg[name] = value
    msg.set_content(mail.text)
    msg.add_alternative(mail.html, subtype="html")
    for name, data, mime in mail.attachments:
        maintype, _, subtype = mime.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=name)
    return msg


def send(mail: Mail, sec: Secrets, cfg: Config) -> None:
    if not sec.ready:
        raise MailError("메일 비밀값이 없습니다: " + ", ".join(sec.missing()))
    msg = build(mail, sec, cfg)
    to = mail.to or sec.to
    try:
        if cfg.smtp_port == 465:
            with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=ssl.create_default_context(), timeout=60) as s:
                s.login(sec.user, sec.password)
                s.send_message(msg, from_addr=sec.user, to_addrs=to)
        else:
            with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=60) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(sec.user, sec.password)
                s.send_message(msg, from_addr=sec.user, to_addrs=to)
    except smtplib.SMTPAuthenticationError:
        raise MailError(LOGIN_FAILED) from None
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"메일을 보내지 못했습니다: {e}") from None


def check_login(sec: Secrets, cfg: Config) -> None:
    """점검: 메일은 보내지 않고, 보내는 계정으로 로그인되는지만 본다. 안 되면 MailError."""
    try:
        if cfg.smtp_port == 465:
            with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=ssl.create_default_context(), timeout=60) as s:
                s.login(sec.user, sec.password)
        else:
            with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=60) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(sec.user, sec.password)
    except smtplib.SMTPAuthenticationError:
        raise MailError(LOGIN_FAILED) from None
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"메일 서버에 연결하지 못했습니다: {e}") from None

