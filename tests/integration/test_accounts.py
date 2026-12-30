"""
Accounts and sessions, through real requests.

What matters most here is what gets refused: each of these refusals is the only
thing between a stranger and someone's CVs.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from sqlalchemy import func, select, update

from app.api.v1.auth import account_attempts, address_attempts
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.core.job_boards import DEFAULT_JOB_BOARDS
from app.models import AuthSession, JobBoard, Preference, User
from app.services.provider_service import ProviderService

PASSWORD = "Bonjour123"


@pytest.fixture(autouse=True)
def _no_attempt_yet():
    account_attempts.reset()
    address_attempts.reset()


@pytest.fixture
async def http(db_session):
    async def same_session():
        yield db_session

    app.dependency_overrides[get_db] = same_session
    transport = httpx.ASGITransport(app=app, client=("203.0.113.7", 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
def email() -> str:
    return f"jane-{uuid.uuid4().hex}@example.com"


def sign_up(http, address, **changes):
    body = {
        "email": address,
        "password": PASSWORD,
        "first_name": "Marie Claire",
        "last_name": "Du Pont",
    }
    return http.post("/auth/register", json=body | changes)


def sign_in(http, email, password=PASSWORD, **more):
    body = {"email": email, "password": password}
    return http.post("/auth/login", json=body | more)


def renew(http, tokens):
    return http.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})


def me(http, token):
    return http.get("/account/me", headers={"Authorization": f"Bearer {token}"})


def forge(secret=settings.secret_key, algorithm="HS256", **claims):
    base = {"sub": str(uuid.uuid4()), "exp": datetime.now(UTC) + timedelta(minutes=5)}
    return jwt.encode(base | claims, secret, algorithm=algorithm)


def code(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def sessions_of(db_session, email) -> int:
    count = select(func.count(AuthSession.id)).join(User).where(User.email == email)
    return (await db_session.execute(count)).scalar_one()


class TestRegister:
    async def test_creates_the_account_and_signs_it_in(self, http, db_session, email):
        response = await sign_up(http, email)
        assert response.status_code == 201
        tokens = response.json()
        assert tokens["token_type"] == "bearer"
        assert (tokens["expires_in"], tokens["refresh_expires_in"]) == (15 * 60, 30 * 86400)

        profile = (await me(http, tokens["access_token"])).json()
        assert (profile["first_name"], profile["last_name"]) == ("Marie Claire", "Du Pont")

        user = (await db_session.execute(select(User).where(User.email == email))).scalar_one()
        assert user.password.startswith("$argon2id$")
        assert user.email_verified is False
        preferences = select(func.count(Preference.id)).where(Preference.user_id == user.id)
        assert (await db_session.execute(preferences)).scalar_one() == 1
        boards = select(JobBoard.name).where(JobBoard.user_id == user.id)
        assert sorted((await db_session.execute(boards)).scalars()) == sorted(DEFAULT_JOB_BOARDS)

    async def test_the_lifetimes_are_those_of_the_tokens(self, http, email):
        tokens = (await sign_up(http, email)).json()
        for key, seconds in (("access_token", 15 * 60), ("refresh_token", 30 * 86400)):
            claims = jwt.decode(tokens[key], options={"verify_signature": False})
            assert claims["exp"] - claims["iat"] == seconds

    async def test_a_known_email_is_refused_whatever_its_case(self, http, email):
        await sign_up(http, email)
        assert code(await sign_up(http, email.upper())) == (409, "DUPLICATE_ENTITY")

    async def test_an_account_without_password_cannot_be_taken_over(self, http, db_session, email):
        """Those made by the former exchange, or by Google later on."""
        db_session.add(User(email=email, auth_provider="email"))
        await db_session.flush()
        assert code(await sign_up(http, email)) == (409, "DUPLICATE_ENTITY")
        assert code(await sign_in(http, email)) == (401, "INVALID_CREDENTIALS")

    @pytest.mark.parametrize("password", ["Court1", "sansmajuscule1", "SansChiffre", "A1" * 65])
    async def test_a_weak_or_endless_password_is_refused(self, http, email, password):
        response = await sign_up(http, email, password=password)
        assert code(response) == (422, "VALIDATION_ERROR")
        assert password not in response.text

    @pytest.mark.parametrize(
        "changes",
        [
            {"email": "nope"},
            {"email": None},
            {"first_name": " "},
            {"last_name": "x" * 51},
            {"professional_title": "x" * 201},
        ],
    )
    async def test_other_bad_fields_are_refused(self, http, email, changes):
        assert code(await sign_up(http, email, **changes)) == (422, "VALIDATION_ERROR")

    @pytest.mark.parametrize(
        ("typed", "saved"),
        [("  Développeuse Full Stack ", "Développeuse Full Stack"), ("  ", None), (None, None)],
    )
    async def test_the_professional_title_is_optional(self, http, email, typed, saved):
        tokens = (await sign_up(http, email, professional_title=typed)).json()
        profile = (await me(http, tokens["access_token"])).json()
        assert profile["professional_title"] == saved

    async def test_nobody_verifies_their_own_email(self, http, db_session, email):
        await sign_up(http, email, email_verified=True, auth_provider="google")
        user = (await db_session.execute(select(User).where(User.email == email))).scalar_one()
        assert (user.email_verified, user.auth_provider) == (False, "email")


class TestLogin:
    async def test_opens_a_session_of_its_own(self, http, db_session, email):
        await sign_up(http, email)
        response = await sign_in(http, f"  {email.upper()} ")
        assert response.status_code == 200
        assert (await me(http, response.json()["access_token"])).json()["email"] == email
        assert await sessions_of(db_session, email) == 2

    async def test_a_wrong_password_and_an_unknown_email_look_the_same(self, http, email):
        await sign_up(http, email)
        wrong = await sign_in(http, email, "Mauvais123")
        unknown = await sign_in(http, f"x{email}")
        assert code(wrong) == code(unknown) == (401, "INVALID_CREDENTIALS")
        assert wrong.json()["error"] == unknown.json()["error"]

    @pytest.mark.parametrize("provider", ["google", "linkedin", "anything"])
    async def test_announcing_another_provider_changes_nothing(self, http, email, provider):
        """The former route skipped the password then."""
        await sign_up(http, email)
        response = await sign_in(
            http, email, "Mauvais123", auth_provider=provider, auth_provider_id="1"
        )
        assert code(response) == (401, "INVALID_CREDENTIALS")

    async def test_the_spaces_of_a_password_count(self, http, email):
        await sign_up(http, email, password=f" {PASSWORD} ")
        assert (await sign_in(http, email, PASSWORD)).status_code == 401
        assert (await sign_in(http, email, f" {PASSWORD} ")).status_code == 200

    async def test_a_disabled_account_is_refused(self, http, db_session, email):
        tokens = (await sign_up(http, email)).json()
        await db_session.execute(update(User).where(User.email == email).values(is_active=False))
        db_session.expire_all()
        assert code(await sign_in(http, email)) == (401, "INVALID_CREDENTIALS")
        assert code(await renew(http, tokens)) == (401, "INVALID_TOKEN")


class TestAttempts:
    async def test_the_sixth_failure_has_to_wait(self, http, email):
        await sign_up(http, email)
        for _ in range(5):
            assert (await sign_in(http, email, "Mauvais123")).status_code == 401
        # Even with the right password.
        blocked = await sign_in(http, email)
        assert code(blocked) == (429, "RATE_LIMIT_EXCEEDED")
        assert 0 < blocked.json()["error"]["context"]["retry_after"] <= 15 * 60

    async def test_an_unknown_email_is_limited_the_same_way(self, http, email):
        statuses = [(await sign_in(http, email)).status_code for _ in range(6)]
        assert statuses == [401] * 5 + [429]

    async def test_a_success_starts_the_count_again(self, http, email):
        await sign_up(http, email)
        for _ in range(2):
            for _ in range(4):
                await sign_in(http, email, "Mauvais123")
            assert (await sign_in(http, email)).status_code == 200

    async def test_one_address_cannot_try_many_accounts(self, http):
        statuses = [(await sign_in(http, f"{n}@example.com")).status_code for n in range(51)]
        assert statuses == [401] * 50 + [429]


class TestRenewal:
    async def test_gives_a_new_pair_for_the_same_session(self, http, db_session, email):
        first = (await sign_up(http, email)).json()
        second = (await renew(http, first)).json()
        assert second["refresh_token"] != first["refresh_token"]
        assert (await me(http, second["access_token"])).status_code == 200
        assert (await renew(http, second)).status_code == 200
        assert await sessions_of(db_session, email) == 1

    async def test_a_reused_token_closes_its_session_only(self, http, db_session, email):
        first = (await sign_up(http, email)).json()
        phone = (await sign_in(http, email)).json()
        second = (await renew(http, first)).json()

        assert code(await renew(http, first)) == (401, "INVALID_TOKEN")
        assert code(await renew(http, second)) == (401, "INVALID_TOKEN")
        assert await sessions_of(db_session, email) == 1
        assert (await renew(http, phone)).status_code == 200

    async def test_the_token_itself_is_not_in_the_database(self, http, db_session, email):
        tokens = (await sign_up(http, email)).json()
        stored = (await db_session.execute(
            select(AuthSession.refresh_token_hash).join(User).where(User.email == email)
        )).scalar_one()
        assert len(stored) == 64
        assert stored not in tokens["refresh_token"]

    async def test_bad_tokens_are_refused_and_close_nothing(self, http, db_session, email):
        tokens = (await sign_up(http, email)).json()
        claims = jwt.decode(tokens["refresh_token"], options={"verify_signature": False})
        past = datetime.now(UTC) - timedelta(seconds=1)
        refused = {
            "garbage": "INVALID_TOKEN",
            tokens["access_token"]: "INVALID_TOKEN",
            forge("another-secret-of-32-characters-at-least", **claims): "INVALID_TOKEN",
            jwt.encode(claims, None, algorithm="none"): "INVALID_TOKEN",
            forge(**claims | {"exp": past}): "TOKEN_EXPIRED",
            forge(**claims | {"sid": str(uuid.uuid4())}): "INVALID_TOKEN",
        }
        for token, expected in refused.items():
            assert code(await renew(http, {"refresh_token": token})) == (401, expected)
        assert (await renew(http, tokens)).status_code == 200


class TestLogout:
    async def test_signs_one_device_out(self, http, db_session, email):
        web = (await sign_up(http, email)).json()
        phone = (await sign_in(http, email)).json()

        for _ in range(2):  # Twice is fine.
            response = await http.post("/auth/logout", json={"refresh_token": web["refresh_token"]})
            assert response.status_code == 204
        assert code(await renew(http, web)) == (401, "INVALID_TOKEN")
        assert (await renew(http, phone)).status_code == 200

    async def test_signs_every_device_out(self, http, db_session, email):
        web = (await sign_up(http, email)).json()
        phone = (await sign_in(http, email)).json()
        other = f"other-{email}"
        await sign_up(http, other)

        headers = {"Authorization": f"Bearer {web['access_token']}"}
        assert (await http.post("/auth/logout-all", headers=headers)).status_code == 204
        for tokens in (web, phone):
            assert code(await renew(http, tokens)) == (401, "INVALID_TOKEN")
        assert await sessions_of(db_session, other) == 1

    async def test_all_devices_need_a_token(self, http):
        assert code(await http.post("/auth/logout-all")) == (401, "UNAUTHORIZED")


class TestAccessToken:
    async def test_bad_tokens_do_not_open_the_api(self, http, email):
        tokens = (await sign_up(http, email)).json()
        past = datetime.now(UTC) - timedelta(seconds=1)
        refused = {
            "garbage": "INVALID_TOKEN",
            tokens["refresh_token"]: "INVALID_TOKEN",
            forge("another-secret-of-32-characters-at-least", type="access"): "INVALID_TOKEN",
            forge(type="access", exp=past): "TOKEN_EXPIRED",
            forge(type="access", sub="None"): "INVALID_TOKEN",
            forge(): "INVALID_TOKEN",
        }
        for token, expected in refused.items():
            assert code(await me(http, token)) == (401, expected)

    async def test_a_removed_account_signs_its_other_devices_out(
        self, http, db_session, email, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
        web = (await sign_up(http, email)).json()
        phone = (await sign_in(http, email)).json()
        headers = {"Authorization": f"Bearer {web['access_token']}"}
        removal = await http.post("/account/remove", json={"confirm": True}, headers=headers)
        assert removal.status_code == 200

        db_session.expire_all()
        assert code(await me(http, phone["access_token"])) == (401, "INVALID_TOKEN")
        assert code(await renew(http, phone)) == (401, "INVALID_TOKEN")
        late = {"Authorization": f"Bearer {phone['access_token']}"}
        assert code(await http.get("/preferences/profile", headers=late)) == (404, "NOT_FOUND")

    async def test_a_token_of_the_former_exchange_is_refused(self, http, test_user):
        """It was signed with the same key and may not have expired: its type gives it away."""
        now = datetime.now(UTC)
        claims = {"sub": str(test_user.id), "type": "api_token", "iat": now, "exp": now + timedelta(days=30)}
        former = jwt.encode(claims, settings.secret_key, algorithm=settings.algorithm)
        assert code(await me(http, former)) == (401, "INVALID_TOKEN")

    async def test_the_former_exchange_is_gone(self, http):
        response = await http.post("/auth/token", json={"encrypted_key": "a", "iv": "b", "encrypted_data": "c"})
        assert response.status_code == 404


async def test_two_renewals_at_once_never_both_succeed():
    """On real connections: the row lock is what makes the second one wait."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.core.exceptions import InvalidTokenError
    from app.services.session_service import SessionService

    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    user = User(email=f"race-{uuid.uuid4().hex}@example.com", auth_provider="email")
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            db.add(user)
            await db.flush()
            tokens = await SessionService(db).open(user)

        async def attempt():
            async with AsyncSession(engine, expire_on_commit=False) as db:
                return await SessionService(db).renew(tokens.refresh_token)

        results = await asyncio.gather(*(attempt() for _ in range(5)), return_exceptions=True)
        refused = [result for result in results if isinstance(result, InvalidTokenError)]
        assert len(refused) == 4
    finally:
        async with AsyncSession(engine) as db:
            await db.delete(await db.get(User, user.id))
            await db.commit()
        await engine.dispose()


def test_saved_ai_keys_stay_readable():
    """SECRET_KEY signs the tokens and encrypts these keys: neither may change it."""
    import base64
    import hashlib

    from cryptography.fernet import Fernet

    key = base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest())
    assert ProviderService.decrypt_api_key(Fernet(key).encrypt(b"sk-one").decode()) == "sk-one"
