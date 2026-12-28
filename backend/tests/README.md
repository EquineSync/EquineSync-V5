# Backend Tests and CI Evidence Model

The backend suite is now collected and run by GitHub Actions, but the jobs have
different governance meanings.

| Job | Status role | Meaning |
| --- | --- | --- |
| Backend suite is collectable | Required check on `main` (branch protection, strict) | Every intended backend test module imports and collection completes. |
| Frontend build | Required check on `main` (branch protection, strict) | The frontend dependency install and bundle build complete. |
| Backend tests (shard K of 8) | Not required; the gate waits for all eight | Each runs about an eighth of the non-live suite by measured time, as whole files, against its own MongoDB replica set and uploads its JUnit and pytest summary. |
| Backend known-failure non-regression gate | Required check on `main` (branch protection, strict; with the baseline at zero since FD-2026-09-14-02 it fails on any failing test) | Merges the eight shards' results into one run of the full non-live backend set, compares current failures/errors to the reviewed baseline, and fails on new regressions or inventory-control failures. |

No job uses blanket skips, blanket `xfail`, weakened assertions, or
fake-success wrappers to hide failures. The backend gate captures the raw pytest
exit code and JUnit output, then lets the reviewed known-failure ratchet decide
the job result.

## Sharding in CI

Since 31 Oct 2026 the non-live suite runs as separate jobs, "Backend tests (shard K of
8)" (four until 12 Nov, when four ran 25–26 minutes against the 30-minute cap; six until 15 Dec, when the slowest took 36), each on its own runner with its own MongoDB replica set. The single job took
about 42 minutes of tests then (about 76 by 12 Nov, 158 by 15 Dec). `backend/scripts/ci_shards.py split` assigns whole test
files to shards, longest first by the measured times in `ci_shard_durations.json`;
a file it has no time for weighs the median. Every test file lands in exactly one
shard. The files that grade the frontend build (`FRONTEND_BUILD_FILES`) stay
together, so only one shard builds the bundle; the split counts that build
(`FRONTEND_BUILD_SECONDS`, 3 minutes) so that shard gets less test time.

**Refreshing the times.** The suite grows, so the times go stale and one shard
drifts toward the 30-minute job cap (12 Nov 2026: shard 2 at 25–27 minutes,
from times last measured on 9 Nov). To refresh, download every
`backend-shard-K` artifact of one or two recent green `main` runs, add each
file's time with `ci_shards.py durations --junit <junit-shard.xml>` (averaging
across runs), give the live-only files 0 (they are deselected), and write
`ci_shard_durations.json`. `ci_shards.py plan --shards 8` should then show eight
equal shards. On 12 Nov the measured total was about 77 minutes, about 13 per shard.
On 13 Dec it was about 122 minutes, about 21 per shard. By then 275 test files had no
time and weighed the median, and one shard reached the 30-minute cap. A file with no
time of its own is the first sign that the times are stale. Files can also outgrow
their times: on 15 Dec the mean of eight green `main` runs was about 158 minutes, about
20 per shard with eight. Ten files made up more than half of the growth since 13 Dec,
eight of them `test_sample_barn_*`, though only about 20 files had no time.

**The cap is 40 minutes since 13 Dec.** After the refresh, the same plan ran one shard
in 19 minutes on one run and 29 on another, because runners vary in speed. The cap
was 30. Equal plans cannot absorb that spread, so the cap now leaves room for a slow
runner. If the slowest shard of green runs nears 35 minutes, add a shard: change the
matrix and the count that `test_matrix_split_and_merge_agree_on_the_shard_count`
checks.

The required job "Backend known-failure non-regression gate" waits for all eight.
It merges their reports with `ci_shards.py merge`, which refuses a missing shard
or a file in two shards or in none, and runs `ci_known_failure_gate.py` unchanged
on the merged JUnit and pytest summary. "Backend suite is collectable" now also
writes the live and non-live inventories that the gate reads. Whole-file shards
keep the counts additive, so the gate sees exactly what a single run would report.

