# EquineSync V5 — local development notes

Everything below was checked against the files it cites. If a file changes,
re-check the claim before trusting it.

## Backend setup

**Python 3.11.** CI pins `PYTHON_VERSION: '3.11'` in `.github/workflows/ci.yml`,
and the known-failure baseline was generated on 3.11. Do not use Python 3.14:
`backend/requirements.txt` pins `grpcio-status==1.71.2` while
`google-api-core==2.30.3` requires `grpcio-status>=1.75.1` on 3.14, so the
pinned set has no solution there (`uv pip compile --python-version 3.14
backend/requirements-dev.txt` fails on exactly that conflict; 3.11, 3.12 and
3.13 resolve).

**Install from `backend/requirements-dev.txt`, not `requirements.txt`.**
`requirements.txt` is runtime-only. `requirements-dev.txt` includes it via
`-r requirements.txt` and adds `pytest==9.0.3` plus black, flake8, isort,
mypy, pycodestyle and pyflakes. Installing only `requirements.txt` leaves you
with no `pytest`. This matches what both CI backend jobs run.

```bash
# once
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements-dev.txt

# every new shell session
source .venv/bin/activate
```

**Environment.** `backend/server.py` calls `load_dotenv(ROOT_DIR / '.env')`
before importing `core.db`, which reads `MONGO_URL` and `DB_NAME` from
`os.environ` at import time (so both must be set or the app fails to import).
Copy `.env.example` to `.env` and set at minimum:

```text
MONGO_URL=mongodb://localhost:27017
DB_NAME=equinesync_local
JWT_SECRET=<any local value>
```

Run the API with `cd backend && uvicorn server:app` (the same start command
`render.yaml` uses).

## Local MongoDB

Most backend tests need a real, reachable MongoDB, and it must be a replica
set: many writes run in a transaction (dozens of backend modules use one),
and a standalone server refuses one. Three examples:

- A send with files stores its files' claim and the message in one
  transaction (FF-31-R002, `_store_with_attachments` in
  `backend/core/provider_messaging.py`). On a standalone the send answers 503
  and stores nothing. Its transaction tests are skipped locally, but other
  tests that send a file fail outright (for example
  `backend/tests/test_tasks_comms_e4.py:129-130` expects 200).
- Every send with a command key (a `request_id`), with files or without,
  stores its message and completes its send command in that same transaction
  (FF-31-R012 PR 2, `compose_message` in
  `backend/core/provider_messaging.py`). On a standalone such a send answers
  503 (`message_not_sent`), stores nothing and is declined. A send without a
  request id and without files still stores with a plain insert.
