"""Synthetic data seeding.

One dataset definition, loaded into whichever provider is configured, so the
in-memory store and HAPI hold the *same* resources -- that is what stops the
two providers from quietly diverging (ADR 001).

Everything here is fictional. See synthetic-data/README.md.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from app.config.clinic import CLINIC_TIMEZONE, PRACTITIONERS
from app.ehr.base import EHRConflictError, EHRNotFoundError
from app.ehr.diary import prefilled_slots
from app.ehr.local_fhir import LocalFHIRProvider, build_seed_bundles
from app.ehr.memory_fhir import InMemoryFhirStore, MemoryFHIRProvider, build_slot_resources
from app.fhir.client import FhirClient
from app.fhir.mappings import is_runtime_patient
from app.fhir.models import FhirResource
from app.schemas.domain import AppointmentType
from app.utils.scheduling import covering_grid_starts, is_working_day, slot_id_for

#: repo_root/synthetic-data/fhir/curated
CURATED_DIR = Path(__file__).resolve().parents[3] / "synthetic-data" / "fhir" / "curated"

#: Six weeks: "sometime next month" has to have an answer, and the booking
#: workflow's widened search (45 days) should not run past the diary's end.
DEFAULT_DAYS_AHEAD = 42

#: A pre-booked appointment so "when is my appointment?", cancellation, and
#: rescheduling demos have something to work with from a fresh seed.
DEMO_APPOINTMENT_PATIENT = "Patient/demo-john-smith"
DEMO_APPOINTMENT_PRACTITIONER = "Practitioner/prac-sarah-patel"
DEMO_APPOINTMENT_TYPE = AppointmentType.DIABETES_FOLLOW_UP
#: Clinic-local, so it is 9:00 AM in January as well as in September. It was
#: a fixed UTC hour, which put the appointment at 8:00 AM all winter.
DEMO_APPOINTMENT_LOCAL_TIME = time(9, 0)


def load_curated_resources(curated_dir: Path | None = None) -> list[FhirResource]:
    """Read the committed curated FHIR resources."""
    directory = curated_dir or CURATED_DIR
    if not directory.is_dir():
        raise FileNotFoundError(f"curated FHIR directory not found: {directory}")

    resources: list[FhirResource] = []
    for path in sorted(directory.glob("*.json")):
        payload = json.loads(path.read_text())
        if not isinstance(payload, list):
            raise ValueError(f"{path} must contain a JSON array of FHIR resources")
        # '_comment' keys document deliberate fixtures; strip them before load.
        resources.extend({k: v for k, v in r.items() if k != "_comment"} for r in payload)
    return resources


def upcoming_days(days_ahead: int = DEFAULT_DAYS_AHEAD, today: date | None = None) -> list[date]:
    """Working days from tomorrow onward.

    Slots start tomorrow so a demo never offers an appointment in the past.
    """
    start = (today or datetime.now(UTC).date()) + timedelta(days=1)
    return [
        day for day in (start + timedelta(days=n) for n in range(days_ahead)) if is_working_day(day)
    ]


def build_dataset(
    days_ahead: int = DEFAULT_DAYS_AHEAD,
    today: date | None = None,
    curated_dir: Path | None = None,
    prefill_diary: bool = False,
) -> list[FhirResource]:
    """Curated clinic and patients, plus generated slots.

    With ``prefill_diary`` the slots look like a working clinic's: standing
    non-clinic time and bookings made elsewhere are already taken
    (``app.ehr.diary``). Without it every slot is free, which is what the
    tests want -- a first offer they can name without simulating a diary.
    """
    days = upcoming_days(days_ahead, today)
    taken = (
        prefilled_slots(
            days,
            today=today or datetime.now(UTC).date(),
            keep_free=_demo_appointment_slot_ids(today),
        )
        if prefill_diary
        else None
    )
    return load_curated_resources(curated_dir) + build_slot_resources(days, taken)


def _demo_appointment_start(today: date | None = None) -> datetime | None:
    """When the pre-booked demo appointment starts: Dr. Patel, 09:00, soon."""
    for day in upcoming_days(7, today):
        return datetime.combine(
            day, DEMO_APPOINTMENT_LOCAL_TIME, tzinfo=CLINIC_TIMEZONE
        ).astimezone(UTC)
    return None


def _demo_appointment_slot_id(today: date | None = None) -> str | None:
    """Slot id for the pre-booked demo appointment."""
    start = _demo_appointment_start(today)
    return slot_id_for(DEMO_APPOINTMENT_PRACTITIONER, start) if start else None


def _demo_appointment_slot_ids(today: date | None = None) -> list[str]:
    """Every grid slot the demo appointment needs, kept clear of the diary fill."""
    start = _demo_appointment_start(today)
    if start is None:
        return []
    return [
        slot_id_for(DEMO_APPOINTMENT_PRACTITIONER, grid_start)
        for grid_start in covering_grid_starts(start, DEMO_APPOINTMENT_TYPE.duration_minutes)
    ]


async def _book_demo_appointment(
    provider: MemoryFHIRProvider | LocalFHIRProvider, today: date | None = None
) -> int:
    """Book the standing demo appointment. Returns 1 if booked, 0 otherwise."""
    slot_id = _demo_appointment_slot_id(today)
    if slot_id is None:
        return 0
    try:
        await provider.book_appointment(
            patient_ref=DEMO_APPOINTMENT_PATIENT,
            slot_id=slot_id,
            appointment_type=DEMO_APPOINTMENT_TYPE,
            reason="Diabetes follow-up",
        )
    except (EHRConflictError, EHRNotFoundError):
        # Already seeded, or the slot is taken. Seeding stays idempotent.
        return 0
    return 1


async def seed_memory_store(
    store: InMemoryFhirStore,
    days_ahead: int = DEFAULT_DAYS_AHEAD,
    today: date | None = None,
    reset: bool = True,
    prefill_diary: bool = False,
) -> dict[str, int]:
    """Load the dataset into an in-memory store. Returns a resource-count summary."""
    if reset:
        store.clear()
    store.put_all(build_dataset(days_ahead, today, prefill_diary=prefill_diary))
    provider = MemoryFHIRProvider(store=store)
    booked = await _book_demo_appointment(provider, today)
    summary = dict(store.summary)
    summary["_demo_appointments_booked"] = booked
    return summary


async def seed_fhir_server(
    client: FhirClient,
    days_ahead: int = DEFAULT_DAYS_AHEAD,
    today: date | None = None,
    prefill_diary: bool = False,
) -> dict[str, int]:
    """Load the dataset into a FHIR server via transaction bundles.

    Uses conditional PUT at known ids, so re-running updates in place rather
    than creating duplicates.
    """
    resources = build_dataset(days_ahead, today, prefill_diary=prefill_diary)
    bundles = build_seed_bundles(resources)
    for bundle in bundles:
        await client.transaction(bundle)

    provider = LocalFHIRProvider(client)
    booked = await _book_demo_appointment(provider, today)

    summary: dict[str, int] = {}
    for resource in resources:
        summary[resource["resourceType"]] = summary.get(resource["resourceType"], 0) + 1
    summary["_bundles_sent"] = len(bundles)
    summary["_demo_appointments_booked"] = booked
    return summary


async def reset_fhir_server(
    client: FhirClient,
    days_ahead: int = DEFAULT_DAYS_AHEAD,
    today: date | None = None,
    prefill_diary: bool = False,
) -> dict[str, int]:
    """Return a FHIR server to the freshly-seeded state.

    Removes appointments left by earlier runs, then reseeds -- which rewrites
    every Slot back to ``free``. Cheaper and less disruptive than destroying the
    database volume, and it makes demos and integration tests reproducible.
    """
    # Appointments first: a Patient cannot be removed while referenced.
    await client.delete_matching("Appointment", {"status": "booked,cancelled,fulfilled,noshow"})

    # Then patients registered at runtime, so a previous run's "new patient"
    # does not linger and turn a later lookup into a duplicate match. Selected
    # by id prefix rather than by identifier, so records written before the
    # identifier existed are cleaned up too.
    for resource in await client.search("Patient", {"_count": "500"}):
        if is_runtime_patient(str(resource["id"])):
            await client.delete("Patient", str(resource["id"]))

    # Re-seeding rewrites a few thousand Slot resources, which is wasteful
    # when a test dirtied three of them. Free the busy ones instead, and fall
    # back to a full seed only when the dataset is absent or covers the wrong
    # dates. Only `busy` is freed: a prefilled diary's `busy-unavailable` time
    # was never held by an appointment here (app.ehr.diary).
    if await _dataset_is_current(client, today):
        busy = await client.search("Slot", {"status": "busy", "_count": "1000"})
        for slot in busy:
            slot["status"] = "free"
            await client.update(slot)
        booked = await _book_demo_appointment(LocalFHIRProvider(client), today)
        # Counts only, so the summary type stays uniform with a full seed.
        return {
            "Slot_freed": len(busy),
            "_demo_appointments_booked": booked,
            "_full_seed": 0,
        }

    return await seed_fhir_server(
        client, days_ahead=days_ahead, today=today, prefill_diary=prefill_diary
    )


async def _dataset_is_current(client: FhirClient, today: date | None) -> bool:
    """Whether the server already holds this dataset for these dates.

    Probes the curated patient and the slot the demo appointment needs: if both
    are present, the grid was generated for the same window.
    """
    if await client.try_read("Patient", "demo-john-smith") is None:
        return False
    probe = _demo_appointment_slot_id(today)
    return probe is not None and await client.try_read("Slot", probe) is not None


def dataset_report(
    days_ahead: int = DEFAULT_DAYS_AHEAD,
    today: date | None = None,
    prefill_diary: bool = False,
) -> str:
    """Human-readable summary, used by the seed script and tests."""
    resources = build_dataset(days_ahead, today, prefill_diary=prefill_diary)
    counts: dict[str, int] = {}
    for resource in resources:
        counts[resource["resourceType"]] = counts.get(resource["resourceType"], 0) + 1
    lines = [f"{count:>6}  {name}" for name, count in sorted(counts.items())]
    days = upcoming_days(days_ahead, today)
    lines.append(f"{len(days):>6}  working days ({days[0]} .. {days[-1]})" if days else "no days")
    lines.append(f"{len(PRACTITIONERS):>6}  practitioners")
    return "\n".join(lines)
