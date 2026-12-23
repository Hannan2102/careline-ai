"""A diary that looks lived-in.

A generated grid is free from end to end, so every caller was offered 8:00 AM
tomorrow with every clinician, and a "real" date meant only that the calendar
arithmetic was right. A clinic's diary is not like that: most of tomorrow is
gone, next week is half full, and next month is wide open. That is what this
module produces, so what the agent offers on a call is the kind of answer a
receptionist would give.

Two kinds of time are taken before anyone calls:

* **recurring blocks** -- the week's standing non-clinic time, from
  ``config/clinic.py`` (Dr. Patel's admin afternoon, Dr. Chen's rounds);
* **bookings made elsewhere** -- the front desk, the portal, follow-ups booked
  at the last visit. Generated from the clinician and the date alone, so a seed
  is reproducible, and busier close in than far out.

Both are written as Slot status ``busy-unavailable``, not ``busy``. In this
system ``busy`` means "held by an Appointment this EHR holds", and a reset
frees every ``busy`` slot after deleting the appointments. Time booked
elsewhere has no Appointment here, so it must not be freed by a reset, and the
agent must never be able to cancel it.

Everything here is synthetic.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from app.config.clinic import CLINIC_TIMEZONE, PRACTITIONERS, RECURRING_BLOCKS, SLOT_GRID_MINUTES
from app.utils.scheduling import grid_starts, slot_id_for

#: The FHIR Slot status for time this line cannot book.
PREFILLED_STATUS = "busy-unavailable"

#: The comment on a slot somebody else already has.
BOOKED_ELSEWHERE = "Booked"

#: How full the diary already is, by how many days ahead the day is:
#: (up to and including this many days ahead, share of the grid taken).
OCCUPANCY_BY_LEAD: tuple[tuple[int, float], ...] = (
    (2, 0.85),
    (7, 0.70),
    (14, 0.55),
    (28, 0.40),
)

#: Beyond the last band: mostly open, with the odd follow-up already in.
FAR_OCCUPANCY = 0.25

#: Visits come in lengths, not in single grid squares: 15, 30, or 45 minutes.
_CHUNK_LENGTHS = (1, 2, 3)
_CHUNK_WEIGHTS = (3, 5, 2)


def occupancy_for(day: date, today: date) -> float:
    """The share of a day's grid that is booked before this line is called."""
    lead = (day - today).days
    for horizon, share in OCCUPANCY_BY_LEAD:
        if lead <= horizon:
            return share
    return FAR_OCCUPANCY


def recurring_label(practitioner_ref: str, start: datetime) -> str | None:
    """Why this clinician is not seeing patients at ``start``, if they are not."""
    moment = start.astimezone(CLINIC_TIMEZONE)
    for block in RECURRING_BLOCKS:
        if (
            block.weekday == moment.weekday()
            and block.applies_to(practitioner_ref)
            and block.starts <= moment.time() < block.ends
        ):
            return block.label
    return None


def _rng(practitioner_ref: str, day: date) -> random.Random:
    """Seeded from the clinician and the date, never the process.

    ``hash()`` is salted per process, which would give the deployed API a
    different diary every time it restarted.
    """
    digest = hashlib.sha256(f"{practitioner_ref}|{day.isoformat()}".encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _runs(starts: list[datetime]) -> list[list[datetime]]:
    """Split a day's grid into unbroken runs, so no visit straddles lunch."""
    step = timedelta(minutes=SLOT_GRID_MINUTES)
    runs: list[list[datetime]] = []
    for start in starts:
        if runs and start - runs[-1][-1] == step:
            runs[-1].append(start)
        else:
            runs.append([start])
    return runs


def taken_on(practitioner_ref: str, day: date, today: date) -> dict[datetime, str]:
    """Grid starts a clinician already has taken on ``day``, with the reason.

    Every chunk draws the same two numbers whatever the occupancy, so the
    chunks fall in the same places on every seed and only the threshold moves.
    That makes the fill monotonic: a slot booked when the day was three weeks
    off is still booked when it is three days off, which is how a diary
    behaves and why reseeding on a later morning never frees a time somebody
    was told was taken.
    """
    starts = grid_starts(day)
    taken: dict[datetime, str] = {}
    for start in starts:
        label = recurring_label(practitioner_ref, start)
        if label is not None:
            taken[start] = label

    rng = _rng(practitioner_ref, day)
    share = occupancy_for(day, today)
    for run in _runs(starts):
        cursor = 0
        while cursor < len(run):
            length = rng.choices(_CHUNK_LENGTHS, weights=_CHUNK_WEIGHTS)[0]
            booked = rng.random() < share
            if booked:
                for start in run[cursor : cursor + length]:
                    taken.setdefault(start, BOOKED_ELSEWHERE)
            cursor += length
    return taken


def prefilled_slots(
    days: Iterable[date],
    today: date,
    keep_free: Iterable[str] = (),
) -> dict[str, str]:
    """Slot ids already taken across ``days``, mapped to the reason.

    ``keep_free`` names slots the seed needs for itself, such as the standing
    demo appointment, which a random fill must not land on.
    """
    reserved = set(keep_free)
    taken: dict[str, str] = {}
    for practitioner in PRACTITIONERS:
        for day in days:
            for start, label in taken_on(practitioner.reference, day, today).items():
                slot_id = slot_id_for(practitioner.reference, start)
                if slot_id not in reserved:
                    taken[slot_id] = label
    return taken
