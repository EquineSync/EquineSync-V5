"""What the sample barn cannot show, and why.

A gap is something a screen is meant to show that no route of the app can
produce, or that only something the seed must not do can produce (a payment,
a call to an outside service, a platform administrator's step). Gaps are
listed here, never faked. A pack that is switched off in the target adds its
rows to the run's own report at run time; those are not repeated here.

``seen`` says how a gap is known: ``True`` when the seed met it against the
running app, ``False`` when it comes from reading the routes and is confirmed
by the change that builds the row.

Nothing here imports from the app.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

#: A gap that touches every screen a horse or a person appears on.
EVERY_ROW: Tuple[int, ...] = tuple(range(1, 21))


@dataclass(frozen=True)
class Gap:
    rows: Tuple[int, ...]
    what: str
    why: str
    seen: bool = False


GAPS: Tuple[Gap, ...] = (
    # ---- every screen -----------------------------------------------------------------------------------------
    Gap(EVERY_ROW, "Horses have no photo.",
        "No route uploads a horse's photo: the horse form's photo_url is a text field, and the document routes "
        "store documents, not a profile photo."),
    Gap((1, 4, 19), "A horse's markings are not shown.",
        "No route writes a horse's markings; the ledger reads the field and nothing sets it.", seen=True),
    Gap(EVERY_ROW, "After sign-in a groom, a trainer and an owner land on their role's profile form, not their home.",
        "The web app sends these roles to /role-intake until the account carries a completed flag, and no route "
        "sets one. The home screen opens by its own address."),
    Gap((1,), "The first barn's owner sees the manager's dashboard, and the barn's setup is not marked complete.",
        "Creating a barn makes its creator a barn_manager in that barn, and POST /onboarding/complete answers 403 "
        "to that role.", seen=True),
    Gap(EVERY_ROW, "Where the target gates barn owners on payment, the two barns' management screens answer 402.",
        "A barn made by sign-up is a self-serve barn; with PAYWALL_GATE_ROLES naming barn_owner it needs a paid or "
        "comped plan, and a comp is a platform administrator's step-up action."),
    Gap((5,), "The child rider has a profile under the guardian's account and no rider record for lessons.",
        "POST /riders refuses a rider with no age or date of birth, and the cast gives the child none; the staff "
        "route for a rider profile refuses an age under 13.", seen=True),
    # ---- by row -----------------------------------------------------------------------------------------------
    Gap((1,), "The manager's home has no occupancy, staff-on-shift or invoices-to-approve tiles.",
        "GET /dashboard/summary carries none of them; occupancy is on the stall board, shifts on the staff "
        "module, drafts on the billing page."),
    Gap((2,), "An update the app writes by itself exists only for a care plan change.",
        "Only POST /horse-ledger/{id}/care-plan-changes with notify_owner drafts an update; every other update is "
        "written by a person on POST /owner-updates."),
    Gap((5,), "No lesson package shows credits in use.",
        "A package purchase becomes active only through the payment provider's webhook."),
    Gap((5,), "A full or waitlisted lesson shows on the family's lessons page only.",
        "The trainer's calendar reads lessons; fullness and the waitlist belong to group lesson openings."),
    Gap((6,), "No AI proposal awaits review.",
        "A draft job is created only by a live call to the model provider, which the seed refuses."),
    Gap((7,), "No turnout incompatibility is flagged.",
        "The app has no compatibility rule: GET /facility-locations/capabilities says group restrictions are not "
        "checked.", seen=True),
    Gap((8,), "Farrier visits are not among the upcoming-care reminders, and there is no 60-day window.",
        "The health reminder types are vaccine, coggins, dental and deworming."),
    Gap((9,), "The medication page shows no initials for a dose given and no next dose.",
        "A dose is a completed task; the page has neither element."),
    Gap((10,), "A groom cannot claim open work on a handoff.",
        "Handoff reports are written by management; there is no claim route."),
    Gap((11,), "There is no shift swap request.",
        "The staff schedule module has shifts only."),
    Gap((12,), "The dry lot is recorded as a paddock.",
        "The app's kinds of place have a pasture and no dry lot (core/facility_locations.KINDS, and the setup "
        "form's own list). It keeps the building's name for it.", seen=True),
    Gap((1, 7, 12), "A horse that lives outdoors shows no place on the horse list, its profile or its ledger, and "
                    "is on neither the stall board nor the turnout board.",
        "Those screens read a horse's stall and turnout group, which such a horse does not have. Its place is "
        "on the location board, as a dated placement at its pasture or dry lot.", seen=True),
    Gap((12,), "Where FACILITY_FEATURES=locations is off, where a horse that lives outdoors lives is not recorded.",
        "The app's path for it is a dated placement at a location, and those routes answer 404 with the switch "
        "off. The seed does not put such a horse in a stall or write a place's name into a stall field."),
    Gap((13,), "A provider's visit list needs the provider's paid plan.",
        "The visit routes need the premium entitlement, which comes from a subscription.", seen=True),
    Gap((14,), "A provider's directory listing cannot be published, and a profile has no available times.",
        "Publishing a listing is a platform administrator's step-up action; the profile has no availability field."),
    Gap((17,), "An owner's request cannot end as approved.",
        "The care request decisions have no approved outcome; a change that follows is a care plan change."),
    Gap((18,), "The monthly summary is one snapshot, not three months side by side.",
        "GET /reports/backlog-dashboard returns the current figures only."),
    Gap((19,), "Imported records cannot include vet records.",
        "The import kinds do not include one."),
)


def for_row(row: int) -> List[Gap]:
    return [gap for gap in GAPS if row in gap.rows]


def lines() -> List[str]:
    """The gap list, one line per gap, for a report."""
    out = []
    for gap in GAPS:
        rows = "every row" if gap.rows == EVERY_ROW else "row" + ("s " if len(gap.rows) > 1 else " ") + ", ".join(
            str(row) for row in gap.rows)
        out.append(f"{rows}: {gap.what} {gap.why}" + ("" if gap.seen else " (from reading the routes)"))
    return out
