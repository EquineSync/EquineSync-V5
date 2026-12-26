"""Shared pytest configuration for the EquineSync backend suite.

Two things happen here, in this order, and the order matters:

1. **Import-time environment defaults** (below, at module scope). pytest imports
   ``conftest.py`` before it imports any test module, so this is the only place
   that can satisfy configuration which test modules and application modules
   read at *their* import time. Three such reads exist and each used to abort
   collection:

   - dozens of test modules call a module-level ``_base_url()`` that raises
     ``RuntimeError("REACT_APP_BACKEND_URL not configured")``;
   - the same helper falls back to reading ``frontend/.env``, which is
     gitignored and therefore absent in a clean checkout
     (``FileNotFoundError``);
   - ``core/db.py`` does ``os.environ['MONGO_URL']`` / ``['DB_NAME']``
     (``KeyError``).

   Setting the variables here makes the suite *importable*. It does not make
   failing tests pass: a test that needs a live seeded server still fails, it
   just fails as a test result instead of destroying the whole collection.

2. **Explicit live marking** (``pytest_collection_modifyitems``). The only
   marker that changes CI selection is ``live``. It is assigned from the
   reviewed selectors in ``live_test_allowlist.txt``. Source inspection remains
   available as an audit signal, but it no longer decides which tests run.

3. **The Mongo reachability gate** (``_require_mongo``, ``_mongo_reachability``,
   and the ``requires_mongo`` marker below). Every real-MongoDB-touching
   fixture in this suite -- ``mongo_client`` here, and each test file's own
   local ``db`` fixture -- depends on ``_require_mongo``, so a missing
   database in a dev sandbox that never had one produces one honest SKIP per
   affected test instead of a raw connection-refused error. This is a
   deliberate, narrow exception to "nothing here skips a test": it exists
   because a sandbox with no MongoDB at all is a real, common, and
   fundamentally different situation from CI's, where a `mongo:7` service
   container is always provisioned. In CI (``GITHUB_ACTIONS``/``CI`` set),
   the same gate never skips -- it fails the whole run once, loudly, via
   ``pytest.exit()`` at collection time (see ``pytest_collection_modifyitems``
   below), before any affected test's setup runs, so a missing database in
   CI is never mistaken for 527 independent test failures, and a
   ``pytest_runtest_logreport`` floor independently re-checks this so a
   requires_mongo skip cannot pass CI even if the primary check above it has
   a bug.
"""
from __future__ import annotations

import os
import pathlib
import sys
import time
import uuid
from functools import lru_cache

import pytest

# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

TESTS_DIR = pathlib.Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
REPO_ROOT = BACKEND_DIR.parent

# Application modules are imported as top-level packages (``core.*``,
# ``routes.*``, ``server``), so ``backend/`` must be importable regardless of
# which directory pytest was invoked from.
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _ci_classification import (  # noqa: E402 - depends on TESTS_DIR sys.path
    LIVE_ALLOWLIST_NAME,
    MARKER_ARTIFACT,
    MARKER_BEHAVIORAL,
    MARKER_LIVE,
    MARKER_SOURCEGREP,
    auxiliary_markers_for_item,
    is_live_nodeid,
    load_live_selectors,
    source_for_item,
)


# --------------------------------------------------------------------------
# Import-time environment defaults
# --------------------------------------------------------------------------

#: Deterministic so tokens minted in one test verify in another. Long enough and
#: not a placeholder, which is what ``core.config`` fail-fast checks require.
TEST_JWT_SECRET = "equinesync-test-jwt-secret-not-for-production-use"

#: Where ``live`` tests will try to reach a running API. Nothing is started for
#: them; they are expected to fail with a connection error unless a server is
#: actually up, and CI excludes them via ``-m "not live"``.
DEFAULT_BACKEND_URL = "http://127.0.0.1:8001"

