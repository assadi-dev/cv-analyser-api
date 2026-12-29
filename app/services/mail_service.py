"""The e-mails sent to users, by SMTP. Their texts are in app/templates/emails."""

import asyncio
import smtplib
import ssl
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.identity import PRODUCT_NAME
from app.core.logging import get_logger

logger = get_logger(__name__)

_TIMEOUT_SECONDS = 10
# Between one attempt and the next, when the mail server is busy or out of reach.
_RETRY_DELAYS = (2, 10)
_PARIS = ZoneInfo("Europe/Paris")
_MONTHS = (
    "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
    "août", "septembre", "octobre", "novembre", "décembre",
)

# A name typed by the user is escaped in the HTML version. A forgotten value is an
# error, not a hole in the sentence.
_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parents[1] / "templates" / "emails"),
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def _in_french(moment: datetime) -> str:
    """29 décembre 2026 à 14 h 32, in Paris."""
    there = moment.astimezone(_PARIS)
    day = "1er" if there.day == 1 else there.day
    return f"{day} {_MONTHS[there.month - 1]} {there.year} à {there.hour} h {there.minute:02d}"


class MailService:
    """
    Each method answers whether the e-mail left. None raises: what the user was doing
    must succeed without it. Three attempts can take most of a minute, so call them
    from a background task, once the change is saved.
    """

    async def send_verification(self, to: str, first_name: str | None, url: str) -> bool:
        return await self._send(
            "verification", "Confirmez votre adresse e-mail", to, first_name=first_name, url=url
        )

    async def send_password_reset(self, to: str, first_name: str | None, url: str) -> bool:
        return await self._send(
            "password_reset", "Choisissez un nouveau mot de passe", to,
            first_name=first_name, url=url,
        )

    async def send_password_changed(
        self, to: str, first_name: str | None, url: str, changed_at: datetime
    ) -> bool:
        """`url` is the public page that asks for a new link, never a link that signs in."""
        return await self._send(
            "password_changed", "Votre mot de passe a été modifié", to,
            first_name=first_name, url=url, changed_at=_in_french(changed_at),
        )

    async def send_email_changed(
        self, to: str, first_name: str | None, new_email: str, url: str, changed_at: datetime
    ) -> bool:
        """`to` is the address that was replaced."""
        return await self._send(
            "email_changed", "Votre adresse de connexion a été modifiée", to,
            first_name=first_name, new_email=new_email, url=url,
            changed_at=_in_french(changed_at),
        )

    async def send_new_address(self, to: str, first_name: str | None, url: str) -> bool:
        return await self._send(
            "new_address", "Confirmez votre nouvelle adresse e-mail", to,
            first_name=first_name, url=url,
        )

    async def send_account_ready(self, to: str, first_name: str | None, url: str) -> bool:
        return await self._send(
            "account_ready", f"Votre compte {PRODUCT_NAME} est prêt", to,
            first_name=first_name, url=url,
        )

    async def _send(self, template: str, subject: str, to: str, **values: str | None) -> bool:
        try:
            values |= {"subject": subject, "product": PRODUCT_NAME}
            html = _templates.get_template(f"{template}.html").render(values).lstrip()
            text = _templates.get_template(f"{template}.txt").render(values)
            if settings.smtp_host:
                await _deliver_or_retry(_message(subject, to, text, html))
            elif settings.environment == "development":
                path = await run_in_threadpool(_write, template, html)
                logger.info(f"E-mail not sent, written to {path}")
            else:
                logger.error("E-mail not sent: SMTP_HOST is empty", extra={"template": template})
                return False
        except Exception as exc:
            # A refusal of the server often quotes the address: only its code is kept.
            # Anything else is a mistake in the code, and needs its traceback.
            is_refusal = isinstance(exc, OSError)
            logger.error(
                "E-mail not sent",
                exc_info=not is_refusal,
                extra={
                    "template": template,
                    "error": type(exc).__name__,
                    "smtp_code": getattr(exc, "smtp_code", None),
                },
            )
            return False
        return True


def _message(subject: str, to: str, text: str, html: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((PRODUCT_NAME, settings.mail_from))
    message["To"] = to
    message["Date"] = format_datetime(datetime.now(UTC))
    message["Message-ID"] = make_msgid(domain=settings.mail_from.rpartition("@")[2])
    # Keeps the "out of office" answers away.
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    return message


async def _deliver_or_retry(message: EmailMessage) -> None:
    """The same message each time: a mailbox that gets it twice can tell from its id."""
    for delay in _RETRY_DELAYS:
        try:
            return await run_in_threadpool(_deliver, message)
        except OSError as exc:
            if _is_final(exc):
                raise
        await asyncio.sleep(delay)
    await run_in_threadpool(_deliver, message)


def _is_final(exc: OSError) -> bool:
    """In SMTP, a code from 500 means no: a wrong password, an address that does not exist."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return all(code >= 500 for code, _ in exc.recipients.values())
    if isinstance(exc, smtplib.SMTPResponseException):
        return exc.smtp_code >= 500
    return isinstance(exc, smtplib.SMTPNotSupportedError)


def _deliver(message: EmailMessage) -> None:
    host, port = settings.smtp_host, settings.smtp_port
    context = ssl.create_default_context()
    if settings.smtp_security == "tls":
        server = smtplib.SMTP_SSL(host, port, timeout=_TIMEOUT_SECONDS, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=_TIMEOUT_SECONDS)
    with server:
        if settings.smtp_security == "starttls":
            server.starttls(context=context)
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        server.send_message(message)


def _write(template: str, html: str) -> Path:
    folder = Path(settings.mail_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{template}.html"
    path.write_text(html, encoding="utf-8")
    return path.resolve()
