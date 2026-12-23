"""The clinic calendar: public holidays, standing blocks, and a lived-in diary."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from tests.conftest import JOHN_SMITH, SEED_TODAY

from app.config.clinic import (
    CLINIC_TIMEZONE,
    PRACTITIONERS,
    clinic_holidays,
    holiday_on,
    lookup_faq,
)
from app.ehr.base import EHRConflictError
from app.ehr.diary import (
    BOOKED_ELSEWHERE,
    PREFILLED_STATUS,
    occupancy_for,
    prefilled_slots,
    taken_on,
)
from app.ehr.memory_fhir import InMemoryFhirStore, MemoryFHIRProvider
from app.ehr.seeding import (
    DEFAULT_DAYS_AHEAD,
    build_dataset,
    seed_memory_store,
    upcoming_days,
)
from app.schemas.domain import AppointmentType
from app.utils.scheduling import clinic_date, grid_starts, is_working_day

PATEL = "Practitioner/prac-sarah-patel"
CHEN = "Practitioner/prac-emily-chen"

#: Two days before Christmas, the case that prompted the holiday rules.
CHRISTMAS_WEEK = date(2026, 12, 23)

# ---------------------------------------------------------------- holidays


@pytest.mark.parametrize(
    ("day", "name"),
    [
        (date(2026, 12, 25), "Christmas Day"),
        (date(2027, 1, 1), "New Year's Day"),
        (date(2027, 1, 18), "Martin Luther King Jr. Day"),
        (date(2026, 11, 26), "Thanksgiving"),
        (date(2026, 11, 27), "the day after Thanksgiving"),
        (date(2026, 9, 7), "Labor Day"),
        (date(2027, 5, 31), "Memorial Day"),
    ],
)
def test_public_holidays_fall_on_the_right_dates(day: date, name: str) -> None:
    assert holiday_on(day) == name
    assert not is_working_day(day)


def test_a_weekend_holiday_is_observed_on_the_nearest_weekday() -> None:
    # 4 July 2026 is a Saturday; 25 December 2027 is a Saturday.
    assert holiday_on(date(2026, 7, 3)) == "Independence Day"
    assert holiday_on(date(2027, 12, 24)) == "Christmas Day"


def test_an_observed_holiday_can_cross_into_the_previous_year() -> None:
    """1 January 2028 is a Saturday, so the clinic shuts on 31 December 2027."""
    assert holiday_on(date(2027, 12, 31)) == "New Year's Day"
    assert date(2027, 12, 31) in clinic_holidays(2027)


def test_an_ordinary_weekday_is_a_working_day() -> None:
    assert holiday_on(date(2026, 12, 23)) is None
    assert is_working_day(date(2026, 12, 23))


def test_the_seed_offers_nothing_on_christmas_day() -> None:
    days = upcoming_days(DEFAULT_DAYS_AHEAD, today=CHRISTMAS_WEEK)
    assert date(2026, 12, 24) in days
    assert date(2026, 12, 25) not in days
    assert date(2027, 1, 1) not in days


def test_the_hours_answer_covers_holidays() -> None:
    answer = lookup_faq("open on christmas")
    assert answer is not None
    assert "public holidays" in answer


# ------------------------------------------------------------ the horizon


def test_the_diary_reaches_into_next_month() -> None:
    """'Sometime next month' needs a diary that goes that far."""
    days = upcoming_days(DEFAULT_DAYS_AHEAD, today=SEED_TODAY)
    assert max(days) - SEED_TODAY >= timedelta(days=40)


# ------------------------------------------------------------ the diary


def test_standing_blocks_are_never_bookable() -> None:
    thursday = date(2026, 9, 10)
    taken = taken_on(CHEN, thursday, today=SEED_TODAY)
    mornings = [s for s in grid_starts(thursday) if s.astimezone(CLINIC_TIMEZONE).hour < 12]
    assert mornings
    assert all(taken.get(start) == "Hospital rounds" for start in mornings)


def test_the_diary_is_fuller_close_in_than_far_out() -> None:
    assert occupancy_for(SEED_TODAY + timedelta(days=1), SEED_TODAY) > occupancy_for(
        SEED_TODAY + timedelta(days=35), SEED_TODAY
    )

    def share(lead_from: int, lead_to: int) -> float:
        days = [
            d
            for d in upcoming_days(DEFAULT_DAYS_AHEAD, today=SEED_TODAY)
            if lead_from <= (d - SEED_TODAY).days <= lead_to
        ]
        total = sum(len(grid_starts(d)) for d in days) * len(PRACTITIONERS)
        booked = sum(
            1
            for p in PRACTITIONERS
            for d in days
            for label in taken_on(p.reference, d, SEED_TODAY).values()
            if label == BOOKED_ELSEWHERE
        )
        return booked / total

    assert share(1, 7) > share(29, 42)


def test_the_diary_is_deterministic() -> None:
    days = upcoming_days(DEFAULT_DAYS_AHEAD, today=SEED_TODAY)
    assert prefilled_slots(days, SEED_TODAY) == prefilled_slots(days, SEED_TODAY)


def test_a_day_only_fills_as_it_approaches() -> None:
    """Seeding on a later morning never frees a time that was already taken."""
    day = SEED_TODAY + timedelta(days=30)
    while not is_working_day(day):
        day += timedelta(days=1)
    for practitioner in PRACTITIONERS:
        far = taken_on(practitioner.reference, day, today=SEED_TODAY)
        near = taken_on(practitioner.reference, day, today=day - timedelta(days=1))
        assert set(far) <= set(near)


def test_the_default_seed_leaves_every_slot_free() -> None:
    """The tests name first offers, so the plain seed stays an open grid."""
    slots = [r for r in build_dataset(today=SEED_TODAY) if r["resourceType"] == "Slot"]
    assert slots
    assert all(r["status"] == "free" for r in slots)


async def test_a_prefilled_seed_marks_time_unavailable_with_its_reason() -> None:
    slots = [
        r
        for r in build_dataset(today=SEED_TODAY, prefill_diary=True)
        if r["resourceType"] == "Slot"
    ]
    taken = [r for r in slots if r["status"] != "free"]
    assert taken
    assert all(r["status"] == PREFILLED_STATUS and r.get("comment") for r in taken)
    # Busy, but a long way from full: there is something to offer every week.
    assert 0.2 < len(taken) / len(slots) < 0.7


async def test_the_demo_appointment_survives_a_prefilled_diary() -> None:
    store = InMemoryFhirStore()
    summary = await seed_memory_store(store, today=CHRISTMAS_WEEK, prefill_diary=True)
    assert summary["_demo_appointments_booked"] == 1

    ehr = MemoryFHIRProvider(store=store)
    (appointment,) = await ehr.get_appointments(JOHN_SMITH)
    local = appointment.start.astimezone(CLINIC_TIMEZONE)
    # 9:00 AM in winter too: it used to be a fixed UTC hour, which is 8:00 AM.
    assert (local.hour, local.minute) == (9, 0)


async def test_prefilled_time_is_neither_offered_nor_bookable() -> None:
    store = InMemoryFhirStore()
    await seed_memory_store(store, today=SEED_TODAY, prefill_diary=True)
    ehr = MemoryFHIRProvider(store=store)

    start, end = SEED_TODAY + timedelta(days=1), SEED_TODAY + timedelta(days=DEFAULT_DAYS_AHEAD)
    offered = await ehr.get_available_slots(AppointmentType.FOLLOW_UP, start, end, limit=100_000)
    assert offered
    unavailable = {r["id"] for r in store.all_of("Slot") if r["status"] == PREFILLED_STATUS}
    assert not {s.slot_id for s in offered} & unavailable

    taken_id = sorted(unavailable)[0]
    with pytest.raises(EHRConflictError):
        await ehr.book_appointment(JOHN_SMITH, taken_id, AppointmentType.FOLLOW_UP)


async def test_nothing_is_offered_on_a_holiday() -> None:
    store = InMemoryFhirStore()
    await seed_memory_store(store, today=CHRISTMAS_WEEK, prefill_diary=True)
    ehr = MemoryFHIRProvider(store=store)
    offered = await ehr.get_available_slots(
        AppointmentType.FOLLOW_UP,
        date(2026, 12, 24),
        date(2027, 1, 31),
        limit=100_000,
    )
    days = {clinic_date(s.start) for s in offered}
    assert days
    assert not days & {date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 18)}
    assert all(s.start > datetime(2026, 12, 23, tzinfo=UTC) for s in offered)
