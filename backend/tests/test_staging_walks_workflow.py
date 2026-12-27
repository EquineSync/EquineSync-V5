"""Scripted staging walks (route decision D2, 27 Dec 2026): what keeps them safe.

.github/workflows/staging-walks.yml signs in on staging with script-only
accounts whose details are secrets. These tests hold the rules that make that
safe, so a later edit that breaks one fails here first:
- it starts only by hand or on the timer, from main; never from a pull request;
- only the walk step and the sealing step see a secret, each only its own;
- the dispatch input is read in one place only and never becomes part of a
  shell command;
- the target is the staging pair, the browser cannot resolve a production
  host, and no spec sends a request of its own;
- only result.json, the sealed evidence and the summary are uploaded;
- every walk in walks/rows.json has one spec file naming the same row and
  person, and no spec does anything that saves, sends or agrees.

Each rule is checked by its exact expected shape, not by looking for known bad
ones: an allowlist of expressions, actions and upload paths, so a new form of
the same mistake fails too.
"""
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/staging-walks.yml"
WALKS = ROOT / "walks"
STAGING_SITE = "https://equine-sync-v5-git-main-equine-sync.vercel.app"
STAGING_API = "https://equinesync-api-app-development.onrender.com"

PLAN_IF = (
    "github.ref == 'refs/heads/main' && "
    "(github.event_name == 'workflow_dispatch' || github.event_name == 'schedule')"
)
ROWS_EXPRESSION = "github.event_name == 'schedule' && 'all' || inputs.rows"

# Every expression that may name a secret, and the one place it may stand:
# (job, step name, env key).
SECRET_EXPRESSIONS = {
    "secrets[format('WALK_{0}_EMAIL', matrix.person)]": ("walk", "Walk the row", "WALK_EMAIL"),
    "secrets[format('WALK_{0}_PASSWORD', matrix.person)]": ("walk", "Walk the row", "WALK_PASSWORD"),
    "secrets.WALK_EVIDENCE_KEY": ("walk", "Seal the screenshots", "WALK_EVIDENCE_KEY"),
}

ALLOWED_ACTIONS = {
    "actions/checkout@v7",
    "actions/setup-node@v7",
    "actions/upload-artifact@v7",
    "actions/download-artifact@v7",
}

# (job, artifact name) -> the exact paths that artifact may hold.
UPLOADS = {
    ("walk", "walk-row-${{ matrix.run }}"): [
        "walks/results/${{ matrix.run }}/result.json",
        "walks/results/${{ matrix.run }}/evidence.sealed",
    ],
    ("summary", "walk-summary"): ["summary.json"],
}


def _workflow():
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _code():
    """The workflow without its comment lines."""
    raw = WORKFLOW.read_text(encoding="utf-8")
    return "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("#"))


def _expressions(text):
    return [e.strip() for e in re.findall(r"\$\{\{(.*?)\}\}", text, flags=re.S)]


def _steps(job):
    return _workflow()["jobs"][job]["steps"]


def _step(job, name):
    matches = [s for s in _steps(job) if s.get("name") == name]
    assert len(matches) == 1, f"{job} has {len(matches)} steps named {name!r}"
    return matches[0]


def _walk_files():
    skip = {"node_modules", "results", "test-results"}
    for path in sorted(WALKS.rglob("*")):
        if path.is_file() and not skip.intersection(path.relative_to(WALKS).parts) and path.name != "package-lock.json":
            yield path


def _specs():
    return sorted((WALKS / "rows").glob("*.spec.js"))


def test_starts_only_by_hand_or_on_the_timer():
    triggers = _workflow()["on"]
    assert set(triggers) == {"workflow_dispatch", "schedule"}
    code = _code()
    for forbidden in ("pull_request", "pull_request_target", "workflow_run", "workflow_call", "repository_dispatch"):
        assert forbidden not in code, forbidden


def test_runs_from_main_only_and_reads_secrets_through_the_environment():
    jobs = _workflow()["jobs"]
    assert set(jobs) == {"plan", "walk", "summary"}
    assert jobs["plan"]["if"] == PLAN_IF
    assert jobs["walk"]["needs"] == "plan"
    assert "if" not in jobs["walk"], "the walk job runs only when the plan job ran"
    assert jobs["walk"]["environment"] == "staging-walks"
    assert _workflow()["permissions"] == {"contents": "read"}
    for name, job in jobs.items():
        assert "permissions" not in job, name
        assert "environment" not in job or name == "walk", name


def test_secrets_appear_only_as_the_three_expressions_in_their_own_steps():
    code = _code()
    found = [e for e in _expressions(code) if re.search(r"\bsecrets\b", e)]
    assert sorted(found) == sorted(SECRET_EXPRESSIONS), found
    # No other mention of secrets at all: toJSON(secrets), `secrets: inherit`, ...
    assert len(re.findall(r"\bsecrets\b", code)) == len(SECRET_EXPRESSIONS)
    for expression, (job, step_name, key) in SECRET_EXPRESSIONS.items():
        assert _step(job, step_name)["env"][key] == "${{ " + expression + " }}"
    data = _workflow()
    assert data["env"] == {"NODE_VERSION": "24"}
    for name, job in data["jobs"].items():
        for value in (job.get("env") or {}).values():
            assert "secrets" not in str(value), name
    assert data["jobs"]["walk"]["env"] == {"WALK_RUN": "${{ matrix.run }}", "WALK_PERSON": "${{ matrix.person }}"}
    walk_env = _step("walk", "Walk the row")["env"]
    seal_env = _step("walk", "Seal the screenshots")["env"]
    assert set(walk_env) == {"WALK_EMAIL", "WALK_PASSWORD"}
    assert set(seal_env) == {"WALK_EVIDENCE_KEY"}


