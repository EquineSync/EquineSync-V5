"""Directive 20 Part C: Gate D screenshot set for V5 Stead 1.0.0 (staging first, production before pilot open).

Creates a fresh barn-owner account on staging (it lands in the primary barn),
approves it with the staging platform login, shoots the dashboard empty state
(zero horses), completes facility setup, shoots the setup-complete panel, and
proves a denied route carries no badge. Secrets come from 1Password through
`op read` and are never printed.
"""

import json, os, secrets, subprocess, sys, time, urllib.request, urllib.error
from pathlib import Path
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.signup_requirements import PRIVACY_VERSION, TERMS_VERSION

API = "https://equine-sync-financial-assurance-staging.onrender.com/api"
FE = "https://equine-sync-v5-git-main-equine-sync.vercel.app"
VAULT = "EquineSync Development"
VAULT_TITLE = os.environ.get("GATE_D_VAULT_TITLE", "UAT_STEAD_GATE_D_LOGIN_STAGING")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "evidence")
OUT.mkdir(parents=True, exist_ok=True)
STATE = OUT / "state.json"
log = []


def say(*a):
    line = " ".join(str(x) for x in a)
    print(line, flush=True)
    log.append(line)


def op_read(title, f):
    """Read one vault field. The desktop-app authorization prompt is flaky, so
    retry, and fall back to `op item get` which asks the same way."""
    for attempt in range(4):
        v = subprocess.run(["op", "read", f"op://{VAULT}/{title}/{f}"], capture_output=True, text=True).stdout.strip()
        if v:
            return v
        r = subprocess.run(
            ["op", "item", "get", title, "--vault", VAULT, "--fields", f"label={f}", "--reveal"],
            capture_output=True,
            text=True,
        )
        v = r.stdout.strip()
        if v:
            return v
        say(f"vault read of {title}/{f} attempt {attempt + 1} failed; retrying")
        time.sleep(6)
    return ""


def call(method, path, body=None, token=None, ok=(200, 201)):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(txt)
        except Exception:
            return e.code, {"raw": txt[:300]}


def login(email, password):
    st, body = call("POST", "/auth/login", {"email": email, "password": password})
    assert st == 200, ("login failed", st, {k: v for k, v in body.items() if k != "user"})
    return body


state = json.loads(STATE.read_text()) if STATE.exists() else {}

# ---- 1. account (idempotent: reuse if state has it)
if "email" not in state:
    base_user = os.environ.get("GATE_D_EMAIL_BASE") or ""
    assert "@" in base_user, "set GATE_D_EMAIL_BASE to an address the founder reads (UAT mailboxes do not exist)"
    local, domain = base_user.split("@", 1)
    email = f"{local}+stead-gate-d-{int(time.time())}@{domain}"
    password = secrets.token_urlsafe(18)
    st, body = call(
        "POST",
        "/auth/signup",
        {
            "email": email,
            "password": password,
            "full_name": "Stead Gate D",
            "role": "barn_owner",
            "phone": "555-0100",
            "country": "US",
            "state": "KY",
            "terms_version": TERMS_VERSION,
            "privacy_version": PRIVACY_VERSION,
            "accept_terms": True,
            "accept_privacy": True,
            "profile": {
                "facility_name": "Stead Gate D Stables",
                "facility_address": "1 Barn Lane, Lexington, KY",
                "facility_role": "owner",
            },
        },
    )
    assert st == 200, ("signup failed", st, body)
    user = body.get("user") or body
    say(
        "signup ok: role",
        user.get("role"),
        "role_status",
        user.get("role_status"),
        "barn",
        user.get("barn_id"),
        "id",
        (user.get("id") or "")[:8],
    )
    # vault entry, nothing printed
    r = subprocess.run(
        [
            "op",
            "item",
            "create",
            "--category",
            "login",
            "--vault",
            VAULT,
            "--title",
            VAULT_TITLE,
            f"username={email}",
            f"password={password}",
            "--url",
            FE,
            "--tags",
            "uat,staging,stead",
        ],
        capture_output=True,
        text=True,
    )
    say(
        "vault entry UAT_STEAD_GATE_D_LOGIN_STAGING:",
        "created" if r.returncode == 0 else "FAILED (" + r.stderr.strip()[:80] + ")",
    )
    if r.returncode != 0:
        pw_file = OUT / "gate_d_login.txt"
        pw_file.write_text(f"{email}\n{password}\n")
        os.chmod(pw_file, 0o600)
        say("fallback: credentials in", pw_file, "(mode 600)")
    state.update(
        {"email": email, "user_id": user.get("id"), "dev_verification_token": body.get("dev_verification_token")}
    )
    STATE.write_text(json.dumps(state))
    password_mem = password
