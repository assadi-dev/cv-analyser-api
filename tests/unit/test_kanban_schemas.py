"""
Unit tests for the Kanban move schemas.

Covers the request/response contract of PATCH /candidatures/{id}/move:
strict validation on the way in, permissive `str` on the way out.
"""

import uuid

import pytest
from pydantic import ValidationError

from app.schemas.candidature import CandidatureMove, CandidatureMoveResponse


class TestCandidatureMove:
    """Tests for the move request schema."""

    def test_status_only_is_valid(self):
        """Both neighbours are optional — an empty column has neither."""
        move = CandidatureMove(status="interview")
        assert move.status == "interview"
        assert move.before_id is None
        assert move.after_id is None

    def test_accepts_both_neighbours(self):
        before, after = uuid.uuid4(), uuid.uuid4()
        move = CandidatureMove(status="sent", before_id=before, after_id=after)
        assert move.before_id == before
        assert move.after_id == after

    def test_status_is_required(self):
        with pytest.raises(ValidationError):
            CandidatureMove(before_id=uuid.uuid4())

    def test_rejects_unknown_status(self):
        """The board may only drop onto one of the five known columns."""
        with pytest.raises(ValidationError):
            CandidatureMove(status="archived")

    def test_rejects_malformed_uuid(self):
        with pytest.raises(ValidationError):
            CandidatureMove(status="sent", after_id="not-a-uuid")

    def test_coerces_uuid_string(self):
        """The BFF forwards JSON, so ids arrive as strings."""
        raw = str(uuid.uuid4())
        move = CandidatureMove(status="sent", after_id=raw)
        assert move.after_id == uuid.UUID(raw)

    @pytest.mark.parametrize(
        "status", ["to_send", "sent", "interview", "rejected", "accepted"]
    )
    def test_accepts_every_board_column(self, status):
        assert CandidatureMove(status=status).status == status


class TestCandidatureMoveResponse:
    """Tests for the move response schema."""

    def test_carries_applied_placement(self):
        res = CandidatureMoveResponse(status="interview", position=2)
        assert res.status == "interview"
        assert res.position == 2

    def test_default_message(self):
        """The board does not build this string — the contract fixes it."""
        res = CandidatureMoveResponse(status="sent", position=0)
        assert res.message == "candidature position has been updated"

    def test_serialises_all_three_fields(self):
        res = CandidatureMoveResponse(status="sent", position=3)
        assert res.model_dump() == {
            "message": "candidature position has been updated",
            "status": "sent",
            "position": 3,
        }

    def test_status_is_a_plain_string(self):
        """
        Permissive on the way out, matching CandidatureResponse and
        CandidatureSummary. A column added later must not break existing
        clients reading this field.
        """
        res = CandidatureMoveResponse(status="whatever_comes_later", position=0)
        assert res.status == "whatever_comes_later"

    def test_position_must_be_an_int(self):
        with pytest.raises(ValidationError):
            CandidatureMoveResponse(status="sent", position="second")
