"""Shared by the integration tests."""

import pytest

from app.api.v1 import auth


@pytest.fixture(autouse=True)
def _no_verification_link(monkeypatch):
    """
    Signing up sends a link from a background task, which opens a session of its
    own: it would not see the account of the test. test_email_verification.py
    puts it back.
    """

    async def nothing(user_id):
        return None

    monkeypatch.setattr(auth, "send_verification_link", nothing)
