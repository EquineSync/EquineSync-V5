"""The people, the two barns and the sign-ins.

Every account comes to exist the way the app makes one:

- the first barn's owner signs up on the public sign-up route and creates the
  barn; the second barn's manager does the same for the second barn. One
  function, ``barn_and_owner``, hands back each barn and its owner's session,
  and nothing after it depends on how the barn came to exist;
- everyone else who signs in is invited by the first barn's creator and
  accepts the invitation with the link from the letter the app would have
  mailed (the letter is held in memory, never sent);
- an owner who does not sign in is an owner record the barn keeps;
- a child rider is a rider profile the barn makes, linked to the guardian's
  account. The child has no account, no address and no sign-in.

Nobody is counted: who there is, and how each arrives, is read from the cast.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from scripts.sample_barn import cast as casting
from scripts.sample_barn import sends
from scripts.sample_barn.driver import StepFailed

NAME = "people"
ROWS = (1,)
PARTS = ()
PRODUCTION_BRANCHES = (
    "POST /invites: outside production, and only where no mail service is configured, the answer also carries "
    "the invitation link (dev_accept_url). The seed never reads it: it takes the link from the letter the app "
    "composes, which both branches compose. The stored rows are the same.",
)
SWITCHES = ()

#: The sign-up's closed vocabularies (core/signup_requirements).
FACILITY_ROLE = "owner"
SECOND_FACILITY_ROLE = "manager"
FACILITY_TYPE = "boarding"
#: How a guardian is related to the child they stand for (routes/student_guardians).
GUARDIAN_RELATIONSHIP = "guardian"


def _token_in(link: Optional[str]) -> Optional[str]:
    """The one-time token a mailed link carries."""
    if not link:
        return None
    values = parse_qs(urlparse(link).query).get("token")
    return values[0] if values else None


def _letter_link(run, person, template: str, variable: str) -> Optional[str]:
    letter = run.held.last_letter(person.email, template) if run.held is not None else None
    return _token_in((letter or {}).get("variables", {}).get(variable))


def _quiet(session) -> None:
    """Notices reach this person in the app only (``sends.QUIET_PREFERENCES``)."""
    session.put("/notifications/preferences", sends.QUIET_PREFERENCES)


def _sign_in(run, person):
    session = run.driver.sign_in(person.key, person.email, run.password(person.key))
    run.made["people"][person.key] = session.user_id
    return session


def where(cast, person) -> Tuple[str, str]:
    """The country and state a sample person gives where the app asks for
    their own. The cast carries each barn's and nobody else's, so: the
    person who creates the second barn gives the second barn's, and every
    other sample person gives the first barn's. This is the one place that
    says so."""
    if person.arrives == casting.CREATES_SECOND_BARN:
        return cast.second_country, cast.second_state
    return cast.country, cast.state


def sign_up(run, person, barn_name: str, address: str, facility_role: str) -> None:
    """``person`` signs up on the public route as a barn's owner, naming no plan, and follows the
    address-confirmation link where the app mails one. Every value the sign-up requires is the cast's
    (``cast.check`` stops the run before any write where the file lacks one)."""
    cast = run.cast
    country, state = where(cast, person)
    run.driver.call("POST", "/auth/signup", {
        "email": person.email, "password": run.password(person.key), "full_name": person.display_name,
        "phone": person.phone, "country": country, "state": state,
        "accept_terms": True, "accept_privacy": True, "role": "barn_owner",
        "profile": {"facility_name": barn_name, "facility_address": address, "facility_role": facility_role},
    })
    # Where the app mails a confirmation link, follow it, as the person would.
    token = _letter_link(run, person, "verify_email", "verify_url")
    if token:
        run.driver.call("POST", "/auth/verify-email", {"token": token})
    else:
        run.note("The app sent no address-confirmation letter in this environment, so the people who signed up "
                 "have unconfirmed addresses.")


def open_barn(run, person, barn_name: str) -> Tuple[str, Any]:
    """``person``, who has signed up, creates ``barn_name``. Returns the barn's id and the person's session in
    it. Creating the barn is the first thing the account does: where the target asks for payment before
    access it is the step the app refuses, so a run that stops names it."""
    session = run.driver.sign_in(person.key, person.email, run.password(person.key))
    barn = session.post("/barn-access/create", {"name": barn_name, "facility_type": FACILITY_TYPE,
                                                "timezone": run.cast.time_zone})
    # The new session carries the barn.
    return barn["barn"]["id"], run.driver.sign_in(person.key, person.email, run.password(person.key))


def barn_and_owner(run, person, barn_name: str, address: str, facility_role: str) -> Tuple[str, Any]:
    """A barn, and its owner signed in to it: the barn's id and the owner's session.

    This is the one place that says how a barn comes to exist. Today the person signs up on the public route
    and creates the barn, which is the only way the app's own routes make one without a payment, a comp or a
    platform administrator. Nothing after this function depends on that: ``build`` and every later pack use
    only the id and the session handed back."""
    sign_up(run, person, barn_name, address, facility_role)
    return open_barn(run, person, barn_name)


def _barn(run, slot: str, person, barn_name: str, address: str, facility_role: str):
    """Take a barn and its owner's session from ``barn_and_owner`` and record them for the packs."""
    barn_id, session = barn_and_owner(run, person, barn_name, address, facility_role)
    run.driver.hold(person.key, session)
    run.made["barns"][slot] = barn_id
    run.made["people"][person.key] = session.user_id
    _quiet(session)
    return session