TEST_ENV_DEFAULTS = {
    # Unblocks the module-level ``_base_url()`` helpers. Because they check the
    # environment first, this also stops them from reading the absent
    # ``frontend/.env``.
    "REACT_APP_BACKEND_URL": DEFAULT_BACKEND_URL,
    # Unblocks ``core/db.py`` and ``core.config.validate_config()``.
    "MONGO_URL": "mongodb://localhost:27017",
    "DB_NAME": "equinesync_test",
    # Must stay non-production: production mode turns every unset optional
    # setting into a hard startup failure.
    "APP_ENV": "test",
    "JWT_SECRET": TEST_JWT_SECRET,
    "CORS_ORIGINS": "*",
    # Rate limiting keyed on a shared in-process counter makes ordering-
    # dependent failures; tests that exercise it enable it explicitly.
    "RATE_LIMIT_ENABLED": "false",
    # The session TestClient outlives per-test audit-store monkeypatches, so a
    # loop that writes an audit row would land it in whichever test's fake
    # store is patched in at that moment. Every such loop is opt-in; direct
    # and manual tests of each pass still run. test_ci_environment_defaults.py
    # keeps this list complete.
    "DISABLE_DUNNING_TICK": "true",
    "DISABLE_SUBSCRIPTION_EMAIL_DISPATCHER": "true",
    "DISABLE_RETENTION_JOB": "true",
    "DISABLE_COMMUNITY_HELP_ESCALATION": "true",
    "DISABLE_SALE_ARRIVAL_SWEEP": "true",   # tests run the sweep themselves; a background pass would race them
    # Same: with HLC_FEATURES=merge_moves_records on in a test, a pass every minute claims an open merge run for
    # CLAIM_SECONDS, and the test's own /continue calls get the run back unworked (core/horse_merge_run.advance).
    "DISABLE_HORSE_MERGE_SWEEP": "true",
    "DISABLE_RIDER_HEALTH_PURGE_RETRY": "true",  # same: it would change deleted test accounts mid-run
    "DISABLE_DELETION_REMOVAL_RETRY": "true",    # same
    "DISABLE_DOCUSIGN_SIGNED_COPY_RETRY": "true",  # same: it would check test agreements mid-run
    # Same: 13 minutes after boot, then hourly, it would write provider credential queue notices mid-shard.
    "DISABLE_PROVIDER_CREDENTIAL_QUEUE_NOTICES": "true",
    # Same: the notice retries first run 7 (lesson) and 8 (hand-over) minutes after the session's app boots, then every
    # 15, so in a long shard a pass can land between a test's failed delivery and its next step and send what the test
    # means its route to send. It failed #1482's gate (run 43669124863,
    # test_a_side_that_agreed_before_a_late_delivery_is_not_asked). Tests that need a pass run the sweep themselves.
    "DISABLE_HANDOVER_NOTICE_RETRY": "true",
    "DISABLE_LESSON_NOTICE_RETRY": "true",
    "DISABLE_SAFEGUARDING_DECISION_RETRY": "true",  # recovery tests drive each pass explicitly
    "DISABLE_ESTIMATE_EXPIRY": "true",  # same: estimate expiry tests run the sweep themselves
    "DISABLE_GROUP_WAITLIST_RETRY": "true",
    "DISABLE_CALENDAR_LINK_EXPIRY": "true",  # tests drive expiry with their own clock
    # Inline AI originals now require explicit encrypted custody before dispatch.
    # Synthetic fixtures only: never a generated or production fallback key.
    "INPUT_RECOVERY_ENABLED": "true",
    "INPUT_RECOVERY_RETENTION_POLICY_ID": "test-only-not-production-authority",
    "INPUT_RECOVERY_ACTIVE_KEY_ID": "test-inline-original",
    "INPUT_RECOVERY_KEYRING_JSON": '{"test-inline-original":"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="}',
    # Third-party integrations must never be reached from a test run. These are
    # obvious non-credentials so a real call fails loudly rather than silently
    # hitting someone's sandbox.
    "STRIPE_API_KEY": "sk_test_equinesync_placeholder",
    "STRIPE_WEBHOOK_SECRET": "whsec_test_equinesync_placeholder",
    "RESEND_API_KEY": "re_test_equinesync_placeholder",
    "EMAIL_FROM": "tests@equinesync.invalid",
}


def apply_test_env_defaults(env=None) -> dict[str, str]:
    """Apply CI/test defaults without overwriting explicit values."""

    target = os.environ if env is None else env
    for key, value in TEST_ENV_DEFAULTS.items():
        target.setdefault(key, value)
    return TEST_ENV_DEFAULTS


apply_test_env_defaults()


# --------------------------------------------------------------------------
# Markers
# --------------------------------------------------------------------------