def test_the_dispatch_input_is_read_once_and_never_in_a_command():
    code = _code()
    assert len(re.findall(r"\binputs\.", code)) == 1, "the dispatch input is read in one place only"
    assert _step("plan", "Pick the rows")["env"] == {"ROWS": "${{ " + ROWS_EXPRESSION + " }}"}
    assert [e for e in _expressions(code) if "inputs" in e] == [ROWS_EXPRESSION]
    for name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), f"{name}/{step.get('name')} expands an expression inside a command"


def test_installing_runs_no_package_scripts_and_holds_no_secret():
    install = _step("walk", "Install Playwright")
    assert "npm ci --ignore-scripts" in install["run"]
    assert "env" not in install


def test_uses_only_the_listed_actions_and_uploads_only_the_listed_files():
    uploads = {}
    for name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            uses = step.get("uses")
            if not uses:
                continue
            assert uses in ALLOWED_ACTIONS, f"{name} uses {uses}"
            if uses.startswith("actions/upload-artifact"):
                key = (name, step["with"]["name"])
                assert key not in uploads, f"{key} is uploaded twice"
                uploads[key] = [p.strip() for p in str(step["with"]["path"]).splitlines() if p.strip()]
    assert uploads == UPLOADS


def test_targets_the_staging_pair_and_the_browser_cannot_reach_production():
    source = (WALKS / "lib/staging.js").read_text(encoding="utf-8")
    assert f"const STAGING_SITE = '{STAGING_SITE}';" in source
    assert f"const STAGING_API = '{STAGING_API}';" in source
    assert "process.env" not in source
    assert "const RESOLVER_RULE = resolverRule(PRODUCTION_DOMAIN);" in source
    config = (WALKS / "playwright.config.js").read_text(encoding="utf-8")
    assert "baseURL: STAGING_SITE" in config
    assert "retries: 0" in config
    assert "launchOptions: { args: [RESOLVER_RULE] }" in config
    # The production domain is written once, as the constant the guard and the
    # resolver rule are built from; no other file names a production host.
    mentions = [
        (path.relative_to(WALKS).as_posix(), line.strip())
        for path in _walk_files()
        for line in path.read_text(encoding="utf-8").splitlines()
        if "equine-sync.com" in line
    ]
    assert mentions == [("lib/staging.js", "const PRODUCTION_DOMAIN = 'equine-sync.com';")]


def test_specs_send_no_request_of_their_own():
    # A spec reaches staging only through the page, which the guard watches.
    forbidden = re.compile(
        r"https?://|\.request\b|\brequest\s*[,}]|\bfetch\s*\(|WebSocket|\.evaluate\w*\s*\(|"
        r"\.route\s*\(|setExtraHTTPHeaders|process\.env"
    )
    for spec in _specs():
        for number, line in enumerate(spec.read_text(encoding="utf-8").splitlines(), 1):
            assert not forbidden.search(line), f"{spec.name}:{number}: {line.strip()}"


def test_specs_only_read():
    # No control that saves, sends or agrees: the walks click links, rows and
    # Try again, and type only into the search box.
    write_words = {
        "save", "submit", "send", "accept", "agree", "confirm", "delete", "remove",
        "approve", "acknowledge", "ack", "pay", "sign", "publish", "invite", "complete",
    }
    forbidden = re.compile(
        r"\.(check|uncheck|selectOption|setInputFiles|dispatchEvent|press|tap|dragTo)\s*\(|keyboard\.|"
        r"getBy(Label|Placeholder)\s*\(|getByRole\(\s*'(button|menuitem|checkbox|switch|option|radio)'"
    )
    # The signed-out self-test looks at the sign-in button (is it enabled?) and
    # clicks nothing at all.
    looked_at_only = {"SELFTEST-SIGN-IN-PAGE.SIGNED_OUT.spec.js": {"login-submit"}}
    for spec in _specs():
        text = spec.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), 1):
            assert not forbidden.search(line), f"{spec.name}:{number}: {line.strip()}"
        allowed = looked_at_only.get(spec.name, set())
        if allowed:
            assert ".click(" not in text, spec.name
        for test_id in re.findall(r"getByTestId\(\s*['`]([^'`]+)['`]", text):
            words = set(re.split(r"[-_]", test_id.lower()))
            assert test_id in allowed or not words & write_words, f"{spec.name} touches {test_id}"
        fills = re.findall(r"(\w+)\.fill\s*\(", text)
        if fills:
            assert set(fills) == {"box"}, f"{spec.name} types into {set(fills)}"
            assert "const box = page.getByTestId('global-search');" in text, spec.name


def test_every_walk_has_one_spec_naming_the_same_row_and_person():
    rows = json.loads((WALKS / "rows.json").read_text(encoding="utf-8"))["rows"]
    specs = {p.name[: -len(".spec.js")]: p for p in _specs()}
    runs = [f"{r['row']}.{r['person']}" for r in rows]
    assert len(runs) == len(set(runs))
    assert sorted(specs) == sorted(runs)
    for row in rows:
        run = f"{row['row']}.{row['person']}"
        text = specs[run].read_text(encoding="utf-8")
        assert f"walk({{ row: '{row['row']}', person: '{row['person']}' }}" in text, run
        assert "WALK_PASSWORD" not in text and "WALK_EMAIL" not in text, run