def _letters_composed(run) -> None:
    """Wait for the letters the app composes once its answer has gone. Under one of its switches
    (``COMMS_FEATURES=minor_sender_policy``) an invitation's letter is composed only then, by a task the app
    keeps and waits for with ``core.invite_holds.drain``. With the switch off there is nothing to wait for."""
    from core import invite_holds

    run.driver.client.portal.call(invite_holds.drain)


def _invite(run, lead, person) -> None:
    lead.post("/invites", {"email": person.email, "full_name": person.display_name, "role": person.app_role})
    _letters_composed(run)
    token = _letter_link(run, person, "onboarding_invite", "accept_url")
    if not token:
        raise StepFailed("POST", "/invites", 200, "the invitation letter carried no link")
    run.driver.call("POST", "/invites/accept", {"token": token, "password": run.password(person.key),
                                                "full_name": person.display_name})
    _quiet(_sign_in(run, person))


def _owner_record(run, keeper, person) -> None:
    body = {"full_name": person.display_name}
    if person.email:
        body["email"] = person.email
    if person.phone:
        body["phone"] = person.phone
    run.made["owner_records"][person.key] = keeper.post("/owners", body)["id"]


def age_band(person) -> Optional[str]:
    """The age band the app gives ``person``'s age (``core.rider_access.minor_status_for_rider_fields``), or None
    where the cast gives no age: only a person who rides carries one."""
    if person.age is None:
        return None
    from core.rider_access import minor_status_for_rider_fields

    return minor_status_for_rider_fields(person.age, None)


#: The band the staff route for a rider's profile refuses: no profile is made for a rider under 13 that way
#: (``routes/student_guardians.py``).
UNDER_13 = "under_13"


def _guarded_rider(run, keeper, person) -> None:
    """A child rider's profile, linked to the guardian's account. Where the cast gives the child an age, the
    profile carries the app's band for it, which the lesson guard reads; the profile route takes a band, not an
    age, and no date of birth is sent. Under 13 the route refuses the band, so the profile is made without one,
    as the route's own answer says to."""
    body = {"display_name": person.display_name}
    band = age_band(person)
    if band is not None and band != UNDER_13:
        body["minor_status"] = band
    profile: Mapping[str, Any] = keeper.post("/student-profiles", body)
    keeper.post(f"/student-profiles/{profile['id']}/guardian-links", {
        "guardian_user_id": run.made["people"][person.guardian], "relationship": GUARDIAN_RELATIONSHIP})
    run.made["students"][person.key] = profile["id"]


def build(run) -> None:
    cast = run.cast
    for slot in ("barns", "people", "owner_records", "students"):
        run.made.setdefault(slot, {})

    creator = cast.arriving(casting.CREATES_FIRST_BARN)[0]
    lead = _barn(run, "first", creator, cast.barn_name, cast.address, FACILITY_ROLE)
    run.made["lead"] = creator.key

    for person in cast.arriving(casting.INVITED):
        _invite(run, lead, person)
    # Day-to-day records are the manager's work where the cast has one.
    managers = [person.key for person in cast.people if person.role == "barn_manager" and person.signs_in]
    run.made["keeper"] = managers[0] if managers else creator.key
    keeper = run.driver.as_(run.made["keeper"])

    for person in cast.arriving(casting.OWNER_RECORD):
        _owner_record(run, keeper, person)
    for person in cast.arriving(casting.GUARDED_RIDER):
        _guarded_rider(run, keeper, person)

    second = cast.arriving(casting.CREATES_SECOND_BARN)[0]
    _barn(run, "second", second, cast.second_barn_name, cast.second_address, SECOND_FACILITY_ROLE)