Measured before the switch (#795, 31 Oct 2026): run 41233886852 took 13m13s
end to end, against 45–50 minutes for the single job. The four shards took
11.4, 9.9, 12.0 and 11.5 minutes and the gate 11 seconds. It selected the same
11,379 nodes as the unsharded collection of the same tree, with no failures.
Against the nearest full main run, it dropped no node.

To refresh the timings, follow **Refreshing the times** above. A gate's merged
`backend-test-report` (`junit-backend.xml`) can stand in for the shard
reports, but `durations` leaves out the live-only files (they have no test
cases there), so add them at 0 before writing the file.

A test that only fails under sharding depends on another file's leftover
state. Fix it with fixtures that seed what it needs, and never add it to the
baseline.

## Checks on a Draft, and on Request

CI skips the shards, the gate and the component tests while a pull request is a
draft. `.github/workflows/on-demand-checks.yml` ("Draft and on-demand checks")
runs chosen tests on GitHub's runners in the meantime. None of its jobs is a
required check, and it changes nothing that `ci.yml` runs.

**Every push to a draft** runs the source scans: the backend test files that
read files they do not own. One exception: a draft that conflicts with main
gets no scans, because GitHub starts no pull-request run for it until the
conflict is gone. Marking a draft ready cancels scans still running, since
CI's full run takes over. `backend/scripts/ci_on_demand.py` chooses them: a
file that walks the tree (`rglob`, `glob`, `os.walk`, `iterdir` and the like), a file named
in its `ALSO` list, and a file that reads frontend source. These are the tests
a run of the files near a change does not reach. The last group is left out
only when every changed file is under `backend/`: many of those files read
docs, scripts or workflows too. Some of them read backend source as well
(`test_broadcast_bell_links.py` reads `core/broadcasts.py`), so for a backend
change also run the tests that name the file you changed. To see the list and
its measured time:

```bash
python backend/scripts/ci_on_demand.py scans                # every scan file
python backend/scripts/ci_on_demand.py scans --no-frontend  # for a change wholly under backend/
```

**On request**, start a run on the branch to test and name what to run:

```bash
# Named backend files:
gh workflow run on-demand-checks.yml --ref <branch> \
  -f backend=files -f backend_files="backend/tests/test_a.py backend/tests/test_b.py"

# The whole non-live suite, in CI's shards:
gh workflow run on-demand-checks.yml --ref <branch> -f backend=full

# Named component tests, or all of them:
gh workflow run on-demand-checks.yml --ref <branch> -f frontend=files \
  -f frontend_files="frontend/src/pages/Today.test.jsx"

# Find the run (its name carries the ref), then read it:
gh run list --workflow on-demand-checks.yml --event workflow_dispatch --limit 5
gh run view <run-id>
```

`backend` is `none`, `files`, `scans` or `full`; `frontend` is `none`, `files`
or `all`. A run tests the branch it is started on, at its head, and no input
names another ref: a run started on `main` never executes another branch's
code. The first job's summary names the commit tested. File names are checked
against that commit before anything runs, and a name that is not a test file
there stops the run. A named list and the scans are
split across up to four runners by measured time; `full` is exactly CI's
split. Each backend job has its own MongoDB replica set, as a CI shard has.

What a run means:

- A red backend job is a failed test, since the baseline lists no known failure.
- `full` does not run the gate's inventory checks (collection counts, skipped
  tests, the live allowlist). Only the ready run does.
- The branch must hold `.github/workflows/on-demand-checks.yml`. A branch cut
  before it landed needs main brought in first.
- A run on request tests the branch as it is, not merged with main. To test
  the tree CI will test, bring main into the branch first.

## Known-Failure Ratchet

`backend/tests/ci_known_failure_baseline.json` is the single source of truth
for the reviewed baseline. Read the numbers from the file itself rather than
from this page: `baseline_commit` and `baseline_generation.timestamp_utc` say
which commit the baseline was measured on, `counts` holds the collected /
selected / passed / failed / errored / skipped totals, and
`known_failure_or_error_nodes` lists every accepted failing node. The gate
validates that the node list matches `counts.failed + counts.errors`, so the
JSON cannot silently disagree with itself; a copy of those numbers here can,
and has, drifted from it.

```bash
python -c "import json; print(json.load(open('backend/tests/ci_known_failure_baseline.json'))['counts'])"
```

Every baseline change is logged in the file's `baseline_count_adjustments`
list with a timestamp and rationale.

The full non-live set still runs:

```bash
python -m pytest backend/tests -m "not live" --junitxml=junit-backend.xml -rf -q
```