else:
    email = state["email"]
    password_mem = op_read(VAULT_TITLE, "password") or (OUT / "gate_d_login.txt").read_text().splitlines()[1]

# ---- 2. approve with the staging platform login
if not state.get("approved"):
    pu, pp = op_read("UAT_PLATFORM_LOGIN_STAGING", "username"), op_read("UAT_PLATFORM_LOGIN_STAGING", "password")
    ptok = login(pu, pp)["token"]
    st, body = call("POST", f"/admin/review-queue/{state['user_id']}/approve", {}, token=ptok)
    say("approve:", st, body.get("role_status") if isinstance(body, dict) else body)
    assert st in (200, 409), body
    state["approved"] = True
    STATE.write_text(json.dumps(state))

# ---- 2b. email verification: staging (non-production) returns the raw token
# in the signup and resend responses; production never does.
if not state.get("verified"):
    vt = state.get("dev_verification_token")
    if not vt and os.environ.get("GATE_D_STOP_BEFORE_VERIFY"):
        say("stopping before verification: click the link in the mailbox, then rerun")
        sys.exit(0)
    if not vt:
        st, rb = call("POST", "/auth/resend-verification", {"email": email})
        say("resend-verification:", st)
        vt = (rb.get("dev_verification_token") or rb.get("dev_token")) if isinstance(rb, dict) else None
    assert vt, "no verification token available outside the mailbox; stop"
    st, vb = call("POST", "/auth/verify-email", {"token": vt})
    say("verify-email:", st, vb.get("message") if isinstance(vb, dict) else vb)
    assert st == 200, vb
    state["verified"] = True
    state.pop("dev_verification_token", None)
    STATE.write_text(json.dumps(state))

# ---- 3. owner session + empty-barn precondition
b = login(email, password_mem)
OWNER_TOK, OWNER_RTOK = b["token"], b.get("refresh_token")
tok, rtok = OWNER_TOK, OWNER_RTOK
me = b.get("user") or {}
say(
    "owner login: role",
    me.get("role"),
    "role_status",
    me.get("role_status"),
    "barn",
    me.get("barn_id"),
    "onboarding_completed",
    me.get("onboarding_completed"),
)
st, summ = call("GET", "/dashboard/summary", token=tok)
say(
    "summary:",
    st,
    "total_horses",
    summ.get("total_horses"),
    "meds_missed",
    summ.get("meds_missed"),
    "active_injuries",
    summ.get("active_injuries"),
    "overdue_invoices",
    summ.get("overdue_invoices"),
    "alerts",
    len(summ.get("alerts") or []),
)
assert st == 200

SHOTS = []


