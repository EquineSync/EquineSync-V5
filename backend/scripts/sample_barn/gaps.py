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
from typing import List, Optional, Tuple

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
    Gap((1, 4), "A horse's nicknames and personality are not shown.",
        "The horse form has one barn name and no field for further nicknames or for a personality. The nearest "
        "fields are warnings (behavior_flags, drawn as warning pills) and the care profile's staff-only handling "
        "notes; a personality is neither."),
    Gap((4,), "A horse's care quirk is shown to the barn's staff only, and only where staff notes are on.",
        "The quirk is one staff note on the horse (POST /horses/{id}/staff-notes), shown on the ledger's care tab. "
        "The app keeps staff notes from the owner side and mounts the routes only where CARE_STAFF_NOTES_ENABLED "
        "is on; where it is off the run counts the quirks and writes none. A quirk is never written to the care "
        "profile or to a care item.", seen=True),
    Gap(EVERY_ROW, "After sign-in a groom, a trainer and an owner land on their role's profile form, not their home.",
        "The web app sends these roles to /role-intake until the account carries a completed flag, and no route "
        "sets one. The home screen opens by its own address."),
    Gap((1,), "The first barn's owner sees the manager's dashboard, and the barn's setup is not marked complete.",
        "Creating a barn makes its creator a barn_manager in that barn, and POST /onboarding/complete answers 403 "
        "to that role.", seen=True),
    # ---- by row -----------------------------------------------------------------------------------------------
    Gap((1,), "The manager's home has no occupancy, staff-on-shift or invoices-to-approve tiles.",
        "GET /dashboard/summary carries none of them; occupancy is on the stall board, shifts on the staff "
        "module, drafts on the billing page."),
    Gap((2,), "An update the app writes by itself exists only for a care plan change.",
        "Only POST /horse-ledger/{id}/care-plan-changes with notify_owner drafts an update; every other update is "
        "written by a person on POST /owner-updates."),
    Gap((2,), "Every update in an owner's feed carries the day the seed ran.",
        "The app dates an update when it is published; POST /owner-updates has no field for an earlier day.",
        seen=True),
    Gap((3,), "A feed that falls due after the seed has run is not ticked off, and goes overdue as the day passes.",
        "The seed ticks off the feeds the board already calls overdue when it runs; later work is done by a "
        "person. Seed shortly before a capture.", seen=True),
    Gap((4,), "Activity & History lists a farrier visit older than thirty days under the day the seed ran.",
        "The list believes a reported time only within thirty days of the entry. The farrier history and the "
        "vet records carry each visit's own date.", seen=True),
    Gap((4,), "A passport shows no microchip, registry number or date of birth.",
        "The cast carries none of them, and an identity is not invented.", seen=True),
    Gap((4,), "The sale shows the listing and the move to the second barn waiting for that barn; no change of "
              "owner.",
        "POST /horse-transfers needs the current owner to start it from their own account and a buyer with an "
        "owner's account to accept it; a cast with no buyer cannot produce one."),
    Gap((5,), "No lesson package is shown in use, and the family's package shop is left out.",
        "A package purchase becomes active only through the payment provider's webhook or a platform "
        "administrator's resync, and the seed does neither; the shop is a checkout screen, and the seed writes no "
        "plan, price or checkout."),
    Gap((5,), "The group lesson is full, with one rider waitlisted, on its next date after the seed ran, and a "
              "family sees it so only until the opening's notice before that date starts.",
        "Only a family may join a group date or its waitlist, and only a date still ahead by the app's clock and "
        "outside the opening's notice (the app's default, 24 hours). A family's group lessons list a date only "
        "while it is outside that notice, so the full date leaves that list 24 hours before it starts; staff see "
        "both counts on the opening's roster for that date. Seed shortly before a capture.", seen=True),
    Gap((5,), "The show is a training event; the Shows page is not seeded.",
        "The Shows page keeps free-text records, with no entries, ride times, hauling or costs; the training event "
        "has them all."),
    Gap((5,), "The show's cost estimate is left out: no prices on screen.",
        "The sample barn's screens carry no amounts, so the estimate is not built and its panel is not among the "
        "screens checked."),
    Gap((5,), "A minor rider is not entered in the show.",
        "The app enters a minor once a current guardian with event-signup authority has given consent for that "
        "event; the seed records a guardian's consent for the lesson workflow only, so this is the seed's limit, "
        "not the app's."),
    Gap((5,), "A rider with no horse of their own rides lessons on no named horse, and is not entered in the show.",
        "The cast names no school horse. The app would enter a rider on no horse or on another horse of the "
        "barn; the seed enters riders on their own horses, so this is the seed's choice, not the app's limit."),
    Gap((5,), "A child the app bands under 13 has no lessons, and their profile carries no age band.",
        "The staff route for a rider's profile refuses the under-13 band (422), so the profile is made with none, "
        "and the lesson route's guardian gate refuses a minor whose band it cannot read "
        "(core/minor_safety.guardian_minor_workflow_gate). The seed sends the file's age, no date of birth and never "
        "another age. The child still gets a rider record, and the run's report says so."),
    Gap((6,), "No AI proposal awaits review.",
        "A lesson change proposal needs a draft job, and a draft job is made only by a live call to the model "
        "provider, which the seed never makes and never writes around. The automation drafts are templates, not "
        "AI, and do not stand in for it. At capture it could only be made by hand on staging, if at all."),
    Gap((7,), "Every meal a barn describes is listed on every horse's feed page, a horse's own meals among them.",
        "A horse whose feed the cast gives gets feed templates of its own, in the file's words, and the app's "
        "feed templates belong to the barn: GET /horses/{id}/feed lists them all, each on or off for that "
        "horse.", seen=True),
    Gap((7,), "The turnout board names an outdoor place by its text, and day or night by the hours.",
        "A turnout block's pasture is free text, not a link to the location, and it has no day-or-night field; "
        "the horse's own turnout_schedule holds day or night.", seen=True),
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
    Gap((15,), "No conversation with an owner whose child the app bands under 13.",
        "The app's minor-safety gate for messages refuses a message that reaches a guardian's account where the "
        "child it holds a profile for is banded under 13 (403 COMMUNICATION_BLOCKED). That conversation stops at the "
        "refusal, and the run's report says how many stopped.", seen=True),
    Gap((16,), "No invoice is drafted for an owner, so none is paid or overdue.",
        "The app bills only a payer whose adult age it holds, and it takes that only as a date of birth "
        "(POST /billing/age-confirmation, or at sign-up), which the seed never sends. A draft made from recorded "
        "work comes from the AI drafting lane, which calls a model."),
    Gap((17,), "An owner's request cannot end as approved.",
        "The care request decisions have no approved outcome; a change that follows is a care plan change."),
    Gap((18,), "The monthly summary is one snapshot, not three months side by side.",
        "GET /reports/backlog-dashboard returns the current figures only."),
    Gap((19,), "Imported records cannot include vet records.",
        "The import kinds do not include one."),
)


