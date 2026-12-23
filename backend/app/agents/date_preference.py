"""When the caller would like to come in, read from what they said.

    "do you have anything next Tuesday afternoon?"   -> Tuesday 29 Dec, from noon
    "sometime in January"                           -> 1 .. 31 January
    "the week after next"                           -> Mon .. Fri of that week
    "any Thursday after Christmas"                  -> Thursdays from 26 Dec
    "January 12th", "the 12th of Jan", "1/12"       -> 12 January

Rules, not a model (AGENTS.md). Every one of these resolves against a
calendar, and a calendar is the one thing a model is reliably bad at: asked
what "next Tuesday" is, it guesses, and a guessed date is an appointment on
the wrong day. These resolve against ``today`` as the orchestrator supplies
it, in clinic-local terms, and nothing else.

What is deliberately *not* read here:

* a day that names an appointment the caller already has -- "my Thursday
  appointment", "the Tuesday one" -- which is a reference, not a wish;
* a date with a year already gone, which is a date of birth;
* the bare "2nd" or "3rd" while two or three times are on the table, which
  means option two, not the second of the month.

The orchestrator only asks for a preference when the agent is not waiting
for a date of birth or another identity answer, so "15 February 1985" is
never mistaken for a booking request in the first place.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from itertools import pairwise

from app.schemas.preferences import DatePreference

#: How far an open-ended preference ("Tuesdays", "in the afternoon") reaches.
#: Matches the booking workflow's widened search.
OPEN_WINDOW_DAYS = 45

_MONTHS: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_WEEKDAY_NAMES: dict[str, int] = {
    "monday": 0,
    "tuesday": 1,
    "tues": 1,
    "wednesday": 2,
    "weds": 2,
    "thursday": 3,
    "thurs": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_UNITS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth")
_TEENS = (
    "tenth",
    "eleventh",
    "twelfth",
    "thirteenth",
    "fourteenth",
    "fifteenth",
    "sixteenth",
    "seventeenth",
    "eighteenth",
    "nineteenth",
)


def _ordinal_day_words() -> dict[str, int]:
    words: dict[str, int] = {}
    for n, word in enumerate(_UNITS, start=1):
        words[word] = n
        words[f"twenty {word}"] = 20 + n
    for n, word in enumerate(_TEENS, start=10):
        words[word] = n
    words["twentieth"] = 20
    words["thirtieth"] = 30
    words["thirty first"] = 31
    return words


_ORDINAL_DAYS = _ordinal_day_words()

_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DAY_WORD = "|".join(sorted(_ORDINAL_DAYS, key=len, reverse=True))
_DAY = rf"(?:(?P<num>\d{{1,2}})(?:st|nd|rd|th)?|(?P<word>{_DAY_WORD}))"
_WEEKDAY = "|".join(sorted(_WEEKDAY_NAMES, key=len, reverse=True))
_YEAR = r"(?:\s+(?P<year>\d{4}))?"

#: What comes after a day that is a reference to something already booked.
_REFERENCE_NOUNS = frozenset(
    {"appointment", "appointments", "appt", "one", "booking", "slot", "visit", "time"}
)

_AFTER_WORDS = frozenset({"after"})
_FROM_WORDS = frozenset({"from", "starting", "since"})
_BEFORE_WORDS = frozenset({"before"})
_UNTIL_WORDS = frozenset({"by", "until", "till", "til"})

_NUMBER_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "couple of": 2, "few": 3}

#: Parts of the day, as (not_before, not_after). Longest phrase first.
_PARTS_OF_DAY: tuple[tuple[str, time | None, time | None], ...] = (
    ("first thing in the morning", None, time(10, 0)),
    ("early in the morning", None, time(10, 0)),
    ("late in the afternoon", time(15, 0), None),
    ("late afternoon", time(15, 0), None),
    ("early afternoon", time(12, 0), time(15, 0)),
    ("early morning", None, time(10, 0)),
    ("late morning", time(10, 0), time(12, 0)),
    ("end of the day", time(15, 0), None),
    ("first thing", None, time(10, 0)),
    ("after lunch", time(12, 0), None),
    ("before lunch", None, time(12, 0)),
    ("after work", time(15, 0), None),
    ("after school", time(15, 0), None),
    ("lunchtime", time(11, 0), time(14, 0)),
    ("lunch time", time(11, 0), time(14, 0)),
    ("afternoons", time(12, 0), None),
    ("afternoon", time(12, 0), None),
    ("mornings", None, time(12, 0)),
    ("morning", None, time(12, 0)),
    ("evenings", time(15, 0), None),
    ("evening", time(15, 0), None),
)

_CLOCK = re.compile(
    r"\b(?P<prefix>after|before|around|about|at|from|by)\s+"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<suffix>am|pm|a m|p m|o'?clock)?\b"
)


# --------------------------------------------------------------------------
# Calendar arithmetic
# --------------------------------------------------------------------------


def _month_end(year: int, month: int) -> date:
    following = date(year + month // 12, month % 12 + 1, 1)
    return following - timedelta(days=1)


def _week_of(day: date) -> tuple[date, date]:
    """Monday to Friday of the week containing ``day``."""
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=4)


def _upcoming_weekday(today: date, weekday: int) -> date:
    """The next such day strictly after today: 'Tuesday' said on a Tuesday is next week's."""
    return today + timedelta(days=(weekday - today.weekday() - 1) % 7 + 1)