def shoot(pw, name, path, viewport, reduced, wait_for, expect_badge, surface=None, settle_ms=900, tokens=None):
    tok, rtok = tokens or (OWNER_TOK, OWNER_RTOK)
    ctx = pw.chromium.launch(headless=True).new_context(
        viewport=viewport,
        device_scale_factor=2 if viewport["width"] < 500 else 1,
        reduced_motion="reduce" if reduced else "no-preference",
        color_scheme="dark",
    )
    ctx.add_init_script(
        f"window.localStorage.setItem('equine_token', {json.dumps(tok)}); window.localStorage.setItem('equine_refresh_token', {json.dumps(rtok or '')});"
    )
    page = ctx.new_page()
    page.goto(FE + path, wait_until="domcontentloaded")
    page.wait_for_selector(wait_for, timeout=60000)
    badge = page.query_selector('[data-testid="stead-badge"]')
    if expect_badge:
        assert badge is not None, f"{name}: badge missing on {path}"
        attrs = {k: badge.get_attribute(k) for k in ("data-stead-surface", "data-stead-reveal", "aria-hidden")}
        img = badge.query_selector("img")
        attrs["img_alt"] = img.get_attribute("alt") if img else None
        attrs["focusable"] = page.evaluate("b => b.querySelectorAll('button,a,input,[tabindex]').length", badge)
        assert attrs["data-stead-surface"] == surface, attrs
        assert attrs["data-stead-reveal"] == ("still" if reduced else "once"), attrs
        assert attrs["aria-hidden"] == "true" and attrs["img_alt"] == "" and attrs["focusable"] == 0, attrs
    else:
        assert badge is None, f"{name}: badge present on {path}"
        attrs = {"badge": None}
    page.wait_for_timeout(settle_ms)
    if expect_badge:
        page.evaluate("document.querySelector('[data-testid=\"stead-badge\"]').scrollIntoView({block:'center'})")
        page.wait_for_timeout(200)
    f = OUT / f"{name}.png"
    page.screenshot(path=str(f), full_page=False)
    # second load in the same session: the reveal must not repeat
    if expect_badge and not reduced:
        page.goto(FE + path, wait_until="domcontentloaded")
        page.wait_for_selector('[data-testid="stead-badge"]', timeout=60000)
        attrs["second_load_reveal"] = page.query_selector('[data-testid="stead-badge"]').get_attribute(
            "data-stead-reveal"
        )
        assert attrs["second_load_reveal"] == "still", attrs
    SHOTS.append(
        {
            "file": f.name,
            "path": path,
            "viewport": f"{viewport['width']}x{viewport['height']}",
            "reduced_motion": reduced,
            **attrs,
        }
    )
    say("shot", f.name, attrs)
    ctx.close()


