"""Scripted staging walks (route decision D2, 27 Dec 2026): what keeps them safe.

.github/workflows/staging-walks.yml signs in on staging with script-only
accounts whose details are secrets. These tests hold the rules that make that
safe:
- it starts only by hand or on the timer, from main; never from a pull request;
- only the walk step and the sealing step see a secret, each only its own, and
  each runs exactly the command pinned here;
- the dispatch input is read in one place only and never becomes part of a
  shell command;
- the browser resolves only the staging pair, stops every write but signing
  in, and no spec sends a request of its own;
- only result.json, the sealed evidence and the summary are uploaded;
- every walk in walks/rows.json has one spec file naming the same row and
  person, and no spec does anything that saves, sends or agrees.

The workflow and the runner (everything under walks/ but the specs, rows.json
and the README) are also pinned by digest: any change to them fails here until
RUNNER_DIGESTS is updated in the same change, so every such change shows in
review. The rules above say what that review must check.
"""
import hashlib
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


SKIPPED_DIRS = {"node_modules", "results", "test-results", "playwright-report"}

# The commands of the two steps that hold a secret.
WALK_RUN = 'npx playwright test --config playwright.config.js "rows/${WALK_RUN}.spec.js"'
SEAL_RUN = 'node seal-evidence.js "results/${WALK_RUN}"'
CHECKOUT_WITH = {"sparse-checkout": "walks", "persist-credentials": False}

# sha256 of each pinned file. Update an entry in the same change as its file.
RUNNER_DIGESTS = {
    ".github/workflows/staging-walks.yml": "2042cddc259c9327c95f948706765355f6291bd6ef37f44dbce2a543b5fa1396",
    "walks/.gitignore": "ac4b5073208c6e0a8aa9b72cbb9b32c9983ff451747037990f44182978f9ea81",
    "walks/lib/redact.js": "250778d6d1df14d3beb44be664f83e67cb95a8729cb3cad846c6512c078730b4",
    "walks/lib/registry.js": "dd97e31afe917b7bfec864a27671f4bb111ea2fc2e800eebd9b04a61eb729d1a",
    "walks/lib/reporter.js": "8932ea4e90e87e4801ff67aa627fa2a57e7093040228e190fc08bfb86991ff6d",
    "walks/lib/sealed.js": "41e63caaee6153f8b85b3275e7ec5ac1d560e00daea0ccf88fb33b6c4dd04e9b",
    "walks/lib/staging.js": "ca4c02c65560676f7bc2269180e033f3d99dbacd077bf612beaf4cf79c94e077",
    "walks/lib/walk.js": "b48819b37a1b32bd50a5d186936bd7144706a150c9b9b232bf764bd174d8a9e1",
    "walks/list-rows.js": "be424565b9f7f3db2e60cd054eaa2e71519dfdf07a623d1ac06354861b4252e3",
    "walks/open-evidence.js": "30033ee6b828a849be88ae826759b0ef912c791b0e459017f871deada509908d",
    "walks/package-lock.json": "aea7f99aae3ce7f26f99edae6508182bc9531149a2ec6e7129cded4382a034ee",
    "walks/package.json": "3dbfd6bbcd6a8f74befaa1651188baa3c6a075e9b486b11d2f7c0eb3e679f8a3",
    "walks/playwright.config.js": "babf3a75f9cee118a0ef42decefbbf652d0986326c05d68e814e5785772722fb",
    "walks/seal-evidence.js": "1ee942eced2ef61ca172b7d7eaab44130f0a749a7b5bb231234457abdcad1b42",
    "walks/summarise.js": "200aab38b80497baba079b035b6ac990ea82bad929d5bef8c29524cbb018e9e9",
}


def _all_walk_files():
    for path in sorted(WALKS.rglob("*")):
        if path.is_file() and not SKIPPED_DIRS.intersection(path.relative_to(WALKS).parts):
            yield path


def _walk_files():
    return (path for path in _all_walk_files() if path.name != "package-lock.json")


def _runner_files():
    """Every file the walks run that is not a row's own: the workflow and walks/
    without the specs, rows.json and the README."""
    files = {".github/workflows/staging-walks.yml": WORKFLOW}
    for path in _all_walk_files():
        rel = path.relative_to(WALKS).as_posix()
        if rel in {"rows.json", "README.md"} or (rel.startswith("rows/") and rel.endswith(".spec.js")):
            continue
        files["walks/" + rel] = path
    return files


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


def test_the_steps_holding_a_secret_run_exactly_their_command_on_this_repository():
    # A step that holds a secret runs only its pinned command, so nothing can be
    # added that prints, encodes or sends the secret.
    walk = _step("walk", "Walk the row")
    seal = _step("walk", "Seal the screenshots")
    assert walk["run"].strip() == WALK_RUN
    assert seal["run"].strip() == SEAL_RUN
    assert set(walk) == {"name", "env", "run"}
    assert set(seal) == {"name", "if", "env", "run"}
    assert _workflow()["jobs"]["walk"]["defaults"] == {"run": {"working-directory": "walks"}}
    # Every job checks out this repository at the commit that started the run:
    # no other repository, ref or path, and no saved credentials.
    for name, job in _workflow()["jobs"].items():
        checkouts = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
        assert len(checkouts) == 1, name
        assert checkouts[0]["with"] == CHECKOUT_WITH, name
        assert job["steps"][0] is checkouts[0], f"{name} runs a step before its checkout"


def test_the_workflow_and_the_runner_are_pinned():
    actual = {rel: hashlib.sha256(path.read_bytes()).hexdigest() for rel, path in _runner_files().items()}
    changed = sorted(rel for rel in set(actual) | set(RUNNER_DIGESTS) if actual.get(rel) != RUNNER_DIGESTS.get(rel))
    assert not changed, (
        "these runner files changed, were added or were removed; check them against the rules in this "
        f"file, then update RUNNER_DIGESTS in the same change: {changed}"
    )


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


