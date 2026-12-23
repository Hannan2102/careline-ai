"""Asking for a date: "do you have anything next Tuesday afternoon?"

End-to-end in text mode with the mock providers. Two diaries:

* the open test grid at SEED_TODAY (Tuesday 8 September 2026), where every
  slot is free, so the dates offered are exactly the dates asked for;
* a prefilled diary on 23 December 2026, for the holiday cases.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import pytest
from tests.conftest import JOHN_SMITH, SEED_NOW, verify_by_conversation

from app.agents.factory import Runtime, build_runtime
from app.agents.state import SessionChannel, SessionState
from app.config.clinic import CLINIC_TIMEZONE
from app.config.settings import Settings
from app.ehr.base import EHRProvider
from app.ehr.memory_fhir import InMemoryFhirStore, MemoryFHIRProvider
from app.ehr.seeding import seed_memory_store
from app.services.scheduling_service import SchedulingService

IDENTIFY = ("My name is John Smith and I was born 15 February 1985", "yes", "yes")

CHRISTMAS_NOW = datetime(2026, 12, 23, 15, 0, tzinfo=UTC)


def offered_days(runtime: Runtime, session: SessionState, workflow: str) -> set[date]:
    raw = session.workflow_state.get(f"{workflow}.offers") or []
    return {datetime.fromisoformat(o["start"]).astimezone(CLINIC_TIMEZONE).date() for o in raw}


def offered_hours(session: SessionState, workflow: str) -> list[int]:
    raw = session.workflow_state.get(f"{workflow}.offers") or []
    return [datetime.fromisoformat(o["start"]).astimezone(CLINIC_TIMEZONE).hour for o in raw]


class Caller:
    def __init__(self, runtime: Runtime, now: datetime) -> None:
        self.runtime = runtime
        self.now = now
        self.session = runtime.sessions.create(channel=SessionChannel.TEXT)

    async def say(self, utterance: str) -> str:
        result = await self.runtime.orchestrator.handle_turn(self.session, utterance, now=self.now)
        return result.message

    async def verify(self) -> str:
        await self.say("I'm an existing patient")
        return await verify_by_conversation(
            self.runtime.orchestrator, self.session, now=self.now, lines=IDENTIFY
        )

    def days(self, workflow: str = "existing_patient_booking") -> set[date]:
        return offered_days(self.runtime, self.session, workflow)


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, app_env="test")


@pytest.fixture
def caller(memory_ehr: EHRProvider, settings: Settings) -> Caller:
    return Caller(build_runtime(ehr=memory_ehr, settings=settings), SEED_NOW)


@pytest.fixture
async def christmas_caller(settings: Settings) -> AsyncIterator[Caller]:
    store = InMemoryFhirStore()
    await seed_memory_store(store, today=CHRISTMAS_NOW.date(), prefill_diary=True)
    ehr = MemoryFHIRProvider(store=store)
    yield Caller(build_runtime(ehr=ehr, settings=settings), CHRISTMAS_NOW)
    await ehr.aclose()


# ---------------------------------------------------------------- booking


async def test_a_day_and_time_asked_for_up_front_is_what_is_offered(caller: Caller) -> None:
    await caller.verify()
    reply = await caller.say("I'd like a follow up next Tuesday afternoon")
    assert reply.startswith("On Tuesday 15 September in the afternoon I have")
    assert caller.days() == {date(2026, 9, 15)}
    assert all(hour >= 12 for hour in offered_hours(caller.session, "existing_patient_booking"))


async def test_asking_for_another_date_while_offers_are_open(caller: Caller) -> None:
    await caller.verify()
    await caller.say("I need a follow up appointment")
    assert caller.days()

    reply = await caller.say("do you have anything on the 21st?")
    assert reply.startswith("On Monday 21 September I have")
    assert caller.days() == {date(2026, 9, 21)}


async def test_a_month_is_searched_as_a_month(caller: Caller) -> None:
    await caller.verify()
    reply = await caller.say("can I book a check up sometime in October?")
    assert "In October I have" in reply
    assert all(day.month == 10 for day in caller.days())


async def test_a_day_asked_for_can_be_booked(caller: Caller, memory_ehr: EHRProvider) -> None:
    await caller.verify()
    await caller.say("I need a follow up, have you got anything on Thursday the 17th?")
    assert caller.days() == {date(2026, 9, 17)}
    assert "Shall I book" in await caller.say("the first one")
    assert "You're booked in for Thursday 17 September" in await caller.say("yes")

    booked = await SchedulingService(memory_ehr).get_upcoming_appointments(JOHN_SMITH, now=SEED_NOW)
    assert any(a.start.astimezone(CLINIC_TIMEZONE).date() == date(2026, 9, 17) for a in booked)


async def test_a_new_date_at_confirmation_searches_again(caller: Caller) -> None:
    await caller.verify()
    await caller.say("I need a follow up")
    assert "Shall I book" in await caller.say("the first one")
    reply = await caller.say("actually, could I do next Friday instead?")
    assert reply.startswith("On Friday 18 September I have")


async def test_naming_an_offered_day_still_chooses_it(caller: Caller) -> None:
    await caller.verify()
    await caller.say("I need a follow up next week")
    assert caller.days()
    day = min(caller.days())
    reply = await caller.say(f"{day.strftime('%A')} please")
    assert "Shall I book" in reply


async def test_a_weekend_is_explained(caller: Caller) -> None:
    await caller.verify()
    reply = await caller.say("I'd like a follow up on Saturday")
    assert reply.startswith(
        "We're closed at weekends, so there's nothing on Saturday 12 September."
    )
    assert "The nearest times I have" in reply
    assert caller.days() <= {date(2026, 9, 11), date(2026, 9, 14)}


async def test_beyond_the_diary_is_explained(caller: Caller) -> None:
    await caller.verify()
    reply = await caller.say("I'd like a follow up sometime in November")
    assert reply.startswith("I can't book that far ahead yet")
    assert caller.days()


async def test_a_preference_said_before_identity_survives_it(caller: Caller) -> None:
    await caller.say("I'm an existing patient")
    await caller.say("I'd like to book a follow up for next Friday")
    reply = await verify_by_conversation(
        caller.runtime.orchestrator,
        caller.session,
        now=caller.now,
        lines=("John Smith", "yes", "15 February 1985", "yes"),
    )
    assert "On Friday 18 September I have" in reply
    assert caller.days() == {date(2026, 9, 18)}


async def test_the_date_of_birth_is_never_a_booking_date(caller: Caller) -> None:
    """15 February is said during identity; it must not become the search."""
    await caller.verify()
    await caller.say("I need a follow up appointment")
    assert date(2027, 2, 15) not in caller.days()
    assert min(caller.days()) <= date(2026, 9, 10)


# ------------------------------------------------------------- holidays


async def test_christmas_day_is_closed_and_the_nearest_times_are_offered(
    christmas_caller: Caller,
) -> None:
    await christmas_caller.verify()
    reply = await christmas_caller.say("can I get a follow up on Christmas Day?")
    assert reply.startswith("We're closed on Friday 25 December for Christmas Day.")
    assert "The nearest times I have" in reply
    assert date(2026, 12, 25) not in christmas_caller.days()


async def test_a_busy_clinician_falls_back_to_the_others(christmas_caller: Caller) -> None:
    """Dr. Chen is on hospital rounds every Thursday morning."""
    await christmas_caller.verify()
    reply = await christmas_caller.say(
        "I'd like a follow up with Dr. Chen on Thursday morning the 7th of January"
    )
    assert reply.startswith(
        "Dr. Emily Chen isn't free on Thursday 7 January in the morning, but I have these"
    )
    assert "Dr. Emily Chen" not in reply.split(":", 1)[1]


# ----------------------------------------------------------- reschedule


async def test_reschedule_to_a_named_day(caller: Caller) -> None:
    await caller.verify()
    reply = await caller.say("I'd like to move my appointment to next Thursday")
    assert reply.startswith("On Thursday 17 September I can move it to:")
    assert caller.days("appointment_management") == {date(2026, 9, 17)}

    assert "Shall I go ahead" in await caller.say("the second one")
    assert "you're now booked for Thursday 17 September" in await caller.say("yes")


async def test_reschedule_asking_for_another_day_mid_offer(caller: Caller) -> None:
    await caller.verify()
    await caller.say("I need to reschedule my appointment")
    reply = await caller.say("what about the 22nd?")
    assert reply.startswith("On Tuesday 22 September I can move it to:")


async def test_a_week_is_offered_as_a_choice_of_days(caller: Caller) -> None:
    await caller.verify()
    await caller.say("I need a follow up the week of the 21st of September")
    assert len(caller.days()) == 3
    assert all(date(2026, 9, 21) <= d <= date(2026, 9, 25) for d in caller.days())


async def test_weekends_in_general_are_explained(caller: Caller) -> None:
    await caller.verify()
    reply = await caller.say("I need a follow up, do you do Saturdays?")
    assert reply.startswith("We're closed at weekends, I'm afraid.")
