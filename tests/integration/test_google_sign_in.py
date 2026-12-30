"""
Signing in with Google, through real requests.

A key made here stands for Google's: nothing leaves the machine.
"""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import delete, func, select, update

from app.core.config import settings
from app.core.job_boards import DEFAULT_JOB_BOARDS
from app.models import AuthSession, JobBoard, Preference, User
from app.services import google_service
from tests.integration.test_accounts import (  # noqa: F401
    _no_attempt_yet,
    code,
    email,
    http,
    me,
    renew,
    sessions_of,
    sign_in,
    sign_up,
)

WEB, IPHONE = "web.apps.googleusercontent.com", "iphone.apps.googleusercontent.com"
GOOGLE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Keys(jwt.PyJWKClient):
    """Google's published keys, without the network."""

    fetches = 0
    is_down = False

    def fetch_data(self):
        self.fetches += 1
        if self.is_down:
            raise jwt.PyJWKClientConnectionError("down")
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(GOOGLE_KEY.public_key()))
        return {"keys": [public | {"kid": "one", "use": "sig", "alg": "RS256"}]}


@pytest.fixture(autouse=True)
def google(monkeypatch):
    keys = Keys("https://google.invalid/keys", cooldown_duration=0)
    monkeypatch.setattr(google_service, "_google_keys", keys)
    monkeypatch.setattr(settings, "google_client_id", f"{WEB}, {IPHONE}")
    return keys


@pytest.fixture
def gmail() -> str:
    return f"jane-{uuid.uuid4().hex}@gmail.com"


def claims_of(address, **changes) -> dict:
    now = datetime.now(UTC)
    claims = {
        "iss": "https://accounts.google.com",
        "aud": WEB,
        "sub": f"g-{address}",
        "email": address,
        "email_verified": True,
        "given_name": "Jane",
        "family_name": "Doe",
        "picture": "https://lh3.googleusercontent.com/a/1",
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    return {key: value for key, value in (claims | changes).items() if value is not None}


def proof(address, key=GOOGLE_KEY, algorithm="RS256", kid="one", **changes) -> str:
    claims = claims_of(address, **changes)
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})


def with_google(http, token):  # noqa: F811
    return http.post("/auth/google", json={"id_token": token})


async def user_of(db_session, address) -> User | None:
    query = select(User).where(User.email == address).execution_options(populate_existing=True)
    return (await db_session.execute(query)).scalar_one_or_none()


class TestFirstTime:
    async def test_creates_the_account_and_opens_the_same_session_as_a_password(
        self, http, db_session, gmail  # noqa: F811
    ):
        response = await with_google(http, proof(gmail))
        assert response.status_code == 200
        tokens = response.json()
        assert (tokens["token_type"], tokens["expires_in"]) == ("bearer", 15 * 60)
        assert (await renew(http, tokens)).status_code == 200

        profile = (await me(http, tokens["access_token"])).json()
        assert (profile["email"], profile["first_name"], profile["last_name"]) == (
            gmail, "Jane", "Doe",
        )
        user = await user_of(db_session, gmail)
        assert (user.auth_provider, user.email_verified, user.password) == ("google", True, None)
        boards = select(func.count(JobBoard.id)).where(JobBoard.user_id == user.id)
        assert (await db_session.execute(boards)).scalar_one() == len(DEFAULT_JOB_BOARDS)
        preferences = select(func.count(Preference.id)).where(Preference.user_id == user.id)
        assert (await db_session.execute(preferences)).scalar_one() == 1

    async def test_a_name_is_not_needed(self, http, db_session, gmail):  # noqa: F811
        token = proof(gmail, given_name=None, family_name="x" * 80, picture=None)
        assert (await with_google(http, token)).status_code == 200
        user = await user_of(db_session, gmail)
        assert (user.first_name, user.last_name, user.avatar_url) == (None, "x" * 50, None)

    async def test_no_password_opens_it_and_nobody_can_sign_up_over_it(
        self, http, gmail  # noqa: F811
    ):
        await with_google(http, proof(gmail))
        assert code(await sign_in(http, gmail)) == (401, "INVALID_CREDENTIALS")
        assert code(await sign_up(http, gmail)) == (409, "DUPLICATE_ENTITY")


