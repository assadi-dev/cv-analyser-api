"""
Forgotten passwords, through real requests.

The link opens an account without its password: most of these tests are about who
does not get one, and when it stops working.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select, update

from app.api.v1.auth import account_attempts, address_attempts, link_requests
from app.core.database import get_db
from app.core.security import hash_token
from app.main import app
from app.models import AuthSession, PasswordReset, User
from app.services import password_reset_service
from app.services.mail_service import MailService

OLD, NEW = "Bonjour123", "Nouveau456"
ANSWER = {"message": "If an account exists for this email, a reset link will be sent."}


class SameSession:
    """The background task opens its own session: here, the one of the test."""

    def __init__(self, db):
        self.db = db

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *_):
        return None


@pytest.fixture(autouse=True)
def _no_attempt_yet():
    for limiter in (account_attempts, address_attempts, link_requests):
        limiter.reset()


@pytest.fixture
def mails(monkeypatch):
    """The e-mails that would have left: (kind, address, link)."""
    sent = []

    async def reset(self, to, first_name, url):
        sent.append(("reset", to, url))
        return True

    async def changed(self, to, first_name, url, changed_at):
        sent.append(("changed", to, url))
        return True

    monkeypatch.setattr(MailService, "send_password_reset", reset)
    monkeypatch.setattr(MailService, "send_password_changed", changed)
    return sent


@pytest.fixture
async def http(db_session, monkeypatch, mails):
    async def same_session():
        yield db_session

    app.dependency_overrides[get_db] = same_session
    monkeypatch.setattr(password_reset_service, "AsyncSessionFactory", SameSession(db_session))
    transport = httpx.ASGITransport(app=app, client=("203.0.113.7", 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1/auth") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
async def email(http) -> str:
    """Someone who signed up with an e-mail and a password."""
    address = f"jane-{uuid.uuid4().hex}@example.com"
    body = {"email": address, "password": OLD, "first_name": "Jane", "last_name": "Doe"}
    assert (await http.post("/register", json=body)).status_code == 201
    return address


async def ask(http, email):
    return await http.post("/forgot-password", json={"email": email})


async def token_for(http, mails, email) -> str:
    await ask(http, email)
    link = r"http://localhost:3000/nouveau-mot-de-passe\?jeton=([\w-]{43})"
    return re.fullmatch(link, mails[-1][2])[1]


async def reset(http, token, password=NEW):
    return await http.post("/reset-password", json={"token": token, "password": password})


async def sign_in(http, email, password) -> int:
    body = {"email": email, "password": password}
    return (await http.post("/login", json=body)).status_code


def code(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


REFUSED = (400, "INVALID_RESET_LINK")


class TestAsking:
    async def test_sends_a_link_and_keeps_only_its_hash(self, http, db_session, mails, email):
        response = await ask(http, f" {email.upper()} ")
        assert (response.status_code, response.json()) == (202, ANSWER)
        ((kind, to, url),) = mails
        assert (kind, to) == ("reset", email)

        row = (await db_session.execute(select(PasswordReset))).scalar_one()
        assert row.token_hash == hash_token(url.split("jeton=")[1])
        left = row.expires_at - datetime.now(UTC)
        assert timedelta(minutes=59) < left <= timedelta(hours=1)

    @pytest.mark.parametrize(
        "change", [{"auth_provider": "google"}, {"is_active": False}, {"email": "gone@example.com"}]
    )
    async def test_ignores_other_accounts_without_saying_so(
        self, http, db_session, mails, email, change
    ):
        await db_session.execute(update(User).where(User.email == email).values(**change))
        db_session.expire_all()
        response = await ask(http, email)
        assert (response.status_code, response.json()) == (202, ANSWER)
        assert mails == []
        count = select(func.count()).select_from(PasswordReset)
        assert (await db_session.execute(count)).scalar_one() == 0

    async def test_an_old_account_can_get_its_first_password(self, http, db_session, mails, email):
        await db_session.execute(update(User).where(User.email == email).values(password=None))
        db_session.expire_all()
        assert (await reset(http, await token_for(http, mails, email))).status_code == 200
        assert await sign_in(http, email, NEW) == 200

    async def test_a_database_failure_does_not_change_the_answer(self, http, monkeypatch, email):
        def down():
            raise ConnectionError("down")

        monkeypatch.setattr(password_reset_service, "AsyncSessionFactory", down)
        response = await ask(http, email)
        assert (response.status_code, response.json()) == (202, ANSWER)

    async def test_an_address_that_is_not_one_is_refused(self, http, mails):
        assert code(await ask(http, "jane@")) == (422, "VALIDATION_ERROR")

    async def test_nobody_is_flooded(self, http, mails, email):
        """And an unknown address is limited in the same way."""
        for address in (email, f"x{email}"):
            statuses = [(await ask(http, address)).status_code for _ in range(4)]
            assert statuses == [202, 202, 202, 429]
        assert len(mails) == 3


class TestChoosing:
    async def test_changes_the_password_and_closes_every_session(
        self, http, db_session, mails, email
    ):
        response = await reset(http, await token_for(http, mails, email))
        assert (response.status_code, response.json()) == (
            200,
            {"message": "Password updated successfully"},
        )
        count = select(func.count(AuthSession.id)).join(User).where(User.email == email)
        assert (await db_session.execute(count)).scalar_one() == 0
        assert await sign_in(http, email, OLD) == 401
        assert await sign_in(http, email, NEW) == 200

    async def test_confirms_the_address(self, http, db_session, mails, email):
        """The link came by e-mail: its owner can now link Google, or keep the account."""
        verified = select(User.email_verified).where(User.email == email)
        assert (await db_session.execute(verified)).scalar_one() is False
        await reset(http, await token_for(http, mails, email))
        assert (await db_session.execute(verified)).scalar_one() is True

    async def test_tells_the_owner(self, http, mails, email):
        await reset(http, await token_for(http, mails, email))
        assert mails[-1] == ("changed", email, "http://localhost:3000/mot-de-passe-oublie")

    async def test_a_link_works_once(self, http, mails, email):
        token = await token_for(http, mails, email)
        assert (await reset(http, token)).status_code == 200
        assert code(await reset(http, token, "Encore789")) == REFUSED
        assert await sign_in(http, email, NEW) == 200
        assert [kind for kind, *_ in mails] == ["reset", "changed"]

    async def test_only_the_last_link_works(self, http, mails, email):
        first = await token_for(http, mails, email)
        last = await token_for(http, mails, email)
        assert code(await reset(http, first)) == REFUSED
        assert (await reset(http, last)).status_code == 200

    async def test_a_weak_password_does_not_waste_the_link(self, http, mails, email):
        token = await token_for(http, mails, email)
        for weak in ("Court1", "sansmajuscule1", "SansChiffre"):
            assert code(await reset(http, token, weak)) == (422, "VALIDATION_ERROR")
        assert (await reset(http, token)).status_code == 200

    async def test_an_expired_or_unknown_link_is_refused(self, http, db_session, mails, email):
        token = await token_for(http, mails, email)
        past = datetime.now(UTC) - timedelta(seconds=1)
        await db_session.execute(update(PasswordReset).values(expires_at=past))
        db_session.expire_all()
        for refused in (token, "unknown", ""):
            assert code(await reset(http, refused)) == REFUSED
        assert await sign_in(http, email, OLD) == 200

    @pytest.mark.parametrize("change", [{"auth_provider": "google"}, {"is_active": False}])
    async def test_the_account_is_checked_again(self, http, db_session, mails, email, change):
        """It may have changed since the link was sent."""
        token = await token_for(http, mails, email)
        await db_session.execute(update(User).where(User.email == email).values(**change))
        db_session.expire_all()
        assert code(await reset(http, token)) == REFUSED

    async def test_links_cannot_be_guessed_at_will(self, http):
        statuses = [(await reset(http, f"guess-{n}")).status_code for n in range(51)]
        assert statuses == [400] * 50 + [429]
