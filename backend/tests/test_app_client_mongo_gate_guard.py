"""tests/test_app_client_mongo_gate_guard.py — static-scan guard that no
test requests `app_client` without also requesting one of the fixtures
that route through the real-MongoDB reachability gate (`_require_mongo`
in conftest.py).

Why this exists, precisely (see the CI-Mongo-gate conversation this test
was written for): `app_client` builds the real FastAPI app and runs its
startup lifecycle (`core/lifespan.py::on_startup`), which does make real,
direct MongoDB calls through the app's own module-level Motor client --
but every one of those calls is wrapped in a blanket
`try/except Exception: log-and-continue` (fail-open in non-production
`APP_ENV`), so an unreachable database there is silently swallowed, not
surfaced. The actual exposure is a test that uses `app_client` to reach a
route whose *handler* queries the database directly -- ordinary handlers
have no such safety net, and would hang for Motor's own connection
timeout before raising, completely outside `_require_mongo`.

Today this is a non-issue: `client` (the fixture almost every behavioral
test actually uses) is defined as
`def client(app_client, isolated_app_database):`, so any test using
`client` gets `isolated_app_database` -> `app_database` -> `mongo_client`
-> `_require_mongo` pulled into its fixture closure automatically,
regardless of what the test function's own signature lists. The gate is
structural, not conventional, for every *existing* test.

The one way to bypass it is a test that requests `app_client` DIRECTLY,
skipping `client` entirely. Nothing does that today (this test is exactly
what proves that), but nothing stops a future test from doing it and then
making a real DB-touching call through the app -- deliberately NOT
"solved" by making `app_client` itself depend on `_require_mongo`: that
fixture is pulled in by `keep_app_client_open`
(`autouse=True, scope="session"`), which runs unconditionally for every
test in the whole session, Mongo-touching or not (e.g. this repo's
fake-DB-only router tests). Gating `app_client` itself would skip or fail
the ENTIRE suite the moment Mongo is unreachable, not just the tests that
actually need it -- a much larger blast radius than the problem being
solved. A static, reviewable guard is the correct fix instead: this file
makes "a test slips through ungated" a CI failure the moment it happens,
rather than a latent hang.

Purely a STATIC SCAN via `ast` (immune to wrapped/multi-line function
signatures, unlike a naive line-based grep -- see the guard's own
development history) -- NO import-time hook, NO runtime behavior, cannot
affect production paths, cannot be bypassed by forgetting to import a
module. Matches the pattern established by
tests/test_admin_portal_route_lock_guard.py.
"""
from __future__ import annotations

import ast
import pathlib

TESTS_DIR = pathlib.Path(__file__).resolve().parent

# Fixtures that already route through `_require_mongo` (directly, or
# transitively via conftest.py's own chain: mongo_client -> mongo_db /
# app_database -> isolated_app_database -> client). A test requesting
# `app_client` alongside any one of these is fully covered.
SAFE_ALONGSIDE_APP_CLIENT = {
    "client", "isolated_app_database", "app_database", "mongo_client", "mongo_db",
}


def _test_functions_requesting_app_client():
    """Yield (file, lineno, function_name, param_names) for every
    `def test_*` across the suite whose parameter list includes
    `app_client`. AST-based so a parameter on a wrapped signature line is
    never missed."""
    for path in sorted(TESTS_DIR.glob("test_*.py")):
        src = path.read_text()
        try:
            tree = ast.parse(src, filename=str(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                params = {a.arg for a in node.args.args}
                if "app_client" in params:
                    yield path.name, node.lineno, node.name, params


def test_no_test_uses_app_client_without_a_mongo_gated_fixture():
    """The guard. Every `app_client`-requesting test must also request at
    least one fixture in SAFE_ALONGSIDE_APP_CLIENT, so it's covered by
    `_require_mongo` structurally, not by convention."""
    ungated = []
    for fname, lineno, testname, params in _test_functions_requesting_app_client():
        if not (params & SAFE_ALONGSIDE_APP_CLIENT):
            ungated.append(f"{fname}:{lineno} {testname}(...)")

    assert not ungated, (
        "Test(s) request `app_client` directly without also requesting "
        "`client` (or isolated_app_database/app_database/mongo_client/"
        "mongo_db), so they bypass the `_require_mongo` reachability gate "
        "entirely -- a real DB-touching call through the app in such a "
        "test would hang on Motor's own connection timeout instead of "
        "cleanly skipping (sandbox) or failing fast (CI):\n  "
        + "\n  ".join(ungated)
        + "\n\nFix: add `client` (preferred -- it already includes "
        "isolated_app_database) to the test's parameters instead of using "
        "`app_client` directly, unless the test provably never causes the "
        "app to touch the database (rare; if so, this list needs a "
        "reviewed, documented exception, not a silent bypass)."
    )