class TestProof:
    @pytest.mark.parametrize("client_id", [WEB, IPHONE])
    async def test_each_of_our_apps_is_accepted(self, http, gmail, client_id):  # noqa: F811
        assert (await with_google(http, proof(gmail, aud=client_id))).status_code == 200

    @pytest.mark.parametrize(
        "changes", [{"iss": "accounts.google.com"}, {"email_verified": "true"}]
    )
    async def test_both_ways_google_writes_it_are_accepted(
        self, http, gmail, changes  # noqa: F811
    ):
        assert (await with_google(http, proof(gmail, **changes))).status_code == 200

    @pytest.mark.parametrize(
        "changes",
        [
            {"key": OTHER_KEY},
            {"kid": "unknown"},
            {"key": "a-secret-of-at-least-32-characters-long", "algorithm": "HS256"},
            {"key": None, "algorithm": "none"},
            {"aud": "another-app.apps.googleusercontent.com"},
            {"aud": None},
            {"iss": "https://accounts.google.com.evil.example"},
            {"iss": None},
            {"sub": None},
            {"exp": None},
            {"email_verified": False},
            {"email_verified": "false"},
            {"email_verified": None},
            {"email": None},
        ],
        ids=str,
    )
    async def test_anything_else_is_refused(
        self, http, db_session, gmail, changes  # noqa: F811
    ):
        assert code(await with_google(http, proof(gmail, **changes))) == (401, "INVALID_TOKEN")
        assert await user_of(db_session, gmail) is None

    async def test_an_expired_one_is_refused(self, http, db_session, gmail):  # noqa: F811
        past = datetime.now(UTC) - timedelta(minutes=1)
        assert code(await with_google(http, proof(gmail, exp=past))) == (401, "TOKEN_EXPIRED")
        assert await user_of(db_session, gmail) is None

    async def test_one_whose_content_was_changed_is_refused(self, http, gmail):  # noqa: F811
        header, _, signature = proof(gmail).split(".")
        _, forged, _ = proof("victim@gmail.com").split(".")
        response = await with_google(http, f"{header}.{forged}.{signature}")
        assert code(response) == (401, "INVALID_TOKEN")

    @pytest.mark.parametrize("token", ["", "garbage", "a.b.c"])
    async def test_garbage_is_refused(self, http, token):  # noqa: F811
        assert code(await with_google(http, token)) == (401, "INVALID_TOKEN")

    async def test_our_own_tokens_are_not_a_proof(self, http, email):  # noqa: F811
        tokens = (await sign_up(http, email)).json()
        for token in (tokens["access_token"], tokens["refresh_token"]):
            assert code(await with_google(http, token)) == (401, "INVALID_TOKEN")

    async def test_without_client_id_google_is_off(
        self, http, gmail, monkeypatch  # noqa: F811
    ):
        monkeypatch.setattr(settings, "google_client_id", " , ")
        assert code(await with_google(http, proof(gmail))) == (502, "AUTH_SERVICE_ERROR")

    async def test_google_out_of_reach_is_not_the_users_fault(
        self, http, gmail, google  # noqa: F811
    ):
        google.is_down = True
        assert code(await with_google(http, proof(gmail))) == (502, "AUTH_SERVICE_ERROR")

    async def test_the_keys_are_not_fetched_every_time(self, http, gmail, google):  # noqa: F811
        for _ in range(3):
            await with_google(http, proof(gmail))
        assert google.fetches == 1

    async def test_failures_are_limited(self, http, gmail):  # noqa: F811
        assert (await with_google(http, proof(gmail))).status_code == 200
        statuses = [(await with_google(http, "garbage")).status_code for _ in range(51)]
        assert statuses == [401] * 50 + [429]


