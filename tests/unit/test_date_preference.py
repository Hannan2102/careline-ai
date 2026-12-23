"""Reading when a caller would like to come in (agents/date_preference.py).

Pinned to Wednesday 23 December 2026, two days before Christmas, so the
holiday and year-boundary cases are the real ones.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest

from app.agents.date_preference import parse_date_preference
from app.agents.extraction import ExtractionContext, RuleBasedExtractor
from app.workflows.base import AwaitedInput, SlotOffer

TODAY = date(2026, 12, 23)  # a Wednesday


def read(text: str, offers_count: int = 0):  # type: ignore[no-untyped-def]
    return parse_date_preference(text, TODAY, offers_count=offers_count)


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("tomorrow", date(2026, 12, 24)),
        ("the day after tomorrow", date(2026, 12, 25)),
        ("January 12th", date(2027, 1, 12)),
        ("the 12th of January", date(2027, 1, 12)),
        ("jan 12", date(2027, 1, 12)),
        ("January twelfth", date(2027, 1, 12)),
        ("the twenty-first of January", date(2027, 1, 21)),
        ("1/12", date(2027, 1, 12)),
        ("the 28th", date(2026, 12, 28)),
        ("the 5th", date(2027, 1, 5)),
        ("Monday", date(2026, 12, 28)),
        ("this Thursday", date(2026, 12, 24)),
        ("next Tuesday", date(2026, 12, 29)),
        ("Tuesday next week", date(2026, 12, 29)),
        ("Tuesday after next", date(2027, 1, 5)),
        ("Saturday next week", date(2027, 1, 2)),
        ("Christmas Day", date(2026, 12, 25)),
    ],
)
def test_single_days(text: str, day: date) -> None:
    preference = read(text)
    assert preference is not None
    assert preference.single_day == day


@pytest.mark.parametrize(
    ("text", "earliest", "latest"),
    [
        ("next week", date(2026, 12, 28), date(2027, 1, 1)),
        ("the week after next", date(2027, 1, 4), date(2027, 1, 8)),
        ("in two weeks", date(2027, 1, 4), date(2027, 1, 8)),
        ("in a couple of weeks", date(2027, 1, 4), date(2027, 1, 8)),
        ("this week", date(2026, 12, 24), date(2026, 12, 25)),
        ("sometime in January", date(2027, 1, 1), date(2027, 1, 31)),
        ("next month", date(2027, 1, 1), date(2027, 1, 31)),
        ("early January", date(2027, 1, 1), date(2027, 1, 10)),
        ("mid January", date(2027, 1, 11), date(2027, 1, 20)),
        ("late January", date(2027, 1, 21), date(2027, 1, 31)),
        ("the end of the month", date(2026, 12, 24), date(2026, 12, 31)),
        ("the week of the 11th of January", date(2027, 1, 11), date(2027, 1, 15)),
        ("from the 5th of January to the 8th of January", date(2027, 1, 5), date(2027, 1, 8)),
        ("between January 5 and January 8", date(2027, 1, 5), date(2027, 1, 8)),
        ("Monday to Wednesday", date(2026, 12, 28), date(2026, 12, 30)),
    ],
)
def test_spans(text: str, earliest: date, latest: date) -> None:
    preference = read(text)
    assert preference is not None
    assert (preference.earliest, preference.latest) == (earliest, latest)
    assert not preference.weekdays


def test_monday_or_wednesday_is_two_days_not_three() -> None:
    preference = read("Monday or Wednesday")
    assert preference is not None
    assert preference.weekdays == (0, 2)
    assert preference.describe() == "on Monday 28 December or Wednesday 30 December"


def test_a_plural_weekday_is_every_one_of_them() -> None:
    for text in ("Tuesdays", "any Tuesday", "on a Tuesday"):
        preference = read(text)
        assert preference is not None
        assert preference.weekdays == (1,)
        assert preference.open_start and preference.open_end
        assert preference.describe() == "on Tuesdays"


def test_bounds() -> None:
    after = read("any Thursday after Christmas")
    assert after is not None
    assert after.earliest == date(2026, 12, 26)
    assert after.weekdays == (3,)
    assert after.describe() == "on Thursdays after Friday 25 December"

    before = read("before the 8th of January")
    assert before is not None
    assert (before.earliest, before.latest) == (date(2026, 12, 24), date(2027, 1, 7))
    assert before.describe() == "before Friday 8 January"

    by = read("by Friday")
    assert by is not None
    assert by.latest == date(2026, 12, 25)


@pytest.mark.parametrize(
    ("text", "not_before", "not_after", "said"),
    [
        ("in the morning", None, time(12, 0), "in the morning"),
        ("afternoon", time(12, 0), None, "in the afternoon"),
        ("after lunch", time(12, 0), None, "in the afternoon"),
        ("first thing", None, time(10, 0), "before 10:00 AM"),
        ("after 3pm", time(15, 0), None, "after 3:00 PM"),
        ("after 3", time(15, 0), None, "after 3:00 PM"),
        ("before 10am", None, time(10, 0), "before 10:00 AM"),
        ("around 2", time(13, 0), time(15, 0), "between 1:00 PM and 3:00 PM"),
    ],
)
def test_times_of_day(
    text: str, not_before: time | None, not_after: time | None, said: str
) -> None:
    preference = read(text)
    assert preference is not None
    assert (preference.not_before, preference.not_after) == (not_before, not_after)
    assert preference.describe() == said


def test_day_and_time_together() -> None:
    preference = read("do you have anything next Tuesday afternoon?")
    assert preference is not None
    assert preference.describe() == "on Tuesday 29 December in the afternoon"
    assert preference.admits(datetime(2026, 12, 29, 19, 0, tzinfo=UTC))  # 2 PM local
    assert not preference.admits(datetime(2026, 12, 29, 14, 0, tzinfo=UTC))  # 9 AM local
    assert not preference.admits(datetime(2026, 12, 30, 19, 0, tzinfo=UTC))


@pytest.mark.parametrize(
    "text",
    [
        "Good morning, I'd like to book an appointment",
        "I need to reschedule my Thursday appointment",
        "the Tuesday one",
        "15 February 1985",
        "2/15/1985",
        "May I book a follow up?",
        "yes please",
        "the second one",
        "",
    ],
)
def test_what_is_not_a_date_preference(text: str) -> None:
    assert read(text) is None


def test_a_small_ordinal_stays_a_choice_while_options_are_on_the_table() -> None:
    assert read("the 2nd", offers_count=3) is None
    assert read("the 2nd") is not None
    assert read("the 12th", offers_count=3) is not None


def test_a_month_with_no_year_is_the_next_one() -> None:
    preference = read("in May")
    assert preference is not None
    assert preference.earliest == date(2027, 5, 1)
    december = read("sometime in December")
    assert december is not None
    assert december.earliest == date(2026, 12, 24)


# ---------------------------------------------------------- extraction


def _offer(index: int, start: datetime) -> SlotOffer:
    return SlotOffer(
        index=index,
        slot_id=f"slot-{index}",
        practitioner_ref="Practitioner/prac-sarah-patel",
        practitioner_name="Dr. Sarah Patel",
        start=start,
        duration_minutes=20,
    )


#: Offered on Monday 28 December and Tuesday 29 December, both mornings.
OFFERS = (
    _offer(1, datetime(2026, 12, 28, 14, 0, tzinfo=UTC)),
    _offer(2, datetime(2026, 12, 29, 14, 0, tzinfo=UTC)),
)
CHOOSING = ExtractionContext(awaiting=AwaitedInput.SLOT_CHOICE, offers=OFFERS, today=TODAY)


@pytest.fixture
def extractor() -> RuleBasedExtractor:
    return RuleBasedExtractor()


def test_naming_an_offered_day_still_picks_it(extractor: RuleBasedExtractor) -> None:
    turn = extractor.extract("Tuesday please", CHOOSING)
    assert turn.ordinal == 2
    assert turn.date_preference is None


def test_asking_about_a_day_is_a_new_search(extractor: RuleBasedExtractor) -> None:
    turn = extractor.extract("do you have anything on Tuesday afternoon?", CHOOSING)
    assert turn.ordinal is None
    assert turn.date_preference is not None
    assert turn.date_preference.single_day == date(2026, 12, 29)


def test_a_date_is_not_read_as_an_option_number(extractor: RuleBasedExtractor) -> None:
    turn = extractor.extract("January 2", CHOOSING)
    assert turn.ordinal is None
    assert turn.date_preference is not None
    assert turn.date_preference.single_day == date(2027, 1, 2)


def test_none_of_those_with_a_day_carries_the_day(extractor: RuleBasedExtractor) -> None:
    turn = extractor.extract("none of those, what about Friday?", CHOOSING)
    assert turn.none_suitable
    assert turn.date_preference is not None
    assert turn.date_preference.single_day == date(2026, 12, 25)


def test_no_preference_is_read_while_a_date_of_birth_is_asked_for(
    extractor: RuleBasedExtractor,
) -> None:
    for awaiting in (AwaitedInput.DATE_OF_BIRTH, AwaitedInput.DOB_CONFIRMATION):
        context = ExtractionContext(awaiting=awaiting, today=TODAY)
        assert extractor.extract("the 15th of February", context).date_preference is None


def test_without_a_date_nothing_is_read(extractor: RuleBasedExtractor) -> None:
    assert extractor.extract("next Tuesday", ExtractionContext()).date_preference is None


def test_asking_what_there_is_opens_a_booking(extractor: RuleBasedExtractor) -> None:
    from app.agents.intents import Intent

    turn = extractor.extract("what have you got next week?", ExtractionContext(today=TODAY))
    assert turn.intent is Intent.BOOK_APPOINTMENT
    assert turn.date_preference is not None


def test_where_an_appointment_is_going_is_not_a_reference_to_it() -> None:
    assert read("move my appointment on Thursday") is None
    moved = read("move my appointment to next Thursday")
    assert moved is not None
    assert moved.single_day == date(2026, 12, 31)