DESK, MOB = {"width": 1440, "height": 900}, {"width": 390, "height": 844}
with sync_playwright() as pw:
    if summ.get("total_horses") == 0 and not state.get("dashboard_done"):
        for i, (vp, red) in enumerate([(DESK, False), (DESK, True), (MOB, False), (MOB, True)], start=5):
            shoot(
                pw,
                f"C{i}_dashboard_empty_{'mobile' if vp is MOB else 'desktop'}_{'reduced' if red else 'motion'}",
                "/dashboard/facility",
                vp,
                red,
                '[data-testid="dashboard-empty-state"]',
                True,
                "dashboard_empty_state",
            )
        state["dashboard_done"] = True
        STATE.write_text(json.dumps(state))
    elif summ.get("total_horses") != 0:
        say("SKIP dashboard set: the primary barn on staging already has", summ.get("total_horses"), "horses")

    # ---- 4. complete setup (needs one horse). Readiness-driven: only blocked
    # steps are written. A barn owner lacks barn:manage, so if the barn name is
    # still a blocker the setup-complete surface falls back to the UAT facility
    # admin on the UAT barn (its horses already exist), whose progress is reset
    # afterwards so the concierge state Cowork recorded is restored.
    WRITES = {
        "barn": ("PUT", "/barn", {"name": "Stead Gate D Stables", "facility_type": "boarding"}),
        "locations": ("POST", "/locations", {"type": "stall", "name": "Stall 1", "capacity": 1}),
        "owners": ("POST", "/owners", {"full_name": "Gate D Owner"}),
        "feed_templates": ("POST", "/feed-templates", {"meal": "AM", "hay_type": "timothy", "hay_lbs": 5}),
        "horses": ("POST", "/horses", {"name": "Gate D Pony", "breed": "Pony"}),
        "review": ("PATCH", "/onboarding/progress", {"step_id": "review", "status": "complete"}),
    }

    def complete_setup(token, label):
        st, r = call("GET", "/onboarding/readiness", token=token)
        assert st == 200, r
        blocked = [b["step_id"] for b in r.get("blockers", [])]
        say(label, "blockers before:", blocked)
        for step in blocked:
            m, path, body = WRITES[step]
            st, body_out = call(m, path, body, token=token)
            say(label, "write", step, m, path, st)
            if st != 200:
                return False, step, st
        st, r = call("POST", "/onboarding/complete", {}, token=token)
        say(
            label,
            "complete:",
            st,
            [b["step_id"] for b in (r.get("detail", {}) or {}).get("blockers", [])] if st != 200 else "ok",
        )
        return st == 200, None, st

    setup_tokens = (OWNER_TOK, OWNER_RTOK)
    setup_label = "owner"
    fallback_used = False
    if not state.get("setup_done"):
        ok, step, st = complete_setup(OWNER_TOK, "owner")
        if not ok and step == "barn" and st == 403:
            say(
                "owner cannot name the barn (barn:manage); falling back to the UAT facility admin for the setup-complete surface"
            )
            fu, fp = op_read("UAT_FACILITY_ADMIN_LOGIN_STAGING", "username"), op_read(
                "UAT_FACILITY_ADMIN_LOGIN_STAGING", "password"
            )
            fb = login(fu, fp)
            setup_tokens = (fb["token"], fb.get("refresh_token"))
            setup_label = "uat_admin"
            fallback_used = True
            ok, step, st = complete_setup(setup_tokens[0], "uat_admin")
        assert ok, ("setup could not be completed", setup_label, step, st)
        state.update({"setup_done": True, "setup_actor": setup_label})
        STATE.write_text(json.dumps(state))
    elif state.get("setup_actor") == "uat_admin":
        fu, fp = op_read("UAT_FACILITY_ADMIN_LOGIN_STAGING", "username"), op_read(
            "UAT_FACILITY_ADMIN_LOGIN_STAGING", "password"
        )
        fb = login(fu, fp)
        setup_tokens = (fb["token"], fb.get("refresh_token"))
        setup_label = "uat_admin"
        fallback_used = True
    for i, (vp, red) in enumerate([(DESK, False), (DESK, True), (MOB, False), (MOB, True)], start=1):
        shoot(
            pw,
            f"C{i}_onboarding_complete_{'mobile' if vp is MOB else 'desktop'}_{'reduced' if red else 'motion'}",
            "/setup/facility",
            vp,
            red,
            '[data-testid="onboarding-complete-panel"]',
            True,
            "onboarding_completion",
            tokens=setup_tokens,
        )
    if fallback_used:
        st, r = call("POST", "/onboarding/reset", {}, token=setup_tokens[0])
        say("uat_admin progress reset:", st)
        state["setup_actor"] = "uat_admin_reset"
        STATE.write_text(json.dumps(state))
    shoot(
        pw,
        "C9_denied_route_medications_desktop",
        "/medications",
        DESK,
        False,
        '[data-testid="medications-page"]',
        False,
    )

(OUT / "results.json").write_text(
    json.dumps(
        {
            "api": API,
            "frontend": FE,
            "account_id_prefix": (state.get("user_id") or "")[:8],
            "summary_at_start": {
                k: summ.get(k) for k in ("total_horses", "meds_missed", "active_injuries", "overdue_invoices")
            },
            "setup_actor": state.get("setup_actor"),
            "shots": SHOTS,
            "log": log,
        },
        indent=2,
    )
)
say("done:", len(SHOTS), "shots in", OUT)