LIVE_TEST_ALLOWLIST = TESTS_DIR / LIVE_ALLOWLIST_NAME

# --------------------------------------------------------------------------
# Mongo reachability gate
#
# `requires_mongo` is informational/`-m`-selection only (per this file's own
# "no marker skips anything by itself" rule for the markers above) -- the
# actual skip-or-fail decision lives entirely in `_require_mongo` and the
# collection-time / runtest-logreport hooks below, never in the marker's
# mere presence.
# --------------------------------------------------------------------------

MARKER_REQUIRES_MONGO = "requires_mongo"


def _in_ci() -> bool:
    """GITHUB_ACTIONS is the platform-injected default on every GitHub
    Actions runner -- documented platform behavior, not something
    .github/workflows/ci.yml itself sets (it doesn't; checked). CI is
    checked too in case this ever runs under a different CI product that
    only sets the generic name. Not independently observable from a plain
    dev sandbox, since this sandbox is not itself a CI runner."""
    return bool(os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"))


@lru_cache(maxsize=1)
def _mongo_reachability() -> tuple[bool, str]:
    """Session-cached REAL connection probe: 3 attempts, 4s server-selection
    timeout each, 1.5s backoff between attempts. A cold-starting `mongo:7`
    CI service container needs real room to come up -- one fast attempt is
    not enough evidence to conclude "unreachable" and skip or fail an
    entire suite on. (CI's own "Wait for MongoDB" step in ci.yml already
    retries before pytest even starts; these retries are a cold-start
    backstop, not the sole defense.) Only ever concludes unreachable after
    every attempt fails, and only ever runs once per process thanks to the
    cache -- every one of the ~25 real-Mongo-touching fixtures in this
    suite calls this indirectly via `_require_mongo`.
    """
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError

    from core.mongo import mongo_client_kwargs

    url = os.environ.get("MONGO_URL", "")
    last_error = ""
    attempts = 3
    for attempt in range(attempts):
        try:
            c = MongoClient(url, serverSelectionTimeoutMS=4000, **mongo_client_kwargs(url))
            c.admin.command("ping")
            c.close()
            return True, ""
        except PyMongoError as exc:
            last_error = str(exc)
            if attempt < attempts - 1:
                time.sleep(1.5)
    return False, last_error


@pytest.fixture(scope="session")
def _require_mongo() -> None:
    """The one shared gate. `mongo_client` below and each test file's own
    local `db` fixture depend on this; skip (sandbox) or fail (CI)
    propagates automatically to everything built on top -- no per-test
    marker to remember, and a new test inherits this the moment its own
    fixture requests `_require_mongo`.

    Two outcomes, deliberately different:
      - Sandbox (no CI env set): SKIP. The common case this gate exists
        for -- a dev sandbox that has never had Mongo at all.
      - CI (GITHUB_ACTIONS or CI set): FAIL, never skip -- preserving
        `mongo_client`'s own original documented reasoning below
        ("a missing database in CI is a real infrastructure failure and
        should be visible as one"). In practice `pytest_collection_modifyitems`
        below already aborts the whole run once, cleanly, before any
        test's setup reaches this fixture at all in the common case; this
        branch is what fires if Mongo somehow looked reachable at
        collection time (a race) rather than the "never reachable at all"
        case this gate exists for. Either way, CI must never see a skip
        here, and the `pytest_runtest_logreport` floor below independently
        re-checks that this promise holds.
    """
    ok, detail = _mongo_reachability()
    if ok:
        return
    reason = f"MongoDB not reachable at {os.environ.get('MONGO_URL')} ({detail})"
    if _in_ci():
        pytest.fail(f"requires_mongo: {reason}")
    pytest.skip(f"requires_mongo: {reason}")


def pytest_collection_modifyitems(config, items):
    """Tag collected tests without using whole-module live heuristics.

    ``live`` is explicit and controls ``-m "not live"``. The other markers are
    preliminary per-test inventory signals only.
    """
    live_selectors = load_live_selectors(LIVE_TEST_ALLOWLIST)
    for item in items:
        nodeid = str(getattr(item, "nodeid", ""))
        if is_live_nodeid(nodeid, live_selectors):
            item.add_marker(getattr(pytest.mark, MARKER_LIVE))

        if "_require_mongo" in item.fixturenames:
            item.add_marker(getattr(pytest.mark, MARKER_REQUIRES_MONGO))

        source = source_for_item(item)
        for marker in auxiliary_markers_for_item(item, source):
            item.add_marker(getattr(pytest.mark, marker))

    # In CI, fail the whole run once, with one clear message, BEFORE any
    # affected test's setup runs -- rather than letting every one of N
    # dependent tests independently hit the same fixture failure and each
    # get reported as its own separate ERROR (pytest reports a session-scoped
    # fixture's setup failure once per consuming test, not once total).
    # `pytest.exit()` is pytest's own first-class "abort now, with this exit
    # code" API, handled in its core session-wrapping code rather than by
    # mutating session state from inside a hook.
    #
    # NEVER during a bare `--collect-only` invocation: no fixture ever
    # actually runs during collection, so there is no per-test setup
    # failure to prevent, and ci.yml's own "Backend suite is collectable"
    # job deliberately runs collect-only with no MongoDB service at all
    # ("collection must not require one" -- its own comment). This exact
    # gap broke that job on this PR's first CI run: confirmed via
    # config.getoption("collectonly") rather than assumed.
    if _in_ci() and not config.getoption("collectonly"):
        requires_mongo_items = [i for i in items if i.get_closest_marker(MARKER_REQUIRES_MONGO)]
        if requires_mongo_items:
            ok, detail = _mongo_reachability()
            if not ok:
                pytest.exit(
                    f"requires_mongo: MongoDB not reachable at "
                    f"{os.environ.get('MONGO_URL')} ({detail}) -- "
                    f"{len(requires_mongo_items)} collected test(s) require it. "
                    f"Failing the whole run now (CI detected via GITHUB_ACTIONS/CI) "
                    f"instead of letting each affected test fail setup individually.",
                    returncode=1,
                )


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """The floor. Deliberately independent of `_require_mongo`'s own CI
    branch and of the collection-time abort above: the instant ANY
    requires_mongo test is observed being SKIPPED while `_in_ci()` is true,
    abort immediately via `pytest.exit()` -- a verified mechanism (see
    conftest test coverage), not a `session.exitstatus` assignment inside
    `pytest_sessionfinish`, which is unreliable (already computed by then;
    may be overwritten or ignored depending on hook ordering across
    plugins). This exists so a bug in either defense above -- or some
    future path that reaches a skip a different way -- still can't let a
    requires_mongo skip pass CI silently.
    """
    if report.when == "setup" and report.skipped and MARKER_REQUIRES_MONGO in report.keywords:
        if _in_ci():
            pytest.exit(
                f"requires_mongo floor: {report.nodeid} was SKIPPED while "
                f"CI is set -- an unreachable database in CI must never "
                f"pass as a skip. Aborting immediately.",
                returncode=1,
            )


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def test_environment():
    """Session guard that keeps the test configuration in force.

    The defaults are applied at import time (they have to be), but an
    application module or an over-eager test can clear them mid-run. Restoring
    them here means a later module's import-time read still succeeds.
    """
    apply_test_env_defaults()
    yield TEST_ENV_DEFAULTS


@pytest.fixture(scope="session")
def jwt_secret(test_environment):
    """The deterministic signing secret used across the run."""
    return os.environ["JWT_SECRET"]


@pytest.fixture(scope="session")
def backend_base_url(test_environment):
    """Base URL the ``live`` suites target, without the ``/api`` prefix."""
    return os.environ["REACT_APP_BACKEND_URL"].rstrip("/")


@pytest.fixture(scope="session")
def mongo_url(test_environment):
    return os.environ["MONGO_URL"]


@pytest.fixture(scope="session")
def mongo_client(mongo_url, _require_mongo):
    """A pymongo client.

    Uses ``pytest.fail`` rather than ``skip``: a missing database in CI is a
    real infrastructure failure and should be visible as one.
    (``_require_mongo`` above already handles the "never reachable at all"
    case correctly for both sandbox and CI; this still fails loud on its
    own if Mongo answered the initial probe and then died before this ping
    -- a different, narrower case than the one ``_require_mongo`` covers.)
    """
    from pymongo import MongoClient

    from core.mongo import mongo_client_kwargs

    client = MongoClient(
        mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url)
    )
    try:
        client.admin.command("ping")
    except Exception as exc:  # noqa: BLE001 - surfaced verbatim to the report
        client.close()
        pytest.fail(f"MongoDB is not reachable at {mongo_url}: {exc}")
    yield client
    client.close()