The gate may pass while known failures remain only when every current failure or
error is already listed in the reviewed baseline and the collection/inventory
controls still pass. It fails if a new failure or error appears, collection
decreases, selected non-live inventory decreases, the live inventory expands
without baseline review, parsing fails, or the baseline is missing/malformed.

Selected inventory means named pytest testcases, including each full parameter
suffix. The JUnit named identities must equal the explicit non-live collection
identities, with no duplicates, missing cases or unexpected replacements. The
gate counts passed/failed/errored/skipped named cases from their XML children
and checks the corresponding suite attributes, including skipped counts.

Pytest 9 can include passing subtests in the JUnit suite's aggregate `tests`
attribute without creating extra named testcase nodes. The required
`--pytest-output` is the existing captured terminal output: its final complete
summary must independently agree with all named outcome and deselection counts.
Only an explicit passing-subtest count may explain aggregate inflation:
`suite.tests = named testcase count + passing subtests`. Missing, malformed or
contradictory summaries and unsupported unsuccessful-subtest shapes fail closed.
Passing subtests are displayed separately; they neither increase selected
inventory nor hide any failure, error or skip. The baseline and live allowlist
remain unchanged.

New failures must not be added automatically. Any baseline expansion requires a
direct baseline-file change, written rationale, identification of the newly
accepted failing tests, separate review, and no claim that the underlying
behavior is accepted for release. When a known failure is fixed, remove that
node from the baseline in the same PR or in a tightly scoped baseline-reduction
follow-up.

## Marker Methodology

`live` is the only marker that changes the backend test selection used by CI.
It is assigned from `backend/tests/live_test_allowlist.txt`, a reviewed list of
repository-relative pytest selectors.

The allowlist also carries an "Archived-evidence suites" section
(FD-2026-09-14-02): Build-Next, RF18, and RF19 tests that assert a V4 closure
package exists at the repo root or under `outputs/`. Those packages were not
imported into V5 (see `docs/BUILD_NEXT_EVIDENCE_ARCHIVE.md`), so the tests are
deselected the same way live tests are, their scripts still run and report
`blocked`, and a suite comes back off the list in the PR that repeats its
evidence capture in V5. The listing approves nothing.

The allowlist uses two selector forms:

| Form | Meaning |
| --- | --- |
| `backend/tests/test_example.py::*` | Every currently collected test in that module requires a separately deployed and seeded API. |
| `backend/tests/test_example.py::test_name` | Only that reviewed test is live; other tests in the same file remain CI-runnable. |

Source-pattern scanning is now an audit signal only. It does not decide whether
a test is excluded from `-m "not live"`.

The auxiliary markers are preliminary inventory markers:

| Marker | Assignment basis | Limitation |
| --- | --- | --- |
| `behavioral` | Per-test source or fixture signal indicating FastAPI `TestClient` usage. | A candidate/proxy for in-process product behavior, not a fully validated behavioral-coverage count. |
| `artifact` | Per-test source signal involving `outputs/`. | Does not prove every generated-artifact dependency has been classified. |
| `sourcegrep` | Per-test source signal involving `read_text()`. | Indicates source-text inspection, not product execution. |

Category markers can overlap. They do not skip tests and they do not change
assertions.

## Running Locally

Run all commands from the repository root.

```bash
# Collection guardrail. This should stay green and needs no MongoDB service.
python -m pytest backend/tests --collect-only -q

# CI-runnable backend measurement set. Requires MongoDB.
python -m pytest backend/tests -m "not live" --junitxml=junit-backend.xml -rf -q 2>&1 | tee pytest-output.txt

# Compare a completed non-live run against the reviewed baseline.
python backend/tests/ci_known_failure_gate.py \
  --baseline backend/tests/ci_known_failure_baseline.json \
  --junit junit-backend.xml \
  --collect-log collect.log \
  --live-collect-log live-collect.txt \
  --not-live-collect-log not-live-collect.txt \
  --pytest-output pytest-output.txt \
  --pytest-exit-code-file pytest-exit-code.txt

# Explicit live inventory. Requires a running, seeded API if executed.
python -m pytest backend/tests -m live --collect-only -q

# Everything, with no marker exclusion.
python -m pytest backend/tests
```

### Background loops that write audit rows are off in tests

