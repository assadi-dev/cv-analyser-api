"""
Unit tests for the security module.

Tests JWT token creation, decoding, and error cases.
"""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt
import pytest

from app.core.exceptions import ExpiredTokenError, InvalidTokenError
from app.core.security import create_access_token, decode_access_token


class TestCreateAccessToken:
    """Tests for access token creation."""

    def test_returns_string(self):
        user_id = str(uuid.uuid4())
        token = create_access_token(uuid.UUID(user_id), uuid.uuid4())
        assert isinstance(token, str)
        assert len(token) > 0

    def test_token_is_valid_jwt(self):
        from app.core.config import settings
        user_id = str(uuid.uuid4())
        token = create_access_token(uuid.UUID(user_id), uuid.uuid4())
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert payload["sub"] == user_id

    def test_token_has_correct_type(self):
        from app.core.config import settings
        token = create_access_token(uuid.uuid4(), uuid.uuid4())
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert payload["type"] == "access"

    def test_token_has_expiry(self):
        from app.core.config import settings
        token = create_access_token(uuid.uuid4(), uuid.uuid4())
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        assert "exp" in payload
        assert "iat" in payload

    def test_different_users_get_different_tokens(self):
        token1 = create_access_token(uuid.uuid4(), uuid.uuid4())
        token2 = create_access_token(uuid.uuid4(), uuid.uuid4())
        assert token1 != token2


class TestDecodeAccessToken:
    """Tests for access token decoding and validation."""

    def test_valid_token_returns_user_id(self):
        user_id = str(uuid.uuid4())
        token = create_access_token(uuid.UUID(user_id), uuid.uuid4())
        decoded_id = decode_access_token(token)
        assert decoded_id == user_id

    def test_invalid_signature_raises_error(self):
        from app.core.config import settings
        user_id = str(uuid.uuid4())
        payload = {
            "sub": user_id,
            "type": "access",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
        }
        # Sign with wrong key
        bad_token = jwt.encode(payload, "wrong-secret-key-of-32-characters-at-least", algorithm=settings.algorithm)
        with pytest.raises(InvalidTokenError):
            decode_access_token(bad_token)

    def test_expired_token_raises_expired_error(self):
        from app.core.config import settings
        payload = {
            "sub": str(uuid.uuid4()),
            "type": "access",
            "iat": datetime.now(timezone.utc) - timedelta(days=2),
            "exp": datetime.now(timezone.utc) - timedelta(days=1),  # already expired
        }
        expired_token = jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)
        with pytest.raises(ExpiredTokenError):
            decode_access_token(expired_token)

    def test_wrong_token_type_raises_error(self):
        from app.core.config import settings
        payload = {
            "sub": str(uuid.uuid4()),
            "type": "session_token",  # Wrong type
            "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
        }
        token = jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)
        with pytest.raises(InvalidTokenError):
            decode_access_token(token)

    def test_missing_sub_raises_error(self):
        from app.core.config import settings
        payload = {
            "type": "access",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
        }
        token = jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)
        with pytest.raises(InvalidTokenError):
            decode_access_token(token)

    def test_malformed_token_raises_error(self):
        with pytest.raises(InvalidTokenError):
            decode_access_token("not.a.valid.jwt.token")

    def test_empty_token_raises_error(self):
        with pytest.raises(InvalidTokenError):
            decode_access_token("")
