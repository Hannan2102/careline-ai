"""Oakwood Family Medicine - the fictional clinic.

Structured, deterministic clinic facts. Simple lookups ("are you open on
Saturday?") are answered from this table rather than from a model or a vector
store: it is faster, free, and cannot be wrong (docs/call-flows.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.schemas.domain import ClinicLocation, Practitioner, WorkingHours

#: All stored datetimes are timezone-aware UTC; clinic hours are expressed in
#: this zone and converted at the boundary, so a booking never drifts by an hour.
CLINIC_TIMEZONE = ZoneInfo("America/New_York")

CLINIC_NAME = "Oakwood Family Medicine"
CLINIC_DISPLAY_NAME = "CareLine AI at Oakwood Family Medicine"

#: What the caller hears before they have said anything.
#:
#: The agent speaks first for the same reason a receptionist does: a line that
#: opens in silence leaves the caller guessing whether it connected, and the
#: ones who guess wrong say "hello?" -- which carries no intent, so the first
#: real turn is wasted on a menu. Opening with the clinic's name also tells
#: someone who misdialled, before they have read out a date of birth.
#:
#: It says it is automated. That is not decoration: a caller who believes they
#: reached a person will ask a person's questions, and being told afterwards is
#: worse than being told now.
#:
#: It ends by asking whether the caller is already a patient, not "how can I
#: help?" (ADR 010). Every call that does anything needs identity first, and
#: the two answers lead to different identity steps -- verification against
#: the record, or registration. Asking up front means a new patient is never
#: put through a verification they cannot pass, and an existing one is never
#: asked whether they are new.
GREETING = (
    f"Thank you for calling {CLINIC_NAME}. "
    "You're speaking with CareLine, an automated assistant. "
    "Are you an existing patient, or are you new and would like to register?"
)

#: Monday=0 ... Sunday=6. Closed days are simply absent.
WORKING_DAYS: frozenset[int] = frozenset({0, 1, 2, 3, 4})

STANDARD_HOURS = WorkingHours(
    opens=time(8, 0),
    closes=time(17, 0),
    break_start=time(12, 0),
    break_end=time(13, 0),
)

#: Availability is computed on this grid; appointments round up to it
#: (docs/fhir-data-model.md).
SLOT_GRID_MINUTES = 15

CLINIC_LOCATION = ClinicLocation(
    reference="Location/loc-oakwood",
    name=CLINIC_NAME,
    address_line="1420 Oakwood Avenue, Suite 200",
    city="Riverton",
    state="OH",
    postal_code="45042",
    phone="(555) 019-2200",
)

PRACTITIONERS: tuple[Practitioner, ...] = (
    Practitioner(
        reference="Practitioner/prac-sarah-patel",
        given_name="Sarah",
        family_name="Patel",
        specialty="Family Medicine",
    ),
    Practitioner(
        reference="Practitioner/prac-michael-johnson",
        given_name="Michael",
        family_name="Johnson",
        specialty="Internal Medicine",
    ),
    Practitioner(
        reference="Practitioner/prac-emily-chen",
        given_name="Emily",
        family_name="Chen",
        specialty="Family Medicine",
    ),
)

PRACTITIONERS_BY_REF: dict[str, Practitioner] = {p.reference: p for p in PRACTITIONERS}


# --------------------------------------------------------------------------
# The clinic calendar
# --------------------------------------------------------------------------
#
# Weekdays alone are not a calendar. Without these, the agent offered
# Christmas morning to anyone who called on the 23rd, because the 25th was a
# Friday and Fridays are working days.


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The nth given weekday of a month; ``n=-1`` is the last one."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    following = date(year + month // 12, month % 12 + 1, 1)
    last = following - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    """A holiday on a weekend is taken on the nearest weekday, as US offices do."""
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def _holidays_in(year: int) -> dict[date, str]:
    """The days this clinic closes in a year, by rule rather than by date.

    Rules, so the calendar is right next year without anyone editing a list.
    """
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    return {
        _observed(date(year, 1, 1)): "New Year's Day",
        _nth_weekday(year, 1, 0, 3): "Martin Luther King Jr. Day",
        _nth_weekday(year, 2, 0, 3): "Presidents' Day",
        _nth_weekday(year, 5, 0, -1): "Memorial Day",
        _observed(date(year, 6, 19)): "Juneteenth",
        _observed(date(year, 7, 4)): "Independence Day",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        thanksgiving: "Thanksgiving",
        thanksgiving + timedelta(days=1): "the day after Thanksgiving",
        _observed(date(year, 12, 25)): "Christmas Day",
    }


@lru_cache(maxsize=16)
def clinic_holidays(year: int) -> dict[date, str]:
    """Closures falling in ``year``.

    Built from the neighbouring years as well, because an observed date can
    cross the boundary: New Year's Day 2028 is a Saturday, so the clinic is
    shut on Friday 31 December 2027.
    """
    found: dict[date, str] = {}
    for source in (year - 1, year, year + 1):
        found.update(_holidays_in(source))
    return {day: name for day, name in found.items() if day.year == year}


def holiday_on(day: date) -> str | None:
    """The holiday's name when the clinic is shut for one on ``day``."""
    return clinic_holidays(day.year).get(day)


