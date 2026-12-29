"""
Confirming an address, through real requests.

An account works for seven days without it. After that, only the routes that let
the user confirm, sign out or leave still answer.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select, update

from app.api.v1 import auth
from app.core import dependencies
from app.core.database import get_db
from app.core.dependencies import require_confirmed_email
from app.core.security import hash_token
from app.main import app
from app.models import EmailVerification, User
from app.services import email_verification_service
from app.services.mail_service import MailService
from tests.integration.test_password_reset import SameSession, code

PASSWORD = "Bonjour123"
REFUSED = (400, "INVALID_VERIFICATION_LINK")
OVERDUE = (403, "EMAIL_NOT_VERIFIED")


@pytest.fixture(autouse=True)
def _no_attempt_yet():
    for limiter in (auth.account_attempts, auth.address_attempts, auth.link_requests):
        limiter.reset()


@pytest.fixture
def mails(monkeypatch):
    """The e-mails that would have left: (kind, address, link)."""
    sent = []

    def record(kind):
        async def send(self, to, first_name, url):
            sent.append((kind, to, url))
            return True

        return send

    monkeypatch.setattr(MailService, "send_verification", record("verification"))
    monkeypatch.setattr(MailService, "send_account_ready", record("ready"))
    return sent


@pytest.fixture
async def http(db_session, monkeypatch, mails):
    async def same_session():
        yield db_session

    app.dependency_overrides[get_db] = same_session
    for module in (email_verification_service, dependencies):
        monkeypatch.setattr(module, "AsyncSessionFactory", SameSession(db_session))
    monkeypatch.setattr(
        auth, "send_verification_link", email_verification_service.send_verification_link
    )
    transport = httpx.ASGITransport(app=app, client=("203.0.113.7", 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
async def email(http) -> str:
    """Someone who just signed up, and is signed in."""
    address = f"jane-{uuid.uuid4().hex}@example.com"
    body = {"email": address, "password": PASSWORD, "first_name": "Jane", "last_name": "Doe"}
    response = await http.post("/auth/register", json=body)
    assert response.status_code == 201
    http.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
    return address


async def change(db_session, email, **values):
    await db_session.execute(update(User).where(User.email == email).values(**values))
    db_session.expire_all()


async def sign_in(http, email):
    response = await http.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200
    http.headers["Authorization"] = f"Bearer {response.json()['access_token']}"


async def sign_in_after(http, db_session, email, **age):
    await change(db_session, email, created_at=datetime.now(UTC) - timedelta(**age))
    await sign_in(http, email)


async def confirm(http, token):
    return await http.post("/auth/verify-email", json={"token": token})


def token_of(mail) -> str:
    return re.fullmatch(r"http://localhost:3000/confirmer-adresse\?jeton=([\w-]{43})", mail[2])[1]


async def is_verified(db_session, email) -> bool:
    query = select(User.email_verified).where(User.email == email)
    return (await db_session.execute(query)).scalar_one()


class TestTheLink:
    async def test_follows_the_sign_up(self, http, db_session, mails, email):
        ((kind, to, _),) = mails
        assert (kind, to) == ("verification", email)
        row = (await db_session.execute(select(EmailVerification))).scalar_one()
        assert row.token_hash == hash_token(token_of(mails[0]))
        left = row.expires_at - datetime.now(UTC)
        assert timedelta(hours=23, minutes=59) < left <= timedelta(hours=24)
        assert not await is_verified(db_session, email)

    async def test_confirms_the_address_once(self, http, db_session, mails, email):
        """Without a session: the e-mail may be read on another device."""
        del http.headers["Authorization"]
        token = token_of(mails[0])
        response = await confirm(http, token)
        assert (response.status_code, response.json()) == (
            200,
            {"message": "Email verified successfully"},
        )
        assert await is_verified(db_session, email)
        assert mails[1:] == [("ready", email, "http://localhost:3000/dashboard")]

        assert code(await confirm(http, token)) == REFUSED
        assert len(mails) == 2

    async def test_does_not_work_when_expired_or_unknown(self, http, db_session, mails, email):
        past = datetime.now(UTC) - timedelta(seconds=1)
        await db_session.execute(update(EmailVerification).values(expires_at=past))
        db_session.expire_all()
        for token in (token_of(mails[0]), "unknown", ""):
            assert code(await confirm(http, token)) == REFUSED
        assert not await is_verified(db_session, email)

    async def test_does_not_confirm_a_closed_account(self, http, db_session, mails, email):
        await change(db_session, email, is_active=False)
        assert code(await confirm(http, token_of(mails[0]))) == REFUSED

    async def test_a_database_failure_does_not_undo_the_sign_up(self, http, monkeypatch):
        def down():
            raise ConnectionError("down")

        monkeypatch.setattr(email_verification_service, "AsyncSessionFactory", down)
        body = {"email": f"{uuid.uuid4().hex}@example.com", "password": PASSWORD}
        body |= {"first_name": "Jane", "last_name": "Doe"}
        assert (await http.post("/auth/register", json=body)).status_code == 201


class TestAskingAgain:
    async def test_replaces_the_link(self, http, mails, email):
        response = await http.post("/auth/resend-verification")
        assert (response.status_code, response.json()) == (
            202,
            {"message": "If your email is not verified yet, a new link will be sent."},
        )
        first, second = map(token_of, mails)
        assert code(await confirm(http, first)) == REFUSED
        assert (await confirm(http, second)).status_code == 200

    async def test_sends_nothing_once_confirmed(self, http, db_session, mails, email):
        await change(db_session, email, email_verified=True)
        assert (await http.post("/auth/resend-verification")).status_code == 202
        assert len(mails) == 1

    async def test_is_limited(self, http, mails, email):
        statuses = [(await http.post("/auth/resend-verification")).status_code for _ in range(4)]
        assert statuses == [202, 202, 202, 429]
        assert len(mails) == 4

    async def test_is_for_the_account_signed_in(self, http):
        assert (await http.post("/auth/resend-verification")).status_code == 401


class TestTheTimeGiven:
    async def test_everything_works_for_seven_days(self, http, db_session, email):
        assert (await http.get("/cvs")).status_code == 200
        await sign_in_after(http, db_session, email, days=6, hours=23)
        assert (await http.get("/cvs")).status_code == 200

        me = (await http.get("/account/me")).json()
        assert me["email_verified"] is False
        left = datetime.fromisoformat(me["confirm_email_by"]) - datetime.now(UTC)
        assert timedelta(minutes=59) < left <= timedelta(hours=1)

    async def test_then_the_account_waits(self, http, db_session, email):
        await sign_in_after(http, db_session, email, days=7, seconds=1)
        assert code(await http.get("/cvs")) == OVERDUE
        assert code(await http.get("/preferences/profile")) == OVERDUE

    async def test_what_still_answers(self, http, db_session, mails, email):
        await sign_in_after(http, db_session, email, days=8)
        assert (await http.get("/account/me")).status_code == 200
        assert (await http.post("/auth/resend-verification")).status_code == 202
        assert (await http.post("/account/remove", json={"confirm": True})).status_code == 200

    async def test_confirming_opens_the_account_at_once(self, http, db_session, mails, email):
        """Even with a token made before."""
        await sign_in_after(http, db_session, email, days=8)
        assert code(await http.get("/cvs")) == OVERDUE
        assert (await confirm(http, token_of(mails[0]))).status_code == 200
        assert (await http.get("/cvs")).status_code == 200
        assert (await http.get("/account/me")).json()["confirm_email_by"] is None

    async def test_a_renewed_session_keeps_the_limit(self, http, db_session, email):
        await change(db_session, email, created_at=datetime.now(UTC) - timedelta(days=8))
        body = {"email": email, "password": PASSWORD}
        tokens = (await http.post("/auth/login", json=body)).json()
        renewed = await http.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
        http.headers["Authorization"] = f"Bearer {renewed.json()['access_token']}"
        assert code(await http.get("/cvs")) == OVERDUE

    async def test_a_confirmed_account_has_no_limit(self, http, db_session, email):
        """As every account made with Google."""
        await change(db_session, email, email_verified=True)
        await sign_in_after(http, db_session, email, days=400)
        assert (await http.get("/cvs")).status_code == 200


def test_every_route_is_covered():
    """A new router has to choose: behind the limit, or among these exceptions."""
    free = {
        route.path.removeprefix("/api/v1").split("/")[1]
        for route in app.routes
        if isinstance(route, APIRoute)
        and route.path.startswith("/api/v1")
        and require_confirmed_email not in [d.call for d in route.dependant.dependencies]
    }
    assert free == {"account", "auth"}
