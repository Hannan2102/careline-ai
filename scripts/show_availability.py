#!/usr/bin/env python3
"""What the agent will offer on a call today, before you make the call.

Seeds an in-memory store exactly as the API does at startup -- the prefilled
diary, from today -- and prints, per working day, how many times each
clinician has free for a visit type, then the three offers the booking
workflow would make first.

    python scripts/show_availability.py
    python scripts/show_availability.py --type new_patient --days 21
    python scripts/show_availability.py --practitioner patel

Reads nothing from a running server: it reproduces the seed, which is
deterministic for a given date (app.ehr.diary).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config.clinic import (  # noqa: E402
    PRACTITIONERS,
    WORKING_DAYS,
    find_practitioner_by_name,
    holiday_on,
)
from app.ehr.memory_fhir import InMemoryFhirStore, MemoryFHIRProvider  # noqa: E402
from app.ehr.seeding import DEFAULT_DAYS_AHEAD, seed_memory_store  # noqa: E402
from app.schemas.domain import AppointmentType  # noqa: E402
from app.services.scheduling_service import SchedulingService  # noqa: E402
from app.utils.formatting import format_appointment, format_day, format_time  # noqa: E402
from app.utils.scheduling import clinic_date, date_range  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser(description="Preview the seeded diary.")
    parser.add_argument(
        "--type",
        default=AppointmentType.FOLLOW_UP.value,
        choices=[t.value for t in AppointmentType],
        help="Visit type, which fixes the duration (default: follow_up).",
    )
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS_AHEAD)
    parser.add_argument("--practitioner", default=None, help="e.g. 'patel' or 'Dr. Chen'.")
    args = parser.parse_args()

    appointment_type = AppointmentType(args.type)
    practitioner_ref = None
    if args.practitioner:
        practitioner = find_practitioner_by_name(args.practitioner)
        if practitioner is None:
            print(f"No single clinician matches {args.practitioner!r}.", file=sys.stderr)
            return 1
        practitioner_ref = practitioner.reference

    now = datetime.now(UTC)
    today = now.date()
    store = InMemoryFhirStore()
    await seed_memory_store(store, today=today, days_ahead=args.days, prefill_diary=True)
    ehr = MemoryFHIRProvider(store=store)

    start = today + timedelta(days=1)
    end = today + timedelta(days=args.days)
    slots = await ehr.get_available_slots(
        appointment_type, start, end, practitioner_ref=practitioner_ref, limit=100_000
    )

    per_day: dict[date, dict[str, list[datetime]]] = defaultdict(lambda: defaultdict(list))
    for slot in slots:
        per_day[clinic_date(slot.start)][slot.practitioner_name].append(slot.start)

    names = [
        p.display_name
        for p in PRACTITIONERS
        if practitioner_ref is None or p.reference == practitioner_ref
    ]
    print(
        f"{appointment_type.display} ({appointment_type.duration_minutes} min), "
        f"{start} .. {end}. Free start times per clinician:\n"
    )
    print(f"  {'':<24}" + "".join(f"{name:>22}" for name in names))
    for day in date_range(start, end):
        if day.weekday() not in WORKING_DAYS:
            continue
        label = format_day(datetime(day.year, day.month, day.day, 17, tzinfo=UTC))
        holiday = holiday_on(day)
        if holiday:
            print(f"  {label:<24}  closed: {holiday}")
            continue
        cells = []
        for name in names:
            times = per_day[day][name]
            cells.append(f"{len(times):>3} from {format_time(times[0])}" if times else "full")
        print(f"  {label:<24}" + "".join(f"{cell:>22}" for cell in cells))

    offers = await SchedulingService(ehr).find_offers(
        appointment_type,
        start_date=start,
        end_date=start + timedelta(days=14),
        practitioner_ref=practitioner_ref,
        now=now,
    )
    print("\nThe agent's first offers:")
    for index, offer in enumerate(offers, start=1):
        print(f"  {index}) {format_appointment(offer.start, offer.practitioner_name)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
