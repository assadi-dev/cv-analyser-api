"""The limit of attempts counts the visitors of the web app one by one."""

import httpx
import pytest
from pydantic import ValidationError

from app.api.v1.auth import account_attempts, address_attempts
from app.core.config import Settings, settings
from app.core.database import get_db
from app.main import app

KEY = "k" * 32
WEB_SERVER = "198.51.100.1"


@pytest.fixture(autouse=True)
def _start(monkeypatch):
    monkeypatch.setattr(settings, "web_server_key", KEY)
    account_attempts.reset()
    address_attempts.reset()


@pytest.fixture
async def http(db_session):
    async def same_session():
        yield db_session

    app.dependency_overrides[get_db] = same_session
    transport = httpx.ASGITransport(app=app, client=(WEB_SERVER, 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        yield client
    app.dependency_overrides.clear()


async def statuses(http, visitors, key=KEY):
    """One wrong password per visitor, all on the same account."""
    answers = []
    for visitor in visitors:
        headers = {"X-Visitor-Address": visitor}
        if key is not None:
            headers["X-Web-Key"] = key
        body = {"email": "camille@example.com", "password": "Mauvais123"}
        answers.append((await http.post("/auth/login", json=body, headers=headers)).status_code)
    return answers


async def test_a_blocked_visitor_does_not_block_the_others(http):
    assert await statuses(http, ["203.0.113.7"] * 6) == [401] * 5 + [429]
    assert await statuses(http, ["203.0.113.8"]) == [401]


@pytest.mark.parametrize("key", [None, "", "x" * 32, KEY[:-1], "é" * 32])
async def test_nobody_else_can_pretend_to_be_many_visitors(http, key):
    visitors = [f"203.0.113.{n}" for n in range(6)]
    headers_key = key.encode("latin-1") if key and not key.isascii() else key
    assert await statuses(http, visitors, headers_key) == [401] * 5 + [429]


async def test_an_empty_key_on_both_sides_proves_nothing(http, monkeypatch):
    monkeypatch.setattr(settings, "web_server_key", "")
    assert await statuses(http, [f"203.0.113.{n}" for n in range(6)], "") == [401] * 5 + [429]


async def test_the_web_server_itself_is_counted_without_a_visitor(http):
    assert await statuses(http, [""] * 6) == [401] * 5 + [429]


def test_a_short_key_is_refused_at_startup():
    with pytest.raises(ValidationError, match="web_server_key"):
        Settings(web_server_key="court")