def test_targets_the_staging_pair_and_the_browser_cannot_reach_anything_else():
    source = (WALKS / "lib/staging.js").read_text(encoding="utf-8")
    assert f"const STAGING_SITE = '{STAGING_SITE}';" in source
    assert f"const STAGING_API = '{STAGING_API}';" in source
    assert "process.env" not in source
    # The browser resolves the two staging hosts and nothing else.
    assert "const STAGING_HOSTS = [new URL(STAGING_SITE).hostname, new URL(STAGING_API).hostname];" in source
    assert "return `--host-resolver-rules=MAP * ~NOTFOUND, ${hosts.map((host) => `EXCLUDE ${host}`).join(', ')}`;" in source
    assert "const RESOLVER_RULE = resolverRule(STAGING_HOSTS);" in source
    # Signing in is the one write let through; the app's analytics event is the
    # one write stopped without failing the row.
    assert "letThrough: [{ method: 'POST', host: new URL(STAGING_API).hostname, path: '/api/auth/login' }]," in source
    assert "stopQuietly: [{ method: 'POST', host: new URL(STAGING_API).hostname, path: '/api/events' }]," in source
    assert "const READ_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);" in source
    # The runner's own reads, from Node, follow no redirect.
    assert source.count("request.get(") == 1 and "maxRedirects: 0" in source
    walk = (WALKS / "lib/walk.js").read_text(encoding="utf-8")
    assert walk.count("await guardContext(context, {") == 1
    config = (WALKS / "playwright.config.js").read_text(encoding="utf-8")
    assert "baseURL: STAGING_SITE" in config
    assert "retries: 0" in config
    assert "serviceWorkers: 'block'" in config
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


def _code_of(spec):
    """A spec without its comments."""
    text = spec.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in text.splitlines())


def _literals(code):
    """Every string, template and regex literal in the code, leaving out step
    titles and the walk's row and person (checked against rows.json below)."""
    code = re.sub(r"(\bstep\(\s*'[^']*'\s*,\s*)('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")", r"\1''", code)
    code = re.sub(r"\bwalk\(\{ row: '[^']*', person: '[^']*' \}", "walk({}", code)
    strings = re.findall(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"|`((?:[^`\\]|\\.)*)`", code)
    regexes = re.findall(r"(?:^|[(,=:\[!&|?{}])\s*/((?:[^/\\\n]|\\.)+)/[a-z]*", code, flags=re.M)
    return [next(part for part in parts if part) for parts in strings if any(parts)] + regexes


def test_specs_send_no_request_of_their_own():
    # A spec reaches staging only through the page, which the guard watches, and
    # loads nothing but the walk library.
    forbidden = re.compile(
        r"https?://|wss?://|\.request\b|\brequest\s*[,}]|\bfetch\s*\(|WebSocket|\.evaluate\w*\s*\(|"
        r"\.(route|unroute|addInitScript|exposeFunction|exposeBinding|newPage|newContext)\s*\(|"
        r"setExtraHTTPHeaders|\bprocess\b|\bimport\b|\bglobalThis\b|\beval\b|\bFunction\s*\("
    )
    for spec in _specs():
        code = _code_of(spec)
        for number, line in enumerate(code.splitlines(), 1):
            assert not forbidden.search(line), f"{spec.name}:{number}: {line.strip()}"
        assert re.findall(r"\brequire\s*\(([^)]*)\)", code) == ["'../lib/walk'"], spec.name


def test_specs_only_read():
    # No control that saves, sends or agrees. The walks click links, rows, Try
    # again and a row's expander, and type only into the search box. The guard
    # also stops at run time any write a click would send; this test keeps the
    # specs from trying.
    write_words = {
        "save", "submit", "send", "accept", "agree", "confirm", "delete", "remove",
        "approve", "acknowledge", "ack", "pay", "sign", "publish", "invite", "complete",
    }
    forbidden = re.compile(
        r"\.(check|uncheck|selectOption|setInputFiles|dispatchEvent|press|pressSequentially|type|tap|"
        r"dblclick|dragTo|dragAndDrop)\s*\(|\.(mouse|keyboard|touchscreen)\b|"
        r"getBy(Label|Placeholder)\s*\(|getByRole\(\s*'(button|menuitem|checkbox|switch|option|radio|textbox)'"
    )
    # The signed-out self-test looks at the sign-in button (is it enabled?) and
    # clicks nothing at all.
    looked_at_only = {"SELFTEST-SIGN-IN-PAGE.SIGNED_OUT.spec.js": {"login-submit"}}
    for spec in _specs():
        code = _code_of(spec)
        for number, line in enumerate(code.splitlines(), 1):
            assert not forbidden.search(line), f"{spec.name}:{number}: {line.strip()}"
        allowed = looked_at_only.get(spec.name, set())
        if allowed:
            assert ".click(" not in code, spec.name
        # Any literal: a test id, a selector, a name or text to find, a regex.
        for literal in _literals(code):
            words = set(re.findall(r"[a-z]+", literal.lower()))
            assert literal in allowed or not words & write_words, f"{spec.name} names {literal!r}"
        # Typing: only into the search box, defined once.
        assert len(re.findall(r"\.fill\s*\(", code)) == len(re.findall(r"\bbox\.fill\s*\(", code)), spec.name
        if "box.fill(" in code:
            assert re.findall(r"\bconst box = [^;]*;", code) == ["const box = page.getByTestId('global-search');"], spec.name
            assert len(re.findall(r"\bbox\s*=", code)) == 1, spec.name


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
