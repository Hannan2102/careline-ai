"""When a caller would like to come in.

The parsed, typed form of "next Tuesday afternoon" or "sometime in January".
It is produced by deterministic rules (``app.agents.date_preference``),
carried by the workflows as data, and applied by the scheduling service as a
filter -- so the date a caller asked for is the date that was searched, and no
model was asked to work out what "next Tuesday" means.

Dates are clinic-local calendar days and times are clinic-local wall-clock
times, because that is how the caller said them.
"""

from __future__ import annotations

from datetime import date, datetime, time

from pydantic import BaseModel, ConfigDict

from app.config.clinic import CLINIC_TIMEZONE
from app.utils.formatting import WEEKDAYS


def _say_day(day: date) -> str:
    """'Tuesday 5 January', matching how offers are read out."""
    return f"{day.strftime('%A')} {day.day} {day.strftime('%B')}"


def _say_time(value: time) -> str:
    """'3:00 PM', or 'noon' for the one time nobody says as '12:00 PM'."""
    if value == time(12, 0):
        return "noon"
    hour = value.hour % 12 or 12
    return f"{hour}:{value.minute:02d} {'AM' if value.hour < 12 else 'PM'}"


def _month_end(day: date) -> date:
    following = date(day.year + day.month // 12, day.month % 12 + 1, 1)
    return date.fromordinal(following.toordinal() - 1)


class DatePreference(BaseModel):
    """A window of days, optionally narrowed to weekdays and a time of day."""

    model_config = ConfigDict(frozen=True)

    earliest: date
    latest: date
    #: Monday=0 ... Sunday=6. Empty means any day.
    weekdays: tuple[int, ...] = ()
    #: An appointment may start at or after this...
    not_before: time | None = None
    #: ...and strictly before this.
    not_after: time | None = None
    #: The window was not bounded by anything said, only by how far ahead the
    #: diary reaches. "Tuesdays" has a weekday and no dates; describing it as
    #: "between 24 December and 7 February" would put words in their mouth.
    open_start: bool = False
    open_end: bool = False
    #: The anchors of "after Christmas" and "before the 8th", for read-back.
    after_day: date | None = None
    before_day: date | None = None

    # ------------------------------------------------------------- shape
    @property
    def single_day(self) -> date | None:
        return self.earliest if self.earliest == self.latest else None

    @property
    def whole_month(self) -> bool:
        return (
            self.earliest.day == 1
            and self.latest == _month_end(self.earliest)
            and not self.open_start
            and not self.open_end
        )

    @property
    def has_time(self) -> bool:
        return self.not_before is not None or self.not_after is not None

    # ------------------------------------------------------------ matching
    def admits(self, start: datetime) -> bool:
        """Whether an appointment starting at ``start`` is what was asked for."""
        local = start.astimezone(CLINIC_TIMEZONE)
        return self.earliest <= local.date() <= self.latest and self.admits_shape(start)

    def admits_shape(self, start: datetime) -> bool:
        """The weekday and time-of-day half of ``admits``, ignoring the dates.

        Used to rank alternatives: when nothing is free on the day asked for,
        a Tuesday afternoon close by is a better answer to "Tuesday afternoon"
        than a Wednesday morning equally close.
        """
        local = start.astimezone(CLINIC_TIMEZONE)
        if self.weekdays and local.weekday() not in self.weekdays:
            return False
        clock = local.time().replace(tzinfo=None)
        if self.not_before is not None and clock < self.not_before:
            return False
        return not (self.not_after is not None and clock >= self.not_after)

    # ------------------------------------------------------------ speech
    def describe(self) -> str:
        """The preference read back: 'on Tuesday 5 January in the afternoon'.

        Lower-case start, so it reads inside a sentence; callers capitalise.
        """
        parts = [p for p in (self._describe_days(), self._describe_time()) if p]
        return " ".join(parts) or "at that time"

    def _describe_days(self) -> str:
        day = self.single_day
        if day is not None:
            return f"on {_say_day(day)}"

        if self.weekdays and not (self.open_start or self.open_end):
            # A short span read as its days: "on Monday 28 December or
            # Wednesday 30 December", not "on Mondays or Wednesdays between".
            days = [
                date.fromordinal(n)
                for n in range(self.earliest.toordinal(), self.latest.toordinal() + 1)
                if date.fromordinal(n).weekday() in self.weekdays
            ]
            if 1 <= len(days) <= 3:
                said = [_say_day(d) for d in days]
                return "on " + (
                    said[0] if len(said) == 1 else ", ".join(said[:-1]) + " or " + said[-1]
                )

        weekdays = ""
        if self.weekdays:
            names = [WEEKDAYS[d].capitalize() + "s" for d in sorted(self.weekdays)]
            weekdays = "on " + (
                names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
            )

        if self.whole_month:
            span = f"in {self.earliest.strftime('%B')}"
        elif self.after_day is not None and self.open_end:
            span = f"after {_say_day(self.after_day)}"
        elif self.before_day is not None and self.open_start:
            span = f"before {_say_day(self.before_day)}"
        elif self.open_start and self.open_end:
            span = ""
        elif self.open_end:
            span = f"from {_say_day(self.earliest)}"
        elif self.open_start:
            span = f"by {_say_day(self.latest)}"
        else:
            span = f"between {_say_day(self.earliest)} and {_say_day(self.latest)}"
        return " ".join(p for p in (weekdays, span) if p)

    def _describe_time(self) -> str:
        start, end = self.not_before, self.not_after
        if start is None and end is None:
            return ""
        if start is None and end == time(12, 0):
            return "in the morning"
        if start == time(12, 0) and end is None:
            return "in the afternoon"
        if start is not None and end is not None:
            return f"between {_say_time(start)} and {_say_time(end)}"
        if start is not None:
            return f"after {_say_time(start)}"
        assert end is not None
        return f"before {_say_time(end)}"