The session `TestClient` keeps the real app's lifespan loops running for the
whole session, and they write through the module-global `core.audit.db`. A test
that patches the audit store with a fake therefore also receives any row a loop
writes while it runs. In `test_admin_audit_durability_p01e.py` that broke, at
random, exact `store.rows` assertions (AD26, AD33) and AD9's
`fail_on_call` write count (all on 31 Oct 2026). `conftest.py` turns off every
always-on loop that writes an audit row (`DISABLE_DUNNING_TICK`,
`DISABLE_SUBSCRIPTION_EMAIL_DISPATCHER`, `DISABLE_RETENTION_JOB`,
`DISABLE_COMMUNITY_HELP_ESCALATION`). The adulthood and provider-dormancy loops
also write audit rows but stay idle, because tests leave their feature switches
unset. `test_ci_environment_defaults.py` fails if a loop that calls
`audit.job_pass`, or one listed there as writing through a callee, is left on,
or if a feature-gated one has its feature switched on. Tests of each pass
call it directly, so they still run. When you add a loop that writes audit
rows, add its switch to `TEST_ENV_DEFAULTS`.

### Sandbox startup cost when MongoDB is unreachable

In a sandbox with no MongoDB at all (no service, no binary — not just a
misconfigured connection string), the FIRST test that touches the app pays a
fixed ~280s tax, even a test with zero MongoDB dependency of its own. Cause:
`conftest.py`'s autouse, session-scoped `keep_app_client_open`/`app_client`
fixture boots the real FastAPI app once per session, which runs its real
`on_startup()` — several independent index-creation/provisioning blocks, each
retrying against Motor's default 30s server-selection timeout with no
internal backoff, so each new independent block adds about 30s. First
confirmed as 7 distinct real timeouts, ~215s total; measured again on 17 Dec
2026 with one test and MongoDB stopped: 254s of pytest time on `main` at
`719c78940`, and 280s with the `barn_ids` block (the unique index on
`barns.id`) added; again on 19 Dec 2026 at `77db2f1f`: 282s of pytest time
(286s wall) for `MONGO_URL=mongodb://localhost:27999 python -m pytest
"backend/tests/test_guardian_terms.py::test_startup_builds_the_index" -q`
with nothing listening on that port. Only an independent block adds a timeout:
#2102's `guardian_terms` index step is nested inside the Task Engine block, whose
first index call times out and skips the rest, so it adds nothing. Present in a Mongo-less sandbox regardless of whether
PR #30's CI reachability gate exists (that gate governs how CI classifies an
unreachable MongoDB — pass,
skip, or hard-fail — not how long `on_startup()` itself takes to give up).
Against a reachable MongoDB (real CI's `mongo:7` service included), the same
calls succeed in milliseconds and this cost does not appear. Not fixed —
this note exists so the next person hitting a slow local run doesn't have to
re-derive the cause.

Most executable backend tests need MongoDB. CI uses `mongo:7` and sets:

```text
APP_ENV=test
MONGO_URL=mongodb://localhost:27017
DB_NAME=equinesync_ci
RATE_LIMIT_ENABLED=false
```

The test defaults in `conftest.py` are test-only defaults. They use
`setdefault`, so explicit environment values win. `APP_ENV=test`, wildcard CORS,
placeholder Stripe/Resend keys, and disabled rate limiting are not production
configuration and must not be used as deployment evidence.

## Shared Fixtures

`conftest.py` provides:

- `mongo_db`: a unique empty database for tests that use the fixture directly.
- `app_database`: the concrete database named by `DB_NAME`, which is the
  database imported by the FastAPI application through `core.db`.
- `client`: a function-scoped `TestClient` that cleans `app_database` before and
  after use.

Do not claim `mongo_db` isolates application behavior by itself. Application
behavior is isolated only when the application is shown to use the cleaned
`app_database` or an equivalent dependency override.

### Inserting training programs or enrollments directly

`training_programs` and `training_enrollments` each have a unique, non-partial
index on `(barn_id, create_request_id)`. Every row the app writes sets
`create_request_id`, so a raw test row without one collides with any other such
row in the same barn once the index exists on the shared test database. Insert
through `training_fixtures.insert_enrollment` / `insert_program` (or
`with_request_id`), or set `create_request_id` yourself. The production index is
left as it is: changing a same-named index would fail on existing databases.

## Retained Failure Families

Generated artifact failures involving `outputs/` remain unresolved. They must
not be deleted, blanket-skipped, blanket-`xfail`ed, or hidden under this PR #3
hardening directive.