# ---- payment before access ----------------------------------------------------------------------------------
#
# Where the target's PAYWALL_GATE_ROLES names barn_owner, the app asks for payment before access
# (core/paywall_gate). The seed never pays, never comps a plan, never changes a setting and never signs in as a
# platform administrator, so on such a target the two barns cannot be made until their makers have a plan: the
# first run signs the makers up and stops at the barns' creation, naming them. Once a platform administrator has
# given each a plan, outside the seed, the next run carries on, and a refresh keeps the accounts and the barns
# (kept.py). What follows is what each kind of sample person meets, as tests/test_sample_barn_gate.py measured it
# with the setting naming barn_owner, horse_owner and trainer; that test holds these lines to the app's answers.

#: The setting that turns the gate on for barn owners.
GATE_SETTING = "PAYWALL_GATE_ROLES"
#: The gate's refusal: the status and the code.
PAYMENT_REQUIRED = (402, "payment_required")


@dataclass(frozen=True)
class GateLine:
    """One kind of sample person under the gate.

    ``roles`` are the cast roles of that kind. ``from_empty`` is the step the app refuses on a target with no
    sample barn yet, as (step, status, code), or None when the person is never reached. ``where_the_barn_exists``
    is what the reads behind their screens answer where the barn was made before the gate went on and has no
    plan: (status, code), or None when they are let in. ``open_path`` is the way the gate leaves open for that
    kind of person, and ``seed_can`` says whether the seed makes them that way.
    """
    roles: Tuple[str, ...]
    who: str
    from_empty: Optional[Tuple[str, int, str]]
    where_the_barn_exists: Optional[Tuple[int, str]]
    open_path: str
    seed_can: str