@pytest.fixture
def mongo_db(mongo_client):
    """An empty, uniquely named database, dropped when the test finishes.

    Per-test rather than per-session so no test can observe another's writes.
    """
    name = f"equinesync_test_{uuid.uuid4().hex[:12]}"
    try:
        yield mongo_client[name]
    finally:
        mongo_client.drop_database(name)


def _clear_database(database) -> None:
    for collection_name in database.list_collection_names():
        if collection_name.startswith("system."):
            continue
        database[collection_name].delete_many({})


@pytest.fixture
def app_database(mongo_client):
    """The concrete Mongo database handle the FastAPI app imports from core.db."""

    return mongo_client[os.environ["DB_NAME"]]


@pytest.fixture
def isolated_app_database(app_database):
    """Clean the application database around each shared-client test."""

    _clear_database(app_database)
    yield app_database
    _clear_database(app_database)


@pytest.fixture(autouse=True)
def forget_built_indexes():
    """G-100: no set of built indexes can see an index, collection or database dropped under it, and tests drop them.
    Forget every set registered in core/index_ready.py before each test, so a test starts with no index a registered
    set remembers. A test that drops one of those indexes and then goes on using that database clears the sets
    itself."""
    from core import index_ready

    index_ready.forget_all()
    yield


@pytest.fixture(scope="session")
def app(test_environment):
    """The assembled FastAPI application (``server:app``)."""
    from server import app as fastapi_app

    return fastapi_app


