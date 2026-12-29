"""The e-mails: their content, how they leave, and what happens when they cannot."""

import logging
import smtplib
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, settings
from app.services import mail_service
from app.services.mail_service import MailService

TO = "camille@example.test"
URL = "https://app.example.test/lien?jeton=abc&suite=1"


class FakeServer:
    """Stands for smtplib.SMTP, and keeps what it was told."""

    calls: list = []
    refusal: Exception | None = None
    refused_attempts: float = float("inf")

    def __init__(self, host, port, timeout, **options):
        self.calls.append((type(self).__name__, host, port))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def starttls(self, context):
        self.calls.append("starttls")

    def login(self, username, password):
        self.calls.append(("login", username, password))

    def send_message(self, message):
        self.calls.append("send")
        if self.refusal and self.calls.count("send") <= self.refused_attempts:
            raise self.refusal
        self.calls.append(message)


class FakeTlsServer(FakeServer):
    pass


@pytest.fixture
def smtp(monkeypatch):
    monkeypatch.setattr(FakeServer, "calls", [])
    monkeypatch.setattr(FakeServer, "refusal", None)
    monkeypatch.setattr(FakeServer, "refused_attempts", float("inf"))
    monkeypatch.setattr(mail_service, "_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(smtplib, "SMTP", FakeServer)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeTlsServer)
    for name, value in {
        "smtp_host": "smtp.example.test",
        "smtp_username": "matchcv",
        "smtp_password": SecretStr("sesame"),
        "mail_from": "no-reply@example.test",
    }.items():
        monkeypatch.setattr(settings, name, value)
    return FakeServer


@pytest.fixture
def logged(monkeypatch, caplog):
    """The loggers of the app keep their records to themselves, and Alembic turned them off."""
    monkeypatch.setattr(mail_service.logger, "disabled", False)
    monkeypatch.setattr(mail_service.logger, "propagate", True)
    caplog.set_level(logging.INFO)
    return caplog


def parts(message):
    text, html = message.iter_parts()
    return text.get_content(), html.get_content()


async def test_leaves_by_smtp_in_both_versions(smtp):
    assert await MailService().send_verification(TO, "Camille", URL) is True

    *steps, message = smtp.calls
    assert steps == [
        ("FakeServer", "smtp.example.test", 587),
        "starttls",
        ("login", "matchcv", "sesame"),
        "send",
    ]
    assert message["To"] == TO
    assert message["From"] == "MatchCV <no-reply@example.test>"
    assert message["Subject"] == "Confirmez votre adresse e-mail"
    text, html = parts(message)
    assert "Bonjour Camille," in text and URL in text
    assert html.startswith("<!doctype html>") and "Bonjour Camille," in html
    assert html.count(URL.replace("&", "&amp;")) == 3  # The button, then the address in full.


async def test_can_use_tls_from_the_start(smtp, monkeypatch):
    monkeypatch.setattr(settings, "smtp_security", "tls")
    monkeypatch.setattr(settings, "smtp_port", 465)
    await MailService().send_account_ready(TO, "Camille", URL)

    assert smtp.calls[0] == ("FakeTlsServer", "smtp.example.test", 465)
    assert "starttls" not in smtp.calls


@pytest.mark.parametrize(
    ("kind", "subject", "words"),
    [
        ("verification", "Confirmez votre adresse e-mail", "24 heures"),
        ("password_reset", "Choisissez un nouveau mot de passe", "1 heure"),
        ("account_ready", "Votre compte MatchCV est prêt", "service d'IA"),
    ],
)
async def test_each_email_says_what_it_is_for(smtp, kind, subject, words):
    assert await getattr(MailService(), f"send_{kind}")(TO, "Camille", URL)
    message = smtp.calls[-1]
    text, html = parts(message)
    assert message["Subject"] == subject
    assert words in text
    assert words in html.replace("&#39;", "'")


async def test_a_changed_password_gives_the_time_in_paris(smtp):
    winter = datetime(2026, 12, 29, 13, 32, tzinfo=UTC)
    await MailService().send_password_changed(TO, "Camille", URL, winter)
    assert all("29 décembre 2026 à 14 h 32" in part for part in parts(smtp.calls[-1]))

    summer = datetime(2027, 6, 30, 22, 5, tzinfo=UTC)
    await MailService().send_password_changed(TO, "Camille", URL, summer)
    assert "1er juillet 2027 à 0 h 05" in parts(smtp.calls[-1])[0]


async def test_a_name_cannot_add_markup(smtp):
    await MailService().send_verification(TO, '<a href="https://evil.test">Clic</a>', URL)
    assert "<a href=\"https://evil.test\"" not in parts(smtp.calls[-1])[1]


async def test_a_person_without_a_name_is_still_greeted(smtp):
    await MailService().send_verification(TO, None, URL)
    assert all("Bonjour," in part for part in parts(smtp.calls[-1]))


@pytest.mark.parametrize(
    "refusal",
    [
        TimeoutError("timed out"),
        smtplib.SMTPAuthenticationError(535, b"no"),
        smtplib.SMTPRecipientsRefused({TO: (550, b"unknown")}),
    ],
)
async def test_a_failure_is_logged_and_not_raised(smtp, logged, refusal):
    smtp.refusal = refusal
    assert await MailService().send_verification(TO, "Camille", URL) is False

    record = logged.records[-1]
    assert (record.levelname, record.error) == ("ERROR", type(refusal).__name__)
    # Neither the person nor the link, which signs in, may stay in the logs.
    written = str(record.__dict__)
    assert TO not in written and URL not in written and "sesame" not in written


@pytest.mark.parametrize(
    ("refusal", "attempts"),
    [
        (TimeoutError("timed out"), 3),
        (smtplib.SMTPServerDisconnected("bye"), 3),
        (smtplib.SMTPRecipientsRefused({TO: (451, b"later")}), 3),
        (smtplib.SMTPDataError(554, b"spam"), 1),
        (smtplib.SMTPRecipientsRefused({TO: (550, b"unknown")}), 1),
        (smtplib.SMTPAuthenticationError(535, b"no"), 1),
    ],
)
async def test_tries_again_unless_the_answer_is_no(smtp, refusal, attempts):
    smtp.refusal = refusal
    assert await MailService().send_verification(TO, "Camille", URL) is False
    assert smtp.calls.count("send") == attempts


async def test_a_second_attempt_can_succeed(smtp, logged):
    smtp.refusal, smtp.refused_attempts = TimeoutError("timed out"), 1
    assert await MailService().send_verification(TO, "Camille", URL) is True
    assert smtp.calls[-1]["To"] == TO
    assert not [record for record in logged.records if record.levelname == "ERROR"]


async def test_without_a_server_development_writes_a_file(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "mail_dir", str(tmp_path / "mails"))
    assert await MailService().send_password_reset(TO, "Camille", URL) is True

    (file,) = (tmp_path / "mails").iterdir()
    assert file.name.endswith("-password_reset.html")
    assert "Nouveau mot de passe" in file.read_text(encoding="utf-8")


async def test_without_a_server_production_writes_nothing(monkeypatch, tmp_path, logged):
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "mail_dir", str(tmp_path / "mails"))

    assert await MailService().send_password_reset(TO, "Camille", URL) is False
    assert not (tmp_path / "mails").exists()
    assert "SMTP_HOST" in logged.records[-1].message


@pytest.mark.parametrize(
    "values",
    [
        {"smtp_host": "smtp.example.test", "mail_from": ""},
        {"smtp_username": "matchcv", "smtp_security": "none"},
        {"environment": "production", "web_app_url": "http://localhost:3000"},
        {"web_app_url": "http://localhost:3000/"},
    ],
)
def test_a_half_filled_setup_is_refused(values):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)
