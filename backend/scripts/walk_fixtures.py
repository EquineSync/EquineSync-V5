"""Prepare the designated walk fixtures through the test site's own API."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

import httpx

# The development API in .github/workflows/ios-testflight.yml. Never derive a
# destination from credentials, server data, forwarded headers or a redirect.
TEST_ORIGIN = "https://equinesync-api-app-development.onrender.com"

CASES = {
    "two-barn-member": ("Member", "Switch between the two designated barns (FF-01-R001, FF-01-R005, FF-12-R008, FF-04-R002)"),
    "change-account": ("Change", "Use the disposable account for identity and settings changes"),
    "close-account": ("Close", "Use a separate eligible account for the closure walk"),
    "horse-owner": ("Owner", "Sign in as the horse's owner (FF-18-R004)"),
    "owned-horse": ("Horse", "Walk ownership with the horse's own account (FF-18-R004)"),
    "groom": ("Groom", "Select the groom for a hand-over (FF-22-R008)"),
    "referrer": ("Referrer", "Sign in as the referring person (FF-27-R006)"),
    "trainer": ("Trainer", "Sign in as the referred trainer (FF-27-R006)"),
    "trainer-referral": ("Trainer referral", "Inspect the trainer referral from both accounts (FF-27-R006)"),
}


def initial_rows():
    return {key: {"case": key, "name": "Walk fixture " + label, "purpose": purpose,
                  "id": None, "status": "awaiting verification"}
            for key, (label, purpose) in CASES.items()}


def write_file(path, content):
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def roster(directory, rows):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    table = ["| Fixture | Purpose | ID | Status |", "| --- | --- | --- | --- |"]
    for row in rows.values():
        table.append(f"| {row['name']} | {row['purpose']} | {row['id'] or '—'} | {row['status']} |")
    write_file(directory / "walk-fixtures.json", json.dumps({"fixtures": list(rows.values())}, indent=2) + "\n")
    write_file(directory / "walk-fixtures.md", "\n".join(table) + "\n")
    print("\n".join(table))


ACTORS = {"MEMBER": "two-barn-member", "CHANGE": "change-account", "CLOSE": "close-account",
          "OWNER": "horse-owner", "GROOM": "groom", "REFERRER": "referrer", "TRAINER": "trainer"}
FACILITY_ROLES = {"MEMBER": "horse_owner", "OWNER": "horse_owner", "GROOM": "groom"}
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
REFERRAL_ID = re.compile(r"ref_[0-9a-f]{24}")
HELD = "held — "


class Held(Exception):
    """Only fixed operator-facing messages may be raised here."""


def require(condition, message):
    if not condition:
        raise Held(message)


def valid_id(value, pattern=UUID):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def command_key(*parts):
    return "walk-" + sha256("|".join(parts).encode()).hexdigest()[:40]


def need_rows(value, label):
    require(isinstance(value, list) and len(value) < 500 and all(isinstance(r, dict) for r in value),
            label + " list is incomplete or unavailable")
    return value


def switcher_choices(account):
    choices = need_rows(account.get("barns", []), "barn switcher")
    require(all(isinstance(r.get("barn_id"), str) and r["barn_id"] and
                isinstance(r.get("role"), str) and r["role"] for r in choices),
            "the app returned an unreadable barn membership")
    return choices


@dataclass
class Reply:
    status: int
    data: object

    def object(self):
        return self.data if isinstance(self.data, dict) else {}

    def ok(self):
        return 200 <= self.status < 300


class HideInviteQuery(logging.Filter):
    def filter(self, record):
        # HTTPX INFO normally prints the entire request URL, including an
        # invitation-verification token. The CLI never needs request logs.
        return False


@contextmanager
def quiet_http():
    logger = logging.getLogger("httpx")
    suppress = HideInviteQuery()
    logger.addFilter(suppress)
    try:
        yield
    finally:
        logger.removeFilter(suppress)


class Progress:
    """The same private output directory is reused after a stopped apply."""
    def __init__(self, directory):
        self.path = directory / ".walk-fixture-progress.json"
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            require(isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("steps"), dict),
                    "saved progress is unreadable")
            self.steps = data["steps"]
        else:
            self.steps = {}

    def remember(self, key, value):
        if self.steps.get(key) != value:
            self.steps[key] = value
            write_file(self.path, json.dumps({"version": 1, "steps": self.steps}, indent=2) + "\n")


@dataclass
class Person:
    actor: str
    token: str
    me: dict

    @property
    def id(self):
        return self.me["id"]


class Walk:
    def __init__(self, client, env, apply, progress, rows):
        self.client = client
        self.env = env
        self.apply = apply
        self.progress = progress
        self.rows = rows
        self.people = {}
        self.prepared = set()
        self.operations = set(self.setting("APPROVED_OPERATIONS").split(",")) if apply else set()
        self.new = set(self.setting("NEW_ACTORS").split(",")) if apply else set()

    def setting(self, key):
        return self.env.get("WALK_FIXTURE_" + key, "")

    def request(self, method, path, *, token=None, barn=None, body=None, params=None, key=None):
        headers = {}
        if token:
            require(token.isascii() and token.isprintable() and " " not in token, "session is invalid")
            headers["Authorization"] = "Bearer " + token
        if barn:
            headers["X-Active-Barn"] = barn
        if key:
            headers["X-Editor-Request-ID"] = key
        self.client.cookies.clear()
        try:
            response = self.client.request(method, path, headers=headers, json=body, params=params)
        except (httpx.HTTPError, ValueError, UnicodeError):
            return Reply(0, None)
        try:
            data = response.json()
        except (ValueError, UnicodeError):
            data = None
        return Reply(response.status_code, data)

    def get_object(self, path, token, barn=None, *, participant=""):
        reply = self.request("GET", path, token=token, barn=barn)
        # These are our own route names. Keep IDs, query strings, server detail
        # and response bodies out of diagnostics and the public roster.
        route = path
        if path.startswith("horses/"):
            route = "horses/{id}"
        elif path.startswith("quick-add-receipts/"):
            route = "quick-add-receipts/quick_add_horse/{request_id}"
        subject = f" for the {participant}" if participant else ""
        outcome = f"HTTP {reply.status}" if reply.status else "no confirmed response"
        require(reply.ok(), f"GET /api/{route}{subject} returned {outcome}")
        require(isinstance(reply.data, dict), f"GET /api/{route}{subject} returned an incomplete record")
        return reply.data

    def check_person(self, actor, token, barn=None):
        account = self.get_object("auth/me", token, barn)
        name = self.rows[ACTORS[actor]]["name"]
        email = self.setting(actor + "_EMAIL")
        require(valid_id(account.get("id")) and account.get("full_name") == name
                and account.get("minor_status") == "adult" and not account.get("platform_role")
                and (not email or str(account.get("email", "")).lower() == email.lower()),
                "the designated adult identity could not be confirmed")
        require(account.get("role") in ("trainer", "horse_owner", "groom"), "unexpected account role")
        require(not barn or account.get("barn_id") == barn, "the app returned a different barn")
        previous = self.progress.steps.get("person/" + actor)
        require(previous in (None, account["id"]), "this identity differs from the previously verified account")
        if self.apply:
            self.progress.remember("person/" + actor, account["id"])
        return Person(actor, token, account)

    def signup(self, actor, email, password):
        name = self.rows[ACTORS[actor]]["name"]
        profile_type = "horse_trainer" if actor == "TRAINER" else "horse_owner"
        if actor == "REFERRER":
            profile_type = self.setting("REFERRER_PROFILE")
            require(profile_type in ("horse_owner", "horse_trainer"),
                    "select an approved horse_owner or horse_trainer signup profile for the referrer")
        if profile_type == "horse_trainer":
            profile = {"display_name": name, "facility_affiliation": "Walk fixture independent",
                       "service_area": "Walk fixture area", "role_type": "independent"}
        else:
            profile = {"horse_name": "Walk fixture Horse", "horse_relationship": "owner"}
        step = "signup/" + actor
        require(step not in self.progress.steps, "signup was attempted; verify the account before continuing")
        self.progress.remember(step, "started")
        response = self.request("POST", "auth/signup", body={
            "email": email, "password": password, "full_name": name, "profile_type": profile_type, "profile": profile,
            "birthdate": "1980-01-01", "phone": "555-0100", "country": "US", "state": "KY",
            "accept_terms": True, "accept_privacy": True})
        token = response.object().get("token")
        require(response.ok() and isinstance(token, str) and token, "signup outcome needs a verified sign-in")
        person = self.check_person(actor, token)
        self.prepared.add(actor)
        return person

    def identify(self, actor):
        token = self.setting(actor + "_TOKEN")
        if token:
            return self.check_person(actor, token)
        email, password = self.setting(actor + "_EMAIL"), self.setting(actor + "_PASSWORD")
        require(self.apply and email and password, "supply this fixture's existing session or apply credentials")
        response = self.request("POST", "auth/login", body={"email": email, "password": password})
        if response.ok():
            token = response.object().get("token")
            require(isinstance(token, str) and token, "complete sign-in through the app")
            return self.check_person(actor, token)
        require(response.status == 401 and response.object().get("detail") == "Invalid credentials"
                and actor in self.new and not self.progress.steps.get("person/" + actor),
                "sign-in did not confirm the designated account")
        if actor in FACILITY_ROLES:
            # A new barn role is conferred by an invitation and its recipient’s
            # password. Public signup cannot create a groom in this facility.
            return None
        require("signup" in self.operations, "signup and its deliveries require approval")
        return self.signup(actor, email, password)

    def facility(self, slot):
        barn = self.setting(slot + "_ID")
        require(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", barn)) and not barn.startswith("acct_owner_"),
                "supply the designated facility ID")
        return barn

    def invite(self, actor, person, slot, role):
        barn = self.facility(slot)
        require(self.apply and self.operations.intersection({"invite", "accept"}), "membership needs an approved invitation")
        recipient, password = self.setting(actor + "_EMAIL"), self.setting(actor + "_PASSWORD")
        require(recipient and password, "supply the recipient's own sign-in")
        manager = self.setting(slot + "_TOKEN")
        require(manager, "supply the designated facility manager's session")
        me = self.get_object("auth/me", manager, barn)
        require(valid_id(me.get("id")) and me.get("barn_id") == barn
                and me.get("role") in ("admin", "barn_owner", "barn_manager"), "management scope could not be confirmed")
        name = self.rows[ACTORS[actor]]["name"]
        candidates = self.request("GET", "invites", token=manager, barn=barn)
        require(candidates.ok(), "the facility invitation list is unavailable")
        invites = need_rows(candidates.data, "invitation")
        matching = [r for r in invites if r.get("full_name") == name or str(r.get("email", "")).lower() == recipient.lower()]
        require(len(matching) <= 1, "multiple invitations need manual review")
        # The on-server receipt belongs to the sending manager. Our local
        # intent belongs to this recipient and facility across manager changes.
        step = command_key("invite", barn, actor)
        if not matching:
            require("invite" in self.operations, "invitation delivery requires approval")
            require(step not in self.progress.steps, "the previous invitation needs confirmation")
            self.progress.remember(step, "started")
            reply = self.request("POST", "onboarding/commands/staff-invite", token=manager, barn=barn, body={
                "request_id": step, "base_version": "new", "data": {"email": recipient, "role": role, "full_name": name}})
            require(reply.ok() and reply.object().get("state") == "completed", "invitation outcome needs review; check the original invitation")
            raise Held("invitation sent; supply its current recipient token or complete acceptance in the app")
        invite = matching[0]
        require(valid_id(invite.get("id")) and invite.get("status") == "pending" and invite.get("role") == role
                and invite.get("barn_id") == barn and invite.get("full_name") == name
                and str(invite.get("email", "")).lower() == recipient.lower(), "the matching invitation needs manual review")
        token = self.setting(actor + "_" + slot + "_INVITE_TOKEN")
        require("accept" in self.operations and token, "awaiting the current recipient token or acceptance in the app")
        verified = self.request("GET", "invites/verify", params={"token": token})
        proof = verified.object()
        require(verified.ok() and all(proof.get(k) == invite[k] for k in ("id", "barn_id", "role", "email", "full_name", "status")),
                "token does not confirm the exact pending invitation")
        reply = self.request("POST", "invites/accept", body={"token": token, "password": password,
                                                           "birthdate": "1980-01-01", "full_name": name})
        session = reply.object().get("token")
        require(reply.ok() and isinstance(session, str) and session, "acceptance needs a verified recipient sign-in")
        result = self.check_person(actor, session, barn)
        require((not person or person.id == result.id) and result.me["role"] == role, "accepted membership could not be confirmed")
        self.prepared.add(actor)
        return result

    def membership(self, actor, person, slot):
        barn = self.facility(slot)
        role = FACILITY_ROLES[actor]
        if person:
            home = person.me.get("home_barn_id") or person.me.get("barn_id")
            choices = switcher_choices(person.me)
            if person.me.get("barn_id") == barn or any(r["barn_id"] == barn for r in choices):
                scoped = self.check_person(actor, person.token, barn)
                require(scoped.id == person.id and scoped.me["role"] == role, "unexpected membership role or identity")
                return scoped
            require(person.me.get("workspace") == "private" or (slot == "SECOND_BARN" and home == self.facility("BARN")),
                    "account belongs to a different facility")
            probe = self.request("GET", "auth/me", token=person.token, barn=barn)
            require(probe.status == 403 and probe.object().get("detail") == "You are not a member of that barn",
                    "the app could not confirm the missing membership")
        return self.invite(actor, person, slot, role)

    def scoped_actor(self, actor, person):
        first = self.membership(actor, person, "BARN")
        if actor == "MEMBER":
            second = self.membership(actor, first, "SECOND_BARN")
            barns = {self.facility("BARN"), self.facility("SECOND_BARN")}
            require(len(barns) == 2 and second.id == first.id, "two distinct facility memberships are required")
            home = first.me.get("home_barn_id")
            require(isinstance(home, str) and home in barns and second.me.get("home_barn_id") == home,
                    "the original home facility was not confirmed")
            # After acceptance, both switcher reads must reflect the saved membership.
            for current in (first, second):
                barn = current.me["barn_id"]
                me = self.check_person(actor, second.token, barn).me
                choices = switcher_choices(me)
                require(me.get("id") == first.id and me.get("home_barn_id") == home and me.get("role") == FACILITY_ROLES[actor]
                        and {r.get("barn_id") for r in choices if r.get("active") is True} == {barn}
                        and barns.issubset({r.get("barn_id") for r in choices if r.get("role") == FACILITY_ROLES[actor]}),
                        "both active switcher contexts could not be confirmed")
        if actor == "GROOM":
            work = self.get_object("staff-portal/my-work", first.token, self.facility("BARN"))
            require(all(isinstance(work.get(k), list) for k in ("shifts", "tasks", "handoffs", "time_entries")),
                    "the groom's work view could not be confirmed")
        return first

    def horse(self, owner):
        barn = self.facility("BARN")
        require(owner.me.get("home_barn_id") == barn, "the horse owner's home facility differs")
        name = self.rows["owned-horse"]["name"]
        reply = self.request("GET", "horses", token=owner.token, barn=barn)
        require(reply.ok(), "the horse list is unavailable")
        horses = need_rows(reply.data, "horse")
        require(all(isinstance(h.get("name"), str) and valid_id(h.get("id")) for h in horses),
                "the horse list contains incomplete records")
        matches = [h for h in horses if h.get("name") == name]
        key = command_key("horse", owner.id, barn, name)
        previous = self.progress.steps.get(key)
        require(previous != "mismatch", "the action reference belongs to different input; review it in the app")
        if matches:
            require(len(matches) == 1 and matches[0].get("owner_id") == owner.id and matches[0].get("barn_id") == barn,
                    "the matching horse is ambiguous or has a different owner or facility")
            horse_id = matches[0]["id"]
            status = "already there"
        else:
            require(self.apply, "horse was not found")
            require(not valid_id(previous), "previously verified horse is missing from the list")
            horse_id = None
            status = "created"
            if not previous:
                self.progress.remember(key, "started")
                response = self.request("POST", "horses", token=owner.token, barn=barn, key=key, body={"name": name})
                if response.ok():
                    horse_id = response.object().get("id")
                elif response.status and response.status < 500:
                    detail = response.object().get("detail")
                    if response.status == 409 and isinstance(detail, dict) and detail.get("code") == "quick_add_mismatch":
                        self.progress.remember(key, "mismatch")
                    require(response.status == 409 and isinstance(detail, dict) and detail.get("code") == "quick_add_pending",
                            "horse creation was refused; review the original action")
            if not valid_id(horse_id):
                receipt = self.get_object("quick-add-receipts/quick_add_horse/" + key, owner.token, barn)
                result = receipt.get("result")
                require(receipt.get("state") == "completed" and isinstance(result, dict),
                        "the original horse action is still unconfirmed")
                horse_id = result.get("id")
                status = "verified from receipt"
        require(valid_id(horse_id) and (not valid_id(previous) or previous == horse_id), "the horse ID is unconfirmed")
        horse = self.get_object("horses/" + horse_id, owner.token, barn)
        require((horse.get("id"), horse.get("name"), horse.get("owner_id"), horse.get("barn_id"))
                == (horse_id, name, owner.id, barn), "horse ownership or facility could not be confirmed")
        if self.apply:
            self.progress.remember(key, horse_id)
        return horse_id, status

    def referral(self, referrer, trainer):
        require(referrer.id != trainer.id and referrer.me.get("barn_id") != trainer.me.get("barn_id")
                and trainer.me.get("workspace") == "private" and trainer.me["role"] == "trainer",
                "the referral needs separate accounts and a trainer in their own private workspace")
        def discover():
            views = []
            for person, label in ((referrer, "referrer"), (trainer, "trainer")):
                view = self.get_object("me/referrals", person.token, participant=label)
                items = need_rows(view.get("items"), "referral")
                require(all(valid_id(r.get("id"), REFERRAL_ID) and r.get("you_are") in ("referrer", "referee")
                            and isinstance(r.get("status"), str)
                            for r in items), "the referral history is incomplete")
                views.append(view)
            source, target = views
            left = {(r["id"], r.get("status")) for r in source["items"] if r["you_are"] == "referrer"
                    and r.get("referred_kind") == "trainer"}
            right = {(r["id"], r.get("status")) for r in target["items"] if r["you_are"] == "referee"
                     and r.get("referred_kind") == "trainer"}
            common = left & right
            if common:
                require(len(common) == 1, "multiple referral records need review")
                rid, state = common.pop()
                require(state in {"pending", "credited"}, "the previous referral is closed")
                return (rid, state), False
            eligible = source.get("can_refer") is True and target.get("can_claim") is True and not right
            return None, eligible

        match, eligible = discover()
        if match:
            return match[0], "already there (" + match[1] + ")"
        require("referral" in self.operations and eligible, "no verified trainer referral; check eligibility and approval")
        key = command_key("referral", referrer.id, trainer.id)
        require(key not in self.progress.steps, "previous referral claim needs confirmation in both accounts")
        code = self.get_object("me/referral-code", referrer.token)
        require(code.get("owner_user_id") == referrer.id and isinstance(code.get("code"), str) and code["code"],
                "the referring person's code could not be confirmed")
        self.progress.remember(key, "started")
        self.request("POST", "me/referral", token=trainer.token, body={"code": code["code"]})
        match, _ = discover()
        require(match, "referral claim was not confirmed by both accounts")
        return match[0], "verified (" + match[1] + ")"

    def run(self):
        for actor, key in ACTORS.items():
            row = self.rows[key]
            try:
                person = self.identify(actor)
                if actor in FACILITY_ROLES:
                    person = self.scoped_actor(actor, person)
                if actor in {"CHANGE", "CLOSE", "REFERRER", "TRAINER"}:
                    require(person.me.get("workspace") == "private", "expected a dedicated private workspace")
                if actor == "CLOSE":
                    check = self.get_object("account/deletion-check", person.token)
                    require(check.get("decision") == "allow" and
                            all(check.get(k) == [] for k in ("plans_to_cancel", "facility_plans", "store_subscriptions")),
                            "account closure was refused or has billing consequences")
                if actor == "TRAINER":
                    require(person.me["role"] == "trainer", "the designated trainer role was not confirmed")
                self.people[actor] = person
                row.update(id=person.id, status="prepared" if actor in self.prepared else "already there")
            except Held as reason:
                row["status"] = HELD + str(reason)
        for key, actors, verify in (("owned-horse", ("OWNER",), self.horse),
                                    ("trainer-referral", ("REFERRER", "TRAINER"), self.referral)):
            try:
                require(all(a in self.people for a in actors), "required fixture account is unconfirmed")
                rid, status = verify(*(self.people[a] for a in actors))
                self.rows[key].update(id=rid, status=status)
            except Held as reason:
                self.rows[key]["status"] = HELD + str(reason)


def main(argv=None, *, environ=None, transport=None):
    parser = argparse.ArgumentParser(description="Prepare synthetic walk cases. The default dry run makes no requests.",
                                     allow_abbrev=False)
    parser.add_argument("--base-url", default=TEST_ORIGIN, help="The designated test API origin")
    parser.add_argument("--output-dir", type=Path, default=Path("walk-fixture-roster"),
                        help="Reuse this private directory after each apply, including after an interruption")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="Inspect with existing fixture sessions")
    mode.add_argument("--apply", action="store_true", help="Create missing approved fixtures")
    args = parser.parse_args(argv)
    if args.base_url not in (TEST_ORIGIN, TEST_ORIGIN + "/"):
        print("Refused target. Use the configured test API origin.", file=sys.stderr)
        return 2
    rows = initial_rows()
    if not args.apply and not args.list:
        print("Dry run. No requests sent.")
        for row in rows.values():
            print(f"{row['name']} — {row['purpose']}")
        return 0
    try:
        args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (args.output_dir / ".walk-fixtures.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            progress = Progress(args.output_dir)
            with quiet_http(), httpx.Client(base_url=TEST_ORIGIN + "/api/", transport=transport, trust_env=False,
                                            follow_redirects=False, timeout=15) as client:
                walk = Walk(client, os.environ if environ is None else environ, args.apply, progress, rows)
                walk.run()
            roster(args.output_dir, rows)
    except BlockingIOError:
        print("Another fixture run holds this output directory.", file=sys.stderr)
        return 1
    except (Held, OSError, ValueError):
        print("Unable to read or save fixture progress. Retain this directory for recovery.", file=sys.stderr)
        return 1
    return 0 if all(r["id"] for r in rows.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
