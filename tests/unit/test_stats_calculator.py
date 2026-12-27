"""Unit tests for the dashboard calculations."""

import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as Row
from zoneinfo import ZoneInfo

import pytest

from app.services.stats_calculator import compute_application_stats, compute_score_stats, read_progress

PARIS = ZoneInfo("Europe/Paris")
# A Sunday evening.
NOW = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)


def at(month: int, day: int, hour: int = 12) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=timezone.utc)


def events(*steps: tuple[str, datetime]) -> list[Row]:
    return [Row(status=status, occurred_at=when) for status, when in steps]


def application(status="sent", sent=None, **fields) -> tuple[Row, list[Row]]:
    row = Row(
        id=uuid.uuid4(), status=status, created_at=sent or at(12, 1), company_city=None,
        company_region=None, source_platform=None, contract_type="CDI",
    )
    vars(row).update(fields)
    history = [Row(candidature_id=row.id, status="sent", occurred_at=sent)] if sent else []
    return row, history


def stats(*pairs, now=NOW, zone=PARIS):
    return compute_application_stats(
        [row for row, _ in pairs], [e for _, history in pairs for e in history], now=now, zone=zone
    )


class TestProgress:
    def test_not_sent_yet(self):
        assert read_progress("to_send", events(("to_send", at(12, 1))), at(12, 1)).sent_at is None

    def test_sent_when_it_left_the_first_column(self):
        history = events(("to_send", at(12, 1)), ("sent", at(12, 5)), ("interview", at(12, 9)))
        progress = read_progress("interview", history, at(12, 1))
        assert progress.sent_at == at(12, 5)
        assert progress.had_interview

    def test_a_refusal_keeps_the_interview_it_had(self):
        with_one = events(("sent", at(12, 1)), ("interview", at(12, 5)), ("rejected", at(12, 9)))
        assert read_progress("rejected", with_one, at(12, 1)).had_interview
        assert not read_progress("rejected", events(("sent", at(12, 1)), ("rejected", at(12, 9))), at(12, 1)).had_interview

    def test_a_card_dropped_on_the_wrong_column_does_not_count(self):
        back = events(("sent", at(12, 1)), ("interview", at(12, 5)), ("sent", at(12, 5, 13)))
        assert not read_progress("sent", back, at(12, 1)).had_interview

    def test_an_interview_undone_does_not_come_back_with_the_refusal(self):
        undone = events(
            ("sent", at(12, 1)), ("interview", at(12, 5)), ("sent", at(12, 5, 13)), ("rejected", at(12, 9))
        )
        progress = read_progress("rejected", undone, at(12, 1))
        assert not progress.had_interview
        assert progress.sent_at == at(12, 1)

    def test_an_answer_undone_keeps_the_interview(self):
        undone = events(
            ("sent", at(12, 1)), ("interview", at(12, 5)), ("accepted", at(12, 8)), ("interview", at(12, 8, 13)),
            ("rejected", at(12, 9)),
        )
        assert read_progress("rejected", undone, at(12, 1)).had_interview

    def test_only_the_last_sending_counts(self):
        again = events(("sent", at(12, 1)), ("to_send", at(12, 2)), ("sent", at(12, 9)))
        assert read_progress("sent", again, at(12, 1)).sent_at == at(12, 9)

    def test_without_history_the_creation_stands_in(self):
        assert read_progress("sent", [], at(12, 3)).sent_at == at(12, 3)


class TestApplications:
    def test_nobody(self):
        result = stats()
        assert (result.total, result.sent, result.interviews) == (0, 0, 0)
        assert len(result.weekly) == 8 and len(result.monthly) == 3
        assert [i.label for i in result.contracts.items] == ["CDI", "CDD", "Freelance", "Stage", "Alternance"]

    def test_the_steps(self):
        result = stats(
            application("to_send"), application("sent", at(12, 1)), application("interview", at(12, 1)),
            application("accepted", at(12, 1)), application("rejected", at(12, 1)),
        )
        assert (result.total, result.sent, result.interviews, result.accepted) == (5, 4, 2, 1)
        assert (result.waiting, result.rejected) == (1, 1)

    def test_weeks_start_on_monday(self):
        result = stats(application(sent=at(12, 21)), application(sent=at(12, 27)), application(sent=at(12, 20)))
        assert [(w.start, w.count) for w in result.weekly[-2:]] == [(date(2026, 12, 14), 1), (date(2026, 12, 21), 2)]
        assert result.weekly[0].start == date(2026, 11, 2)
        assert [(m.start, m.count) for m in result.monthly] == [
            (date(2026, 10, 1), 0), (date(2026, 11, 1), 0), (date(2026, 12, 1), 3)]

    def test_in_the_users_time_zone(self):
        """Sunday 23:30 UTC is already Monday in Paris."""
        late = application(sent=datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc))
        assert stats(late).weekly[-1].count == 1
        assert stats(late, zone=ZoneInfo("America/New_York")).weekly[-2].count == 1

    def test_months_go_back_over_the_new_year(self):
        result = stats(now=datetime(2027, 1, 31, 12, tzinfo=timezone.utc))
        assert [m.start for m in result.monthly] == [date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1)]

    def test_distribution_merges_spellings_and_counts_the_unknown(self):
        result = stats(*(application(company_city=city) for city in ("Nantes", "nantes ", "Nantes", "Paris", None, " ")))
        assert [(i.label, i.count) for i in result.locations.items] == [("Nantes", 3), ("Paris", 1)]
        assert result.locations.unknown == 2

    def test_the_region_stands_in_for_a_missing_city(self):
        assert stats(application(company_region="Bretagne")).locations.items[0].label == "Bretagne"


def analysis(score: int, day: int = 1, offer: str | None = None, company: str | None = None) -> Row:
    return Row(
        id=uuid.uuid4(), created_at=at(11, 1) + timedelta(days=day), score_global=score, score_ats=score,
        score_competences=score, score_experience=score, offer=offer or str(uuid.uuid4()), cv="cv",
        company_name=company, job_title=None,
    )


class TestScores:
    def test_nothing_is_not_zero(self):
        result = compute_score_stats([])
        assert result.count == 0 and result.averages is None

    def test_a_copy_counts_once_and_gives_its_company(self):
        original, copy = analysis(70, 1, "offer"), analysis(70, 5, "offer", "Orée")
        result = compute_score_stats([original, copy])
        assert result.count == 1
        assert result.points[0].id == original.id
        assert result.points[0].analysed_at == original.created_at
        assert result.points[0].company_name == "Orée"

    def test_a_new_analysis_of_the_same_offer_counts(self):
        assert compute_score_stats([analysis(60, 1, "offer"), analysis(75, 2, "offer")]).count == 2

    @pytest.mark.parametrize(("size", "trend"), [(5, None), (6, (51, 54))])
    def test_trend_needs_two_distinct_ends(self, size, trend):
        result = compute_score_stats([analysis(50 + i, i) for i in range(size)])
        assert (result.trend and (result.trend.first, result.trend.recent)) == trend

    def test_the_mean_covers_everything_the_curve_only_the_latest(self):
        result = compute_score_stats([analysis(40 + i, i) for i in range(20)])
        assert result.count == 20 and result.averages.score_global == 50
        assert [p.score_global for p in result.points] == list(range(48, 60))
