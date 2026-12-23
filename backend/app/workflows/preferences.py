"""What the agent says about a date the caller asked for.

Shared by booking and rescheduling, which ask the same question of the same
diary and should answer it in the same words. Deterministic: the reason a day
has nothing (a holiday, a weekend, too far ahead) is read off the calendar,
never composed by a model.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from app.config.clinic import WORKING_DAYS, holiday_on
from app.schemas.preferences import DatePreference
from app.utils.scheduling import clinic_date


def _say_day(day: date) -> str:
    return f"{day.strftime('%A')} {day.day} {day.strftime('%B')}"


def capitalised(text: str) -> str:
    return text[:1].upper() + text[1:]


def why_nothing(
    preference: DatePreference,
    nearest: list[datetime],
    now: datetime,
) -> str:
    """One sentence on why nothing fits, from the calendar rather than a guess.

    ``nearest`` is the start times about to be offered instead: when every one
    of them falls before the window asked for, the diary simply does not reach
    that far yet, and saying "nothing is free" would be untrue.
    """
    today = clinic_date(now)
    tomorrow = today + timedelta(days=1)
    day = preference.single_day

    if preference.latest < tomorrow:
        if preference.latest == today:
            return "I can only book from tomorrow onwards, I'm afraid."
        return "That date has already passed."
    if day is not None:
        holiday = holiday_on(day)
        if holiday is not None:
            return f"We're closed on {_say_day(day)} for {holiday}."
        if day.weekday() not in WORKING_DAYS:
            return f"We're closed at weekends, so there's nothing on {_say_day(day)}."
    if preference.weekdays and not set(preference.weekdays) & WORKING_DAYS:
        return "We're closed at weekends, I'm afraid."
    if nearest and all(clinic_date(start) < preference.earliest for start in nearest):
        return "I can't book that far ahead yet; the diary opens about six weeks in advance."
    return f"I'm sorry, there's nothing free {preference.describe()}."