- A session refresh spends the old refresh token and stores its successor in
  one transaction (`rotate_refresh_token` in `backend/auth_security.py`). On a
  standalone `POST /api/auth/refresh` answers 503 ("Could not confirm the
  session refresh. Sign in again."), so a local session cannot be renewed when
  its access token runs out (`JWT_EXP_HOURS`, 4 hours by default). The tests in
  `backend/tests/test_atomic_refresh_rotation.py` have no replica-set skip:
  on a standalone they fail, all but the one that simulates a server without
  transactions.

CI starts a single-node `mongo:7` replica set
(`.github/workflows/ci.yml:195-199`) and makes it primary with
`backend/scripts/ci_mongo_replica.py` (`ci.yml:235-236`). Locally, do the same
with Docker:

```bash
# first time: start the member, then make it primary (with the venv active)
docker run -d -p 127.0.0.1:27017:27017 --name mongo-dev mongo:7 --replSet equinesyncCI --bind_ip_all
python backend/scripts/ci_mongo_replica.py

# subsequent runs (the container already exists and keeps its replica-set config)
docker start mongo-dev
```

A `mongo-dev` container made earlier as a standalone (without `--replSet`)
can't be turned into a member in place. Remove it with its volumes first,
which deletes its data, then run the two first-time commands above:

```bash
docker rm -f -v mongo-dev
```

The script can be run again safely: it accepts a set that is already initiated,
then checks that a transaction commits. It reads `MONGO_URL` from the shell
(default `mongodb://localhost:27017`), not from `.env`, and accepts only a
loopback URL with no credentials, database path or query.

With that running, `MONGO_URL=mongodb://localhost:27017` works for both the
app and the test suite.

## Running tests

Run from the repository root (`pytest.ini` lives there). `backend/tests/README.md`
is the authoritative description of markers and jobs.

```bash
# Collection guardrail: no MongoDB needed, should always be green.
python -m pytest backend/tests --collect-only -q

# The CI-runnable set. Needs MongoDB.
python -m pytest backend/tests -m "not live" -q
```

`-m "not live"` deselects only the tests allowlisted in
`backend/tests/live_test_allowlist.txt`, which need a separately deployed,
seeded API. Tests whose fixtures depend on `_require_mongo` are skipped
locally when MongoDB is unreachable, but fail the whole run in CI
(`GITHUB_ACTIONS` or `CI` set). `conftest.py` applies test defaults
(`APP_ENV=test`, `DB_NAME=equinesync_test`, rate limiting off) with
`setdefault`, so explicit environment values win.

### Known-failure gate

CI does not fail the backend job on pytest's exit code. It runs the non-live
suite in eight shards (`backend/scripts/ci_shards.py split`), merges their
reports (`ci_shards.py merge`, which refuses a missing shard), then
`backend/tests/ci_known_failure_gate.py` compares the result against the
reviewed baseline in `backend/tests/ci_known_failure_baseline.json`. The job
fails on a failure or error in a node the baseline doesn't list, on lower
collection counts, on a larger live allowlist, on more skipped tests than the
baseline records, or when the JUnit and pytest totals disagree (`evaluate` in
the gate script). The gate is skipped on draft pull requests (job
`backend-tests` in `.github/workflows/ci.yml`). A draft's pushes also get
the source scans (`.github/workflows/on-demand-checks.yml`, chosen by
`backend/scripts/ci_on_demand.py`), unless the draft conflicts with main:
GitHub starts no pull-request run for it, so it gets no scans. The same
workflow runs named test files or the whole suite on request;
`backend/tests/README.md` has the commands. A shard cancelled by a newer
push leaves its report missing, so that run's gate fails without any test
having failed.

The gate has six required arguments (`--baseline`, `--junit`,
`--collect-log`, `--live-collect-log`, `--not-live-collect-log`,
`--pytest-output`); `--pytest-exit-code-file` and `--summary-output` are
optional. `--pytest-output` is pytest's terminal output, and its last line
must be pytest's final summary line. To reproduce CI's evaluation locally,
produce the same inputs CI does, then run the gate:

```bash
python -m pytest backend/tests --collect-only -q 2>&1 | tee collect.log
python -m pytest backend/tests -m live --collect-only -q 2>&1 | tee live-collect.txt
python -m pytest backend/tests -m "not live" --collect-only -q 2>&1 | tee not-live-collect.txt
python -m pytest backend/tests -m "not live" --junitxml=junit-backend.xml -rf -q 2>&1 | tee pytest-output.txt

python backend/tests/ci_known_failure_gate.py \
  --baseline backend/tests/ci_known_failure_baseline.json \
  --junit junit-backend.xml \
  --collect-log collect.log \
  --live-collect-log live-collect.txt \
  --not-live-collect-log not-live-collect.txt \
  --pytest-output pytest-output.txt
```

**The baseline lists no known failures.** `ci_known_failure_baseline.json`
was generated 2026-09-01T22:10:17Z at `baseline_commit`
`eebcc2d7784938f2dca1d2254f4ee067743a540c` with 298 failures, and has since
been changed only by hand (see its `baseline_count_adjustments`). A cleanup
on 2026-09-14 took it to zero:
- 102 nodes that already passed on `main` were removed;
- 15 were fixed, then removed;
- the last 141, Build-Next / RF18 / RF19 evidence assertions that need
  closure packages produced in EquineSync-V4 and never imported into V5,
  moved to the live allowlist under founder decision FD-2026-09-14-02. They
  are deselected from CI, not fixed.

Its counts now read 3222 collected, 1892 non-live selected, 1330 live
deselected, 1892 passed, and 0 failed, errors and skipped. Because the
baseline records no skipped tests, a local run in which any test skips (for
example, with MongoDB unreachable or not a replica set) fails the gate even
when nothing failed. The baseline must never be expanded automatically; see
the expansion policy in the JSON file and in `backend/tests/README.md`.

### Sandbox without MongoDB: fixed ~280s startup cost

If no MongoDB is reachable at all, the first test that touches the app pays a
fixed cost of roughly 280 seconds, even a test with no Mongo dependency of
its own. `conftest.py`'s autouse, session-scoped `app_client` /
`keep_app_client_open` fixtures boot the real FastAPI app once per session,
which runs `on_startup()` in `backend/core/lifespan.py`. Its independent
index-creation and provisioning blocks each wait out Motor's default 30s
server-selection timeout with no backoff, so each new independent block adds
about 30s. Measured on 17 Dec 2026 with one test and MongoDB stopped: 254s of
pytest time on `main` at `719c78940`, and 280s once the `barn_ids` block
(the unique index on `barns.id`) was added; seven timeouts and ~215s were
observed earlier. Measured again on 19 Dec 2026 at `77db2f1f`: 282s of pytest
time (286s wall) for `MONGO_URL=mongodb://localhost:27999 python -m pytest
"backend/tests/test_guardian_terms.py::test_startup_builds_the_index" -q`, with
nothing listening on that port. A step nested inside another block adds
nothing: #2102's `guardian_terms` index step sits inside the Task Engine block,
whose first index call times out and skips the rest of it. This is documented as not fixed in
`backend/tests/README.md`. With a reachable MongoDB the same calls finish in
milliseconds and the cost does not appear.

## Frontend

`frontend/` must be installed with `npm ci --legacy-peer-deps` (React 19
against packages still declaring React 18); CI's `frontend-build` job and the
root `package.json` `build` script both do this. Node 24 per `NODE_VERSION`
in `ci.yml` and `engines.node` in `frontend/package.json` (Vercel's root directory is
`frontend/`, where `vercel.json` lives; Vercel retired Node 20 builds on 1 Oct
2026 and reads `engines.node` from that package file). The root `package.json`
carries the same pin for the repo-level build script.