GATE: Tuple[GateLine, ...] = (
    GateLine(("barn_owner", "second_barn_manager"), "a person who creates a barn (the first barn's owner, the "
                                                    "second barn's manager)",
             ("POST /barn-access/create",) + PAYMENT_REQUIRED, PAYMENT_REQUIRED,
             "None by sign-up alone. The sign-up itself is accepted with no plan named and records the role's own "
             "paid plan with payment pending; the account can sign in and read its own account and its "
             "barn-access page. The barn can be made once a plan is in force on the account: a payment, or a "
             "platform administrator's comp (of the person's plan, which makes the account's own workspace, then "
             "of a barn plan on that workspace). Making the barn moves the plan onto it.",
             "Not alone. The first run signs them up, stops cleanly at this step having written nothing past it, "
             "and names them by slot and role; it never pays, comps a plan or acts as a platform administrator. Once a "
             "platform administrator has given each a plan, the next run signs them in, makes the barns and "
             "carries on. A refresh keeps their accounts and barns, so later runs need no new plan; teardown --all "
             "removes them, and a run after it needs a new plan for each."),
    GateLine(("barn_manager",), "a manager the barn invites",
             None, PAYMENT_REQUIRED,
             "Invitation: an invited account is not a sign-up the gate covers. But everyone who manages a barn "
             "made by sign-up is refused until that barn has a plan.",
             "Yes, by invitation, once the barn exists; their screens stay refused while the barn has no plan."),
    GateLine(("barn_staff", "trainer", "horse_owner", "provider_vet", "provider_farrier"),
             "staff, a trainer, an owner and a provider the barn invites",
             None, None,
             "Invitation: a person the barn invites is not gated, with or without a plan on the barn.",
             "Yes, by invitation, which is how the seed makes them; they need the barn to exist to be invited."),
)

#: What else was measured, beyond the kinds of sample person.
GATE_NOTES: Tuple[str, ...] = (
    "Sign-up under the gate, for a barn owner, a horse owner and a trainer alike: naming the free plan answers "
    "422 (plan_required); naming no plan is accepted. Before anything is paid, every route asked but the "
    "account's own and its barn-access page answers 402 (payment_required).",
    "A horse owner or a trainer who signed up cannot create a barn at all while the gate names barn owners: "
    "POST /barn-access/create answers 403 (horse_owner_cannot_create_barn, trainer_cannot_create_barn). The seed "
    "signs nobody up in those roles.",
    "An owner the barn keeps on record and a child rider's profile have no account, so the gate asks them "
    "nothing; they are made in the manager's session, which is refused where the barn's management is.",
    "Measured in a test only, never done by the seed: a platform administrator's comp of a barn plan that names "
    "the barn owner's own workspace before any barn exists answers 404 (comp_target_missing), naming the person "
    "answers 422 (comp_target), and the barn's creation then still answers 402 (payment_required). Once that "
    "workspace exists (a checkout or a comp of a person's plan makes it) the comp is accepted, the barn can be "
    "made, and the plan moves to the barn.",
)


def gate_line(role: str) -> GateLine:
    """The gate's line for a cast role."""
    for line in GATE:
        if role in line.roles:
            return line
    raise KeyError(role)


def gate_lines() -> List[str]:
    """Payment before access, one line per kind of sample person, then what else was measured."""
    out = []
    for line in GATE:
        if line.from_empty:
            step, status, code = line.from_empty
            empty = f"On a target with no sample barn yet, {step} answers {status} ({code})."
        else:
            empty = "On a target with no sample barn yet they are not reached: there is no barn to invite them to."
        if line.where_the_barn_exists:
            status, code = line.where_the_barn_exists
            existing = (f"Where the barn was made before the gate and has no plan, every read behind their "
                        f"screens answers {status} ({code}).")
        else:
            existing = "Where the barn was made before the gate and has no plan, they are let in."
        out.append(f"{line.who}: {empty} {existing} Path left open: {line.open_path} Can the seed make them that "
                   f"way: {line.seed_can}")
    return out + list(GATE_NOTES)


def for_row(row: int) -> List[Gap]:
    return [gap for gap in GAPS if row in gap.rows]


def lines() -> List[str]:
    """The gap list, one line per gap, for a report."""
    out = []
    for gap in GAPS:
        rows = "every row" if gap.rows == EVERY_ROW else "row" + ("s " if len(gap.rows) > 1 else " ") + ", ".join(
            str(row) for row in gap.rows)
        out.append(f"{rows}: {gap.what} {gap.why}" + ("" if gap.seen else " (from reading the routes)"))
    out.append(f"every row, where the target's {GATE_SETTING} names barn_owner (payment before access):")
    out.extend(f"  {line}" for line in gate_lines())
    return out
