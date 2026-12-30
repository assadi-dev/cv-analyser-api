"""
Replacing the address of an account, through real requests.

The address is what signs in: these tests are about who may replace it, who is
told, and what stops working.
"""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select, update

from app.api.v1 import auth
from app.api.v1.account import email_changes
from app.api.v1.auth import account_attempts, address_attempts, link_requests
from app.core.database import get_db
from app.main import app
from app.models import AuthSession, PasswordReset, User
from app.services import email_verification_service, password_reset_service
from app.services.mail_service import MailService

PASSWORD = "Bonjour123"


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
    for limiter in (account_attempts, address_attempts, link_requests, email_changes):
        limiter.reset()


@pytest.fixture
def mails(monkeypatch):
    """The e-mails that would have left: (kind, address)."""
    sent = []

    def record(kind):
        async def send(self, to, *args):
            sent.append((kind, to))
            return True

        return send

    for kind in ("verification", "new_address", "email_changed", "password_reset", "account_ready"):
        monkeypatch.setattr(MailService, f"send_{kind}", record(kind))
    return sent


@pytest.fixture
async def http(db_session, monkeypatch, mails):
    async def same_session():
        yield db_session

    app.dependency_overrides[get_db] = same_session
    for module in (email_verification_service, password_reset_service):
        monkeypatch.setattr(module, "AsyncSessionFactory", SameSession(db_session))
    send_link = email_verification_service.send_verification_link
    monkeypatch.setattr(auth, "send_verification_link", send_link)
    transport = httpx.ASGITransport(app=app, client=("203.0.113.7", 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        yield client
    app.dependency_overrides.clear()


def address() -> str:
    return f"jane-{uuid.uuid4().hex}@example.com"


async def sign_up(http, email) -> dict:
    body = {"email": email, "password": PASSWORD, "first_name": "Jane", "last_name": "Doe"}
    response = await http.post("/auth/register", json=body)
    assert response.status_code == 201
    return response.json()


async def change(http, tokens, email, password=PASSWORD):
    return await http.post(
        "/account/email",
        json={"email": email, "password": password},
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )


async def sign_in(http, email) -> int:
    body = {"email": email, "password": PASSWORD}
    return (await http.post("/auth/login", json=body)).status_code


async def user_of(db, email) -> User:
    return (await db.execute(select(User).where(User.email == email))).scalar_one()


async def count(db, model, user_id) -> int:
    query = select(func.count()).select_from(model).where(model.user_id == user_id)
    return (await db.execute(query)).scalar_one()


def code(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def test_new_address_signs_in_and_both_addresses_are_written_to(http, db_session, mails):
    old, new = address(), address()
    tokens = await sign_up(http, old)
    mails.clear()

    response = await change(http, tokens, f"  {new.upper()} ")

    assert response.status_code == 200
    assert response.json() == {"email": new}
    assert await sign_in(http, new) == 200
    assert await sign_in(http, old) == 401
    assert sorted(mails)[0] == ("email_changed", old)
    assert ("new_address", new) not in mails  # never confirmed: still the sign-up e-mail
    assert ("verification", new) in mails


async def test_confirmed_address_gets_a_new_deadline(http, db_session, mails):
    old, new = address(), address()
    tokens = await sign_up(http, old)
    long_ago = datetime.now(UTC) - timedelta(days=100)
    await db_session.execute(
        update(User).where(User.email == old).values(email_verified=True, created_at=long_ago)
    )
    mails.clear()

    assert (await change(http, tokens, new)).status_code == 200

    user = await user_of(db_session, new)
    assert user.email_verified is False
    assert user.confirm_email_by > datetime.now(UTC) + timedelta(days=6)
    assert ("new_address", new) in mails


async def test_never_confirmed_address_keeps_its_deadline(http, db_session):
    old, new = address(), address()
    tokens = await sign_up(http, old)
    deadline = (await user_of(db_session, old)).confirm_email_by

    await change(http, tokens, new)

    assert (await user_of(db_session, new)).confirm_email_by == deadline


async def test_other_devices_and_old_links_stop_working(http, db_session, mails):
    old, new = address(), address()
    tokens = await sign_up(http, old)
    await http.post("/auth/login", json={"email": old, "password": PASSWORD})
    await http.post("/auth/forgot-password", json={"email": old})
    user = await user_of(db_session, old)
    assert await count(db_session, AuthSession, user.id) == 2
    assert await count(db_session, PasswordReset, user.id) == 1

    await change(http, tokens, new)

    assert await count(db_session, AuthSession, user.id) == 1
    assert await count(db_session, PasswordReset, user.id) == 0
    renewed = await http.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert renewed.status_code == 200


@pytest.mark.parametrize(
    ("password", "new", "expected"),
    [
        ("Faux12345", None, (400, "INVALID_PASSWORD")),
        (PASSWORD, "same", (400, "EMAIL_UNCHANGED")),
        (PASSWORD, "taken", (409, "DUPLICATE_ENTITY")),
    ],
)
async def test_refusals_change_nothing(http, db_session, mails, password, new, expected):
    old, taken = address(), address()
    await sign_up(http, taken)
    tokens = await sign_up(http, old)
    mails.clear()

    wanted = {None: address(), "same": old, "taken": taken}[new]
    response = await change(http, tokens, wanted, password)

    assert code(response) == expected
    assert await user_of(db_session, old)
    assert mails == []


async def test_google_account_cannot_change_it(http, db_session, mails):
    old = address()
    tokens = await sign_up(http, old)
    await db_session.execute(update(User).where(User.email == old).values(auth_provider="google"))
    mails.clear()

    assert code(await change(http, tokens, address())) == (403, "EMAIL_CHANGE_NOT_ALLOWED")
    assert mails == []


async def test_needs_a_session_and_attempts_are_counted(http):
    old = address()
    anonymous = await http.post("/account/email", json={"email": address(), "password": PASSWORD})
    assert anonymous.status_code == 401
    tokens = await sign_up(http, old)

    answers = [(await change(http, tokens, address(), "Faux12345")).status_code for _ in range(6)]

    assert answers == [400] * 5 + [429]