@dataclass(frozen=True)
class RecurringBlock:
    """Standing time each week when a clinician does not see patients.

    Clinic-local times. ``practitioner_ref`` of ``None`` means everyone.
    """

    weekday: int
    starts: time
    ends: time
    label: str
    practitioner_ref: str | None = None

    def applies_to(self, practitioner_ref: str) -> bool:
        return self.practitioner_ref is None or self.practitioner_ref == practitioner_ref


#: What a real diary has and a generated grid does not: the parts of the week
#: each clinician spends elsewhere. They are why "can I see Dr. Chen on
#: Thursday morning?" has a real answer, and it is no.
RECURRING_BLOCKS: tuple[RecurringBlock, ...] = (
    RecurringBlock(0, time(8, 0), time(8, 30), "Team huddle"),
    RecurringBlock(2, time(13, 0), time(17, 0), "Admin afternoon", "Practitioner/prac-sarah-patel"),
    RecurringBlock(3, time(8, 0), time(12, 0), "Hospital rounds", "Practitioner/prac-emily-chen"),
    RecurringBlock(
        4, time(13, 0), time(17, 0), "Teaching afternoon", "Practitioner/prac-michael-johnson"
    ),
)


def schedule_ref_for(practitioner_ref: str) -> str:
    """Schedule id for a practitioner, e.g. 'Practitioner/prac-x' -> 'Schedule/sched-x'."""
    return "Schedule/sched-" + practitioner_ref.rsplit("prac-", 1)[-1]


def find_practitioner_by_name(name: str) -> Practitioner | None:
    """Resolve a spoken name ("Dr. Patel", "patel", "Sarah Patel") to a practitioner.

    Returns ``None`` when the name is absent or ambiguous -- the caller escalates
    rather than guessing which clinician was meant.
    """
    needle = name.lower().replace("dr.", "").replace("dr ", "").strip()
    if not needle:
        return None
    matches = [
        p
        for p in PRACTITIONERS
        if needle in p.family_name.lower() or needle in f"{p.given_name} {p.family_name}".lower()
    ]
    return matches[0] if len(matches) == 1 else None


# --------------------------------------------------------------------------
# FAQ knowledge -- deterministic, no RAG (see DEMO.md, docs/call-flows.md)
# --------------------------------------------------------------------------

ACCEPTED_INSURANCE: tuple[str, ...] = (
    "Blue Shield PPO (demo)",
    "Meridian Health HMO (demo)",
    "Statewide Medicaid (demo)",
    "Medicare Part B (demo)",
    "Oakwood Employee Plan (demo)",
)

CLINIC_FAQ: dict[str, str] = {
    "hours": (
        "We're open Monday through Friday, 8:00 AM to 5:00 PM, and closed on Saturday and Sunday, "
        "and on public holidays."
    ),
    "location": (
        f"We're at {CLINIC_LOCATION.address_line}, {CLINIC_LOCATION.city}, "
        f"{CLINIC_LOCATION.state} {CLINIC_LOCATION.postal_code}."
    ),
    "phone": f"Our main number is {CLINIC_LOCATION.phone}.",
    "parking": (
        "There's free patient parking in the lot behind the building, and the "
        "entrance is on the ground floor."
    ),
    "arrival_time": (
        "Please arrive about 15 minutes early, or 20 minutes if it's your first visit with us."
    ),
    "cancellation_policy": (
        "We ask for at least 24 hours' notice to cancel or reschedule so we can "
        "offer the time to someone else."
    ),
    "what_to_bring": (
        "Bring a photo ID, your insurance card, and a list of any medications "
        "you're currently taking."
    ),
    "new_patient_process": (
        "New patients get a 45-minute first visit. We'll take your details over "
        "the phone, and there's a short intake form to complete when you arrive."
    ),
    "insurance": "We accept " + ", ".join(ACCEPTED_INSURANCE) + ".",
    "billing": (
        "I can't quote what a visit will cost you, because that depends on your "
        "plan and your remaining deductible. Our front desk can check that "
        "against your cover and give you a figure before you come in."
    ),
    "providers": (
        "Our providers are "
        + ", ".join(f"{p.display_name} ({p.specialty})" for p in PRACTITIONERS)
        + "."
    ),
}