class TestKnownAccount:
    async def test_is_found_by_its_google_id_when_the_email_changed(
        self, http, db_session, gmail  # noqa: F811
    ):
        await with_google(http, proof(gmail))
        # The new address even belongs to somebody else here.
        await sign_up(http, f"new-{gmail}")
        response = await with_google(http, proof(f"new-{gmail}", sub=f"g-{gmail}"))
        assert (await me(http, response.json()["access_token"])).json()["email"] == gmail
        assert await sessions_of(db_session, gmail) == 2

    async def test_a_password_account_never_verified_is_not_linked(
        self, http, db_session, gmail  # noqa: F811
    ):
        """Whoever signed up with this address would keep their password on it."""
        await sign_up(http, gmail)
        assert code(await with_google(http, proof(gmail))) == (409, "GOOGLE_ACCOUNT_NOT_LINKED")
        user = await user_of(db_session, gmail)
        assert (user.auth_provider_id, user.email_verified) == (None, False)
        assert await sessions_of(db_session, gmail) == 1

    async def test_a_verified_one_is_linked_and_keeps_its_password(
        self, http, db_session, gmail  # noqa: F811
    ):
        await sign_up(http, gmail)
        await db_session.execute(
            update(User).where(User.email == gmail).values(email_verified=True)
        )
        assert (await with_google(http, proof(gmail.upper()))).status_code == 200
        user = await user_of(db_session, gmail)
        assert (user.auth_provider_id, user.auth_provider) == (f"g-{gmail.upper()}", "email")
        assert (await sign_in(http, gmail)).status_code == 200

    async def test_one_without_password_is_linked(self, http, db_session, gmail):  # noqa: F811
        """Those of the former exchange: nobody else can sign in to them."""
        former = User(email=gmail, auth_provider="email", first_name="Marie")
        db_session.add(former)
        await db_session.flush()
        db_session.add(Preference(user_id=former.id))
        await db_session.flush()
        assert (await with_google(http, proof(gmail))).status_code == 200
        user = await user_of(db_session, gmail)
        assert (user.id, user.first_name, user.auth_provider) == (former.id, "Marie", "google")

    @pytest.mark.parametrize("password", [True, False])
    async def test_an_address_google_does_not_run_is_not_enough(
        self, http, db_session, email, password  # noqa: F811
    ):
        """Google checked it once, but it may belong to someone else by now."""
        if password:
            await sign_up(http, email)
            await db_session.execute(
                update(User).where(User.email == email).values(email_verified=True)
            )
        else:
            db_session.add(User(email=email, auth_provider="email"))
            await db_session.flush()
        assert code(await with_google(http, proof(email))) == (409, "GOOGLE_ACCOUNT_NOT_LINKED")
        # The addresses of an organisation are run by Google.
        assert (await with_google(http, proof(email, hd="example.com"))).status_code == 200

    async def test_an_address_given_to_someone_else_does_not_open_the_former_account(
        self, http, gmail  # noqa: F811
    ):
        await with_google(http, proof(gmail))
        response = await with_google(http, proof(gmail, sub="someone-else"))
        assert code(response) == (409, "GOOGLE_ACCOUNT_NOT_LINKED")

    @pytest.mark.parametrize("linked", [True, False])
    async def test_a_disabled_one_is_refused(
        self, http, db_session, gmail, linked  # noqa: F811
    ):
        db_session.add(User(
            email=gmail, auth_provider="google", is_active=False,
            auth_provider_id=f"g-{gmail}" if linked else None,
        ))
        await db_session.flush()
        assert code(await with_google(http, proof(gmail))) == (401, "INVALID_CREDENTIALS")
        assert await sessions_of(db_session, gmail) == 0


async def test_a_double_tap_creates_one_account(gmail):
    """On real connections, so that both do find that the account is missing."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.services.auth_service import AuthService

    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    token = proof(gmail)

    async def attempt():
        async with AsyncSession(engine, expire_on_commit=False) as db:
            return await AuthService(db).login_with_google(token)

    try:
        results = await asyncio.gather(*(attempt() for _ in range(5)))
        assert len({tokens.refresh_token for tokens in results}) == 5
        async with AsyncSession(engine) as db:
            users = (await db.execute(select(User.id).where(User.email == gmail))).scalars().all()
            opened = select(func.count(AuthSession.id)).where(AuthSession.user_id.in_(users))
            assert (len(users), (await db.execute(opened)).scalar_one()) == (1, 5)
    finally:
        async with AsyncSession(engine) as db:
            users = select(User.id).where(User.email == gmail)
            await db.execute(delete(Preference).where(Preference.user_id.in_(users)))
            await db.execute(delete(User).where(User.email == gmail))
            await db.commit()
        await engine.dispose()
