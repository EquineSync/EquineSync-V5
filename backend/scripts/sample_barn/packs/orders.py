"""An order in the vet's own words: the vet recommends a medication for a horse, and the barn makes it an order.

Which horse it is comes from the cast (``parts.vet_order_horse``). Where the cast leaves that part out, or the cast
has no vet who signs in, nothing here is built and the run's report says so.

The barn's manager adds the vet to the horse's providers (``POST /horse-ledger/{id}/service-providers``) and assigns
them to the horse (``POST /horse-ledger/{id}/provider-assignments``): the app shows a provider a horse only through
such an assignment or a grant. The vet then writes the recommendation as themselves (``POST
/service-provider/recommendations``): the medication, and what they say about it in ``VET_WORDS``. A medication
needs both sides' word: the horse's owner accepts it as themselves where they sign in, and the manager for the barn
(``POST /provider-recommendations/{id}/decide``); the manager then puts it on the horse's medication list (``POST
/provider-recommendations/{id}/order``), which keeps the vet's words as the order's notes and the route as the vet
gave it. An owner who does not sign in cannot answer in the app: the recommendation then waits for them, with the
vet's words on it, and the run says so.

The course starts tomorrow, so it puts no dose on today's lists, and its dates hang off the anchor. The app's own
visit list, where the vet prepares a visit and records its results, needs the vet's paid plan (a gap).
"""
from __future__ import annotations

from scripts.sample_barn import screens

NAME = "orders"
ROWS = (13,)
PARTS = ("vet_order_horse",)
PRODUCTION_BRANCHES = ()
#: The recommendation routes sit behind this switch (``core/provider_features``); every one answers 404 without it.
SWITCHES = (screens.RECOMMENDATIONS_SWITCH,)
NEEDS = ("people", "herd")

PART = screens.VET_ORDER_HORSE
VET_ROLE = "provider_vet"
#: The provider category the app files a vet under (``core/onboarding_import_kinds.PROVIDER_CATEGORIES``).
CATEGORY = "vet"
KIND = "medication"
OWNER, MANAGEMENT = "owner", "management"
ACCEPT = "accept"
ACCEPTED = "accepted"
#: The course: it starts ``STARTS_IN`` days from today and runs ``DAYS`` days.
STARTS_IN = 1
DAYS = 10
MEDICATION = {"name": "Firocoxib", "dosage": "57 mg", "frequency": "once daily", "route": "oral"}
VET_WORDS = ("{name}: start tomorrow with the morning feed, one 57 mg tablet once a day for ten days. Light work "
             "only while on it, and call me if the swelling in the near fore comes back.")


def vet(cast):
    """The vet who signs in, or none."""
    return next((person for person in cast.sign_ins() if person.role == VET_ROLE), None)


def build(run) -> None:
    horse = run.cast.part_horse(PART)
    if horse is None:                        # left out by the cast: the run's report says so
        return
    provider = vet(run.cast)
    if provider is None:
        run.note("The vet's order is not built: the cast has no vet who signs in.")
        return
    keeper = run.driver.as_(run.made["keeper"])
    doctor = run.driver.as_(provider.key)
    horse_id = run.made["horses"][horse.name]

    listed = keeper.post(f"/horse-ledger/{horse_id}/service-providers", {
        "category": CATEGORY, "name": provider.display_name, **({"company": provider.practice} if provider.practice
                                                                else {}),
        "provider_user_id": doctor.user_id})
    keeper.post(f"/horse-ledger/{horse_id}/provider-assignments", {"provider_id": listed["id"], "category": CATEGORY})
    start, end = run.anchor.date_iso(STARTS_IN), run.anchor.date_iso(STARTS_IN + DAYS - 1)
    words = VET_WORDS.format(name=horse.barn_name or horse.name)
    recommendation = doctor.post("/service-provider/recommendations", {
        "horse_id": horse_id, "kind": KIND, "text": words,
        "medication": {**MEDICATION, "start_date": start, "end_date": end}})

    status = recommendation["status"]
    if run.driver.signed_in(horse.owner):
        run.driver.as_(horse.owner).post(f"/provider-recommendations/{recommendation['id']}/decide",
                                         {"side": OWNER, "decision": ACCEPT})
        decided = keeper.post(f"/provider-recommendations/{recommendation['id']}/decide",
                              {"side": MANAGEMENT, "decision": ACCEPT})
        status = decided["status"]
        if status == ACCEPTED:
            # The vet named the route, so the order uses theirs: the app refuses another (``order``).
            keeper.post(f"/provider-recommendations/{recommendation['id']}/order", {})
    else:
        run.note("The vet's recommendation waits for the horse's owner, who does not sign in here.")
    run.made["orders"] = {"horse": horse.name, "recommendation": recommendation["id"], "status": status,
                          "ordered": status == ACCEPTED, "words": words}