@pytest.fixture(scope="session")
def app_client(app):
    """A shared TestClient so app shutdown runs once per pytest session.

    The application owns a module-level Motor client. Closing the TestClient
    after every test runs app shutdown and closes that shared async client, then
    later tests reuse a closed handle. Per-test data isolation still comes from
    the function-scoped ``isolated_app_database`` fixture below.
    """
    from contextlib import ExitStack

    from fastapi.testclient import TestClient

    with ExitStack() as lifespan:
        # Starting the assembled app provisions the development catalog. An empty
        # key seeds its local plans without a request to the real Stripe API.
        with pytest.MonkeyPatch.context() as startup:
            startup.setenv("STRIPE_API_KEY", "")
            test_client = lifespan.enter_context(TestClient(app))
        yield test_client


@pytest.fixture(scope="session", autouse=True)
def keep_app_client_open(app_client):
    """Prime the shared app client before direct asyncio tests bind Motor.

    Several older source/proof tests call application helpers through
    ``asyncio.run(...)``. If those run before any real app-client test, Motor can
    cache that temporary loop and later product-route tests inherit a closed
    loop. Keeping the session TestClient open from the beginning preserves the
    existing shared-client strategy while making the order explicit.
    """
    yield


@pytest.fixture
def client(app_client, isolated_app_database):
    """A ``TestClient`` bound to the real application.

    In-process, so it needs no running server — this is the fixture behavioral
    tests should use.

    The app imports a module-level ``core.db.db`` handle from ``DB_NAME``. This
    fixture therefore cleans that exact database before and after the client is
    yielded; ``mongo_db`` alone does not isolate application behavior.
    """
    yield app_client


@pytest.fixture
def recovery_inbox(monkeypatch):
    """Capture links from rendered auth messages in this test process only."""
    import re
    from urllib.parse import parse_qs, urlsplit
    import mailer
    from routes import auth

    messages = []

    async def deliver(*, to, template, variables, base, **kwargs):
        messages.append((to, mailer.render(template, variables, base=base)))
        return {"status": "sent"}

    def latest(address, path):
        for recipient, html in reversed(messages):
            if recipient == address:
                for href in re.findall(r'href="([^"]+)"', html):
                    url = urlsplit(href)
                    if url.path == path:
                        return parse_qs(url.query)["token"][0]
        pytest.fail("Expected link was absent from the synthetic inbox")

    monkeypatch.setenv("APP_BASE_URL", "https://inbox.example.test")
    monkeypatch.setattr(auth, "send_email", deliver)
    return latest