#: Spoken phrasings mapped to FAQ topics. Deliberately narrow: an unmatched
#: question escalates to the front desk instead of being improvised.
FAQ_TOPIC_ALIASES: dict[str, str] = {
    "hours": "hours",
    "open": "hours",
    # Nobody asks what time you "close" when they can ask what time you shut.
    "shut": "hours",
    "closing": "hours",
    "opening_hours": "hours",
    "weekend": "hours",
    "saturday": "hours",
    "sunday": "hours",
    # Questions about being open, not every sentence that names a holiday:
    # "can I book something after Christmas?" is a booking, and a bare
    # "christmas" alias would outscore "book" and answer it with the hours.
    "public_holiday": "hours",
    "holiday_hours": "hours",
    "open_on_holidays": "hours",
    "open_over_the_holidays": "hours",
    "open_on_christmas": "hours",
    "open_at_christmas": "hours",
    "open_over_christmas": "hours",
    "closed_on_christmas": "hours",
    "closed_at_christmas": "hours",
    "closed_over_christmas": "hours",
    "open_on_thanksgiving": "hours",
    "closed_on_thanksgiving": "hours",
    "open_on_new_year": "hours",
    "closed_on_new_year": "hours",
    "location": "location",
    "address": "location",
    "directions": "location",
    # Matching is substring-based, so an alias only fires on its exact letters:
    # "location" is not in "where are you located?", which left the single most
    # obvious phrasing of the question unanswered.
    "located": "location",
    "where_are_you": "location",
    "how_do_i_get_to_you": "location",
    "phone": "phone",
    "number": "phone",
    "parking": "parking",
    "arrival": "arrival_time",
    "arrival_time": "arrival_time",
    "early": "arrival_time",
    "cancel": "cancellation_policy",
    "cancellation": "cancellation_policy",
    "cancellation_policy": "cancellation_policy",
    # A question about the rule, not a request to apply it. Both contain the
    # word "cancel", and only the longer phrasings distinguish them -- so the
    # longer phrasings are written down. Without these, "how late can I
    # cancel?" cancelled an appointment.
    "late_can_i_cancel": "cancellation_policy",
    "notice_do_you_need": "cancellation_policy",
    "notice_do_i_have_to_give": "cancellation_policy",
    "if_i_cancel": "cancellation_policy",
    "bring": "what_to_bring",
    "what_to_bring": "what_to_bring",
    # Asking *about* becoming a patient, not asking to become one. The two
    # share their only distinctive words -- "new patient" is in both -- so what
    # separates them is that one of them is a question, and these aliases are
    # the question. They are longer than the `new_patient` intent phrase, which
    # is how they win it (agents/extraction.py, longest match wins).
    "new_patient_what": "new_patient_process",
    "new_patient_how": "new_patient_process",
    "as_a_new_patient": "new_patient_process",
    "new_patient_process": "new_patient_process",
    "new_patient_appointment_like": "new_patient_process",
    "insurance": "insurance",
    "coverage": "insurance",
    # Money, which is not the same question as which plans are accepted.
    # Deliberately narrow substrings: matching is `in`, not whole-word, so
    # "fee" would fire on "I feel dizzy" and "charge" on "discharge" -- both
    # clinical utterances, and neither a billing question.
    "copay": "billing",
    "co_pay": "billing",
    "deductible": "billing",
    "out_of_pocket": "billing",
    "how_much_will_it_cost": "billing",
    "how_much_does_it_cost": "billing",
    "how_much_will_this_cost": "billing",
    "how_much_do_you_charge": "billing",
    "cost_me": "billing",
    "the_cost": "billing",
    "how_much_is_a_visit": "billing",
    "how_much_for_a_visit": "billing",
    "how_much_does_a_visit": "billing",
    # "Charge" and "pay" are too short to match on their own -- "discharge",
    # "paying attention" -- so they are written with the words that make them
    # a question about money.
    "be_charged": "billing",
    "get_charged": "billing",
    "am_i_paying": "billing",
    "do_i_pay": "billing",
    "have_to_pay": "billing",
    "what_do_you_charge": "billing",
    "price": "billing",
    "billing": "billing",
    "my_bill": "billing",
    "insured": "insurance",
    "covered": "insurance",
    "insurer": "insurance",
    "in_network": "insurance",
    # The carrier as people say it, not as the plan is filed: nobody asks "do
    # you take Blue Shield PPO (demo)". These track ACCEPTED_INSURANCE above --
    # add the spoken form here when a plan is added there. A carrier we do not
    # accept matches nothing and ends up with the front desk, which is the
    # right place for it.
    "blue_shield": "insurance",
    "meridian": "insurance",
    "medicaid": "insurance",
    "medicare": "insurance",
    "employee_plan": "insurance",
    # Carriers we do *not* take, listed so that "do you take Aetna?" is
    # answered with the plans we do take rather than escalated to the front
    # desk. The answer names what is accepted, so appearing here claims
    # nothing: it only stops a reasonable question falling through.
    "aetna": "insurance",
    "cigna": "insurance",
    "humana": "insurance",
    "kaiser": "insurance",
    "anthem": "insurance",
    "united_healthcare": "insurance",
    "blue_cross": "insurance",
    "tricare": "insurance",
    "providers": "providers",
    "doctors": "providers",
}


def lookup_faq(topic: str) -> str | None:
    """Return the answer for a topic, or ``None`` if we do not have one."""
    key = topic.strip().lower().replace(" ", "_")
    canonical = FAQ_TOPIC_ALIASES.get(key, key)
    return CLINIC_FAQ.get(canonical)