def _next_weekday(today: date, weekday: int) -> date:
    """'Next Tuesday': the Tuesday of next week.

    Genuinely ambiguous in English -- on a Monday some people mean tomorrow.
    This reading is the commoner one, and the agent reads the date back in
    full ("Tuesday 5 January"), so a caller who meant the other one hears it.
    """
    monday = today + timedelta(days=7 - today.weekday())
    return monday + timedelta(days=weekday)


def _upcoming_date(today: date, month: int, day: int) -> date | None:
    """A month and day with no year: this year's, unless that is well past.

    A date a few days gone stays in the past, so the caller is told it has
    passed rather than offered next year's.
    """
    for year in (today.year, today.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= today - timedelta(days=7):
            return candidate
    return None


def _upcoming_month(today: date, month: int) -> tuple[date, date]:
    year = today.year if month >= today.month else today.year + 1
    return date(year, month, 1), _month_end(year, month)


def _upcoming_day_of_month(today: date, day: int) -> date | None:
    """'The 12th': this month's if it is still to come, else next month's."""
    year, month = today.year, today.month
    for _ in range(3):
        try:
            candidate = date(year, month, day)
        except ValueError:
            candidate = None
        if candidate is not None and candidate > today:
            return candidate
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return None


def _named_holiday(today: date, name: str) -> date | None:
    fixed = {"christmas eve": (12, 24), "christmas": (12, 25), "new year": (1, 1)}
    if name in fixed:
        month, day = fixed[name]
        return _upcoming_date(today, month, day)
    if name == "thanksgiving":
        from app.config.clinic import clinic_holidays

        for year in (today.year, today.year + 1):
            for holiday, label in clinic_holidays(year).items():
                if label == "Thanksgiving" and holiday >= today - timedelta(days=7):
                    return holiday
    return None


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------


@dataclass
class _Reading:
    """Everything one utterance said about timing, before it is combined."""

    ranges: list[tuple[date, date]] = field(default_factory=list)
    weekday_days: list[date] = field(default_factory=list)
    weekday_filter: set[int] = field(default_factory=set)
    after: date | None = None
    after_inclusive: bool = False
    before: date | None = None
    before_inclusive: bool = False
    not_before: time | None = None
    not_after: time | None = None
    week_of: bool = False
    #: "Monday to Wednesday" is a span; "Monday or Wednesday" is two days.
    weekday_span: bool = False

    def any(self) -> bool:
        return bool(
            self.ranges
            or self.weekday_days
            or self.weekday_filter
            or self.after
            or self.before
            or self.not_before
            or self.not_after
        )


def _normalise(text: str) -> str:
    lowered = text.lower().replace("-", " ")
    lowered = re.sub(r"[^a-z0-9/:' ]", " ", lowered)
    lowered = lowered.replace("new year's", "new year").replace("new years", "new year")
    return " ".join(lowered.split())


class _Scanner:
    """Finds date mentions in order of specificity, never reading a word twice."""

    def __init__(self, text: str, today: date, offers_count: int) -> None:
        self.text = text
        self.today = today
        self.offers_count = offers_count
        self.taken: list[tuple[int, int]] = []
        self.reading = _Reading()

    # ---------------------------------------------------------- plumbing
    def _free(self, start: int, end: int) -> bool:
        return all(end <= a or start >= b for a, b in self.taken)

    def _matches(self, pattern: str) -> list[re.Match[str]]:
        found = []
        for match in re.finditer(pattern, self.text):
            if self._free(match.start(), match.end()):
                self.taken.append((match.start(), match.end()))
                found.append(match)
        return found

    def _before(self, match: re.Match[str], words: int = 3) -> list[str]:
        return self.text[: match.start()].split()[-words:]

    def _after(self, match: re.Match[str]) -> str:
        following = self.text[match.end() :].split()
        return following[0] if following else ""

    def _is_reference(self, match: re.Match[str]) -> bool:
        """'My Thursday appointment', 'the Tuesday one': a booking, not a wish."""
        if self._after(match) in _REFERENCE_NOUNS:
            return True
        # "My appointment on Thursday" names the booking; "my appointment to
        # Thursday" names where it is going. Only the first is a reference.
        # Read from the day itself: the weekday pattern swallows a leading
        # "on" into the match.
        groups = match.groupdict()
        start = match.start("day") if groups.get("day") else match.start()
        before = self.text[:start].split()[-3:]
        return (
            bool(before)
            and before[-1] in ("on", "for", "from")
            and "my" in before
            and any(w in ("appointment", "booking") for w in before)
        )

    def _add(self, match: re.Match[str], start: date, end: date) -> None:
        """Record a span, honouring a preceding 'after', 'before', or 'week of'."""
        if self._is_reference(match):
            return
        previous = self._before(match, 2)
        last = previous[-1] if previous else ""
        if previous[-2:] == ["week", "of"]:
            start, end = _week_of(start)
            self.reading.week_of = True
        if last in _AFTER_WORDS:
            self.reading.after = end
        elif last in _FROM_WORDS:
            self.reading.after, self.reading.after_inclusive = start, True
        elif last in _BEFORE_WORDS:
            self.reading.before = start
        elif last in _UNTIL_WORDS:
            self.reading.before, self.reading.before_inclusive = end, True
        else:
            self.reading.ranges.append((start, end))

    @staticmethod
    def _day_number(match: re.Match[str]) -> int | None:
        if match.group("num"):
            return int(match.group("num"))
        word = match.group("word")
        return _ORDINAL_DAYS.get(word) if word else None

    def _year_ok(self, match: re.Match[str]) -> bool:
        """A year already gone is a date of birth, not an appointment."""
        year = match.groupdict().get("year")
        return year is None or int(year) >= self.today.year

    def _dated(self, match: re.Match[str], month: int, day: int) -> date | None:
        year = match.groupdict().get("year")
        if year is not None:
            try:
                return date(int(year), month, day)
            except ValueError:
                return None
        return _upcoming_date(self.today, month, day)

    # ---------------------------------------------------------- patterns
    def scan(self) -> _Reading:
        self._relative_days()
        self._day_and_month()
        self._month_parts()
        self._numeric()
        self._relative_spans()
        self._holidays()
        self._months()
        self._bare_day_of_month()
        self._weekdays()
        self._clock_times()
        self._parts_of_day()
        return self.reading

    def _relative_days(self) -> None:
        today = self.today
        for phrase, offset in (("day after tomorrow", 2), ("tomorrow", 1), ("today", 0)):
            for match in self._matches(rf"\b{phrase}\b"):
                day = today + timedelta(days=offset)
                self._add(match, day, day)

    def _day_and_month(self) -> None:
        patterns = (
            rf"\b(?:the\s+)?{_DAY}\s+(?:of\s+)?(?P<month>{_MONTH})\b{_YEAR}",
            rf"\b(?P<month>{_MONTH})\s+(?:the\s+)?{_DAY}\b{_YEAR}",
        )
        for pattern in patterns:
            for match in self._matches(pattern):
                number = self._day_number(match)
                if number is None or not self._year_ok(match):
                    continue
                day = self._dated(match, _MONTHS[match.group("month")], number)
                if day is not None:
                    self._add(match, day, day)

    def _month_parts(self) -> None:
        part = r"(?P<part>early|mid|middle of|late|end of|the end of|beginning of|"
        part += r"the beginning of|start of|the start of|first half of|second half of)"
        pattern = rf"\b{part}\s+(?:(?P<month>{_MONTH})|(?P<rel>this month|next month|the month))\b"
        for match in self._matches(pattern):
            if match.group("month"):
                first, last = _upcoming_month(self.today, _MONTHS[match.group("month")])
            elif match.group("rel") == "next month":
                first, last = self._next_month()
            else:
                first = self.today.replace(day=1)
                last = _month_end(first.year, first.month)
            name = match.group("part").removeprefix("the ")
            if name in ("early", "beginning of", "start of"):
                first, last = first, first.replace(day=10)
            elif name in ("mid", "middle of"):
                first, last = first.replace(day=11), first.replace(day=20)
            elif name in ("late", "end of"):
                first = first.replace(day=21)
            elif name == "first half of":
                last = first.replace(day=15)
            elif name == "second half of":
                first = first.replace(day=16)
            self._add(match, max(first, self.today + timedelta(days=1)), last)

    def _numeric(self) -> None:
        """US month/day: '1/12', '1/12/2027'. A past year is a date of birth."""
        pattern = r"\b(?P<m>\d{1,2})/(?P<d>\d{1,2})(?:/(?P<y>\d{2,4}))?\b"
        for match in self._matches(pattern):
            month, number = int(match.group("m")), int(match.group("d"))
            if not 1 <= month <= 12:
                continue
            raw_year = match.group("y")
            if raw_year is not None:
                year = int(raw_year) + (2000 if len(raw_year) == 2 else 0)
                if year < self.today.year:
                    continue
                try:
                    day: date | None = date(year, month, number)
                except ValueError:
                    day = None
            else:
                day = _upcoming_date(self.today, month, number)
            if day is not None:
                self._add(match, day, day)

    def _next_month(self) -> tuple[date, date]:
        year, month = (
            (self.today.year + 1, 1)
            if self.today.month == 12
            else (self.today.year, self.today.month + 1)
        )
        return date(year, month, 1), _month_end(year, month)

    def _relative_spans(self) -> None:
        today = self.today
        tomorrow = today + timedelta(days=1)
        for match in self._matches(r"\b(?:the\s+)?week after next\b"):
            monday = today + timedelta(days=7 - today.weekday() + 7)
            self._add(match, monday, monday + timedelta(days=4))
        for match in self._matches(r"\b(?:the\s+)?(?:next|following) week\b|\bweek after this\b"):
            monday = today + timedelta(days=7 - today.weekday())
            self._add(match, monday, monday + timedelta(days=4))
        for match in self._matches(r"\b(?:this|later this|the rest of this|this coming) week\b"):
            friday = today + timedelta(days=4 - today.weekday())
            if friday < tomorrow:
                monday = today + timedelta(days=7 - today.weekday())
                self._add(match, monday, monday + timedelta(days=4))
            else:
                self._add(match, tomorrow, friday)
        counts = "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))
        pattern = rf"\bin\s+(?:about\s+)?(?:a\s+)?(?P<n>\d|{counts})\s+weeks?(?:\s+time)?\b"
        for match in self._matches(pattern):
            raw = match.group("n")
            weeks = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
            self._add(match, *_week_of(today + timedelta(weeks=weeks)))
        for match in self._matches(r"\bnext month\b"):
            self._add(match, *self._next_month())
        for match in self._matches(r"\b(?:this|later this|the rest of this) month\b"):
            self._add(match, tomorrow, _month_end(today.year, today.month))

    def _holidays(self) -> None:
        for match in self._matches(r"\b(?P<name>christmas eve|christmas|new year|thanksgiving)\b"):
            day = _named_holiday(self.today, match.group("name"))
            if day is not None:
                self._add(match, day, day)

    def _months(self) -> None:
        # "May" alone is usually the verb; it counts as a month only after a
        # word that makes it one.
        pattern = r"\b(?P<lead>in|during|for|of|throughout|until|by|after|before)?\s*"
        pattern += rf"\b(?P<month>{_MONTH})\b{_YEAR}"
        for match in self._matches(pattern):
            name = match.group("month")
            if name == "may" and not match.group("lead"):
                continue
            if not self._year_ok(match):
                continue
            month = _MONTHS[name]
            if match.group("year"):
                year = int(match.group("year"))
                first, last = date(year, month, 1), _month_end(year, month)
            else:
                first, last = _upcoming_month(self.today, month)
            self._add_month(match, max(first, self.today + timedelta(days=1)), last)

    def _add_month(self, match: re.Match[str], first: date, last: date) -> None:
        """A month, where the bound word is part of the match rather than before it."""
        if self._is_reference(match):
            return
        lead = match.group("lead")
        if lead == "after":
            self.reading.after = last
        elif lead == "before":
            self.reading.before = first.replace(day=1)
        elif lead in ("until", "by"):
            self.reading.before, self.reading.before_inclusive = last, True
        else:
            self.reading.ranges.append((first, last))

    def _bare_day_of_month(self) -> None:
        """'The 12th'. Never while the number could be one of the offers read out."""
        for match in self._matches(r"\bthe\s+(?P<num>\d{1,2})(?:st|nd|rd|th)\b"):
            number = int(match.group("num"))
            if number <= self.offers_count:
                continue
            day = _upcoming_day_of_month(self.today, number)
            if day is not None:
                self._add(match, day, day)

    def _weekdays(self) -> None:
        pattern = (
            rf"\b(?P<lead>this coming|coming|this|next|any|a|on)?\s*"
            rf"\b(?P<day>{_WEEKDAY})(?P<plural>s)?\b(?P<tail>\s+after next)?"
        )
        matches = self._matches(pattern)
        for first, second in pairwise(matches):
            between = self.text[first.end() : second.start()].split()
            if between and between[-1] in ("to", "through", "thru", "until", "till"):
                self.reading.weekday_span = True
        for match in matches:
            if self._is_reference(match):
                continue
            weekday = _WEEKDAY_NAMES[match.group("day")]
            lead = match.group("lead")
            if match.group("plural") or lead in ("any", "a"):
                self.reading.weekday_filter.add(weekday)
                continue
            if lead == "next":
                day = _next_weekday(self.today, weekday)
            else:
                day = _upcoming_weekday(self.today, weekday)
            if match.group("tail"):
                day += timedelta(days=7)
            self.reading.weekday_days.append(day)

    def _clock_times(self) -> None:
        for match in _CLOCK.finditer(self.text):
            if not self._free(match.start(), match.end()):
                continue
            following = self.text[match.end() :].split()[:1]
            if following and following[0] in ("weeks", "week", "days", "day", "months"):
                continue
            hour, minute = int(match.group("hour")), int(match.group("minute") or 0)
            suffix = (match.group("suffix") or "").replace(" ", "")
            if (
                not suffix
                and match.group("minute") is None
                and match.group("prefix")
                not in (
                    "after",
                    "before",
                    "around",
                    "about",
                    "at",
                )
            ):
                continue
            if hour > 23 or minute > 59:
                continue
            if suffix == "pm" and hour < 12:
                hour += 12
            elif suffix == "am" and hour == 12:
                hour = 0
            elif suffix not in ("am", "pm") and 1 <= hour <= 6:
                # Nobody books a 3 AM appointment: a bare clinic-hours number is PM.
                hour += 12
            moment = time(hour, minute)
            self.taken.append((match.start(), match.end()))
            prefix = match.group("prefix")
            if prefix in ("after", "from"):
                self.reading.not_before = moment
            elif prefix in ("before", "by"):
                self.reading.not_after = moment
            else:
                earlier = max(0, hour * 60 + minute - 60)
                later = min(23 * 60 + 59, hour * 60 + minute + 60)
                self.reading.not_before = time(earlier // 60, earlier % 60)
                self.reading.not_after = time(later // 60, later % 60)

    def _parts_of_day(self) -> None:
        if self.reading.not_before is not None or self.reading.not_after is not None:
            return
        for phrase, start, end in _PARTS_OF_DAY:
            for match in self._matches(rf"\b{phrase}\b"):
                # "Good morning" is a greeting, not a preference.
                if self._before(match, 1) == ["good"]:
                    continue
                self.reading.not_before, self.reading.not_after = start, end
                return


# --------------------------------------------------------------------------
# Combining
# --------------------------------------------------------------------------


def parse_date_preference(
    text: str, today: date, *, offers_count: int = 0
) -> DatePreference | None:
    """The window a caller asked for, or ``None`` when they named no time.

    ``today`` is the clinic-local date. ``offers_count`` is how many numbered
    times are currently on the table, so "the 2nd" stays an answer to them.
    """
    reading = _Scanner(_normalise(text), today, offers_count).scan()
    if not reading.any():
        return None

    tomorrow = today + timedelta(days=1)
    open_start = open_end = False
    weekdays = set(reading.weekday_filter)

    after = reading.after
    if reading.ranges:
        earliest = min(start for start, _ in reading.ranges)
        latest = max(end for _, end in reading.ranges)
        if after is not None and reading.after_inclusive and after <= earliest:
            # "From the 5th to the 10th": the 'from' opens the span the
            # other date closes, rather than being overruled by it.
            earliest, after = after, None
        # "Tuesday next week", "Thursday in January": the day narrows the span.
        weekdays.update(day.weekday() for day in reading.weekday_days)
    elif reading.weekday_days:
        if reading.after is not None or reading.before is not None:
            # "Any Tuesday after Christmas" -- the bound sets the span, so the
            # day is a filter rather than this week's Tuesday.
            weekdays.update(day.weekday() for day in reading.weekday_days)
            earliest, latest = tomorrow, tomorrow + timedelta(days=OPEN_WINDOW_DAYS)
            open_start = open_end = True
        else:
            earliest, latest = min(reading.weekday_days), max(reading.weekday_days)
            if earliest != latest and not reading.weekday_span:
                weekdays.update(day.weekday() for day in reading.weekday_days)
    else:
        earliest, latest = tomorrow, tomorrow + timedelta(days=OPEN_WINDOW_DAYS)
        open_start = open_end = True

    if after is not None:
        bound = after if reading.after_inclusive else after + timedelta(days=1)
        earliest = max(earliest, bound) if not open_start else bound
        open_start = False
        if open_end:
            latest = max(latest, earliest + timedelta(days=OPEN_WINDOW_DAYS))
    if reading.before is not None:
        bound = reading.before if reading.before_inclusive else reading.before - timedelta(days=1)
        latest = min(latest, bound) if not open_end else bound
        open_end = False

    if latest < earliest:
        return None

    if weekdays and not (open_start or open_end):
        # "Tuesday next week" is one day; say it as one. A span that still
        # holds several matching days ("Tuesdays in January") is left as it
        # was said.
        matching = [
            earliest + timedelta(days=n)
            for n in range((latest - earliest).days + 1)
            if (earliest + timedelta(days=n)).weekday() in weekdays
        ]
        if len(matching) == 1:
            earliest = latest = matching[0]
            weekdays = set()
        elif not matching and reading.weekday_days:
            # "Saturday next week" against a Monday-to-Friday week: that
            # week's Saturday is the answer, closed or not.
            monday = earliest - timedelta(days=earliest.weekday())
            named = sorted(monday + timedelta(days=d) for d in weekdays)
            earliest, latest = named[0], named[-1]
            weekdays = set() if len(named) == 1 else weekdays

    return DatePreference(
        earliest=earliest,
        latest=latest,
        weekdays=tuple(sorted(weekdays)),
        not_before=reading.not_before,
        not_after=reading.not_after,
        open_start=open_start,
        open_end=open_end,
        after_day=after if after is not None and not reading.after_inclusive else None,
        before_day=reading.before
        if reading.before is not None and not reading.before_inclusive
        else None,
    )
