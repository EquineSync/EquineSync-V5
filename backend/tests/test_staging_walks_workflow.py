"""Scripted staging walks (route decision D2, 27 Dec 2026): what keeps them safe.

.github/workflows/staging-walks.yml signs in on staging with script-only
accounts whose details are secrets. These tests hold the rules that make that
safe:
- it starts only by hand or on the timer, from main; never from a pull request;
- only the walk step and the sealing step see a secret, each only its own, and
  each runs exactly the command pinned here; every secret is named in full, so
  the runner receives only those the workflow names;
- the dispatch input is read in one place only and never becomes part of a
  shell command;
- the browser resolves only the staging pair and stops every write but
  signing in and the draft the app opens by itself; the app sends nothing as a
  page unloads, which the guard could not see;
- only result.json, the sealed evidence and the summary are uploaded, and the
  text a spec puts in result.json (step titles, failure messages) is plain
  text written in the spec, never what a page says (lib/walk.js names any
  other failure in fixed words);
- a walk never passes on an empty list where its clause needs data: it fails
  as 'data' and says what is missing (lib/walk.js reports a stopped write or a
  failed read first, as the root cause);
- every walk in walks/rows.json has one spec file directly in walks/rows naming
  the same row and person. A spec uses only the names and members listed here,
  declares none of Node's globals, holds none of the walk's own functions,
  opens only a site path, and names no control that saves, sends or agrees in
  plain sight.

Each job checks out walks/ alone, so no file at the repository root (a
tsconfig.json or jsconfig.json, which Playwright would read) reaches a run.
The workflow and the runner (everything under walks/ but the specs, rows.json
and the README) are also pinned by digest: any change to them fails here until
RUNNER_DIGESTS is updated in the same change, so every such change shows in
review. The rules above say what that review must check. These tests catch
mistakes and plain-sight breaks; they are not a sandbox against someone who
can commit to main, who could change this file too. Review of every change is
that boundary.
"""
import hashlib
import json
import os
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

# A row's person's own two secrets, each named in full for every person
# rows.json has but the signed-out one: a secret read by a computed name
# (secrets[format(...)]) would send the runner every secret the repository has.
PERSONS = sorted({row["person"] for row in json.loads((WALKS / "rows.json").read_text(encoding="utf-8"))["rows"]})
assert all(re.fullmatch(r"[A-Z][A-Z_]*", person) for person in PERSONS), PERSONS


def _persons_secret(kind):
    named = [f"matrix.person == '{p}' && secrets.WALK_{p}_{kind}" for p in PERSONS if p != "SIGNED_OUT"]
    return " || ".join(named + ["''"])


# Every expression that may name a secret, and the one place it may stand:
# (job, step name, env key).
SECRET_EXPRESSIONS = {
    _persons_secret("EMAIL"): ("walk", "Walk the row", "WALK_EMAIL"),
    _persons_secret("PASSWORD"): ("walk", "Walk the row", "WALK_PASSWORD"),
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


# The top-level folders of walks/ that an install or a run makes. Only these
# are skipped: a folder of the same name further down is checked like any other.
SKIPPED_DIRS = {"node_modules", "results", "test-results", "playwright-report"}
# A walk's spec is a file directly in walks/rows. Any other file there, or in a
# folder under it, counts as a runner file, so it fails the digest pin.
SPEC = re.compile(r"rows/[^/]+\.spec\.js")

# The commands of the two steps that hold a secret.
WALK_RUN = 'npx playwright test --config playwright.config.js "rows/${WALK_RUN}.spec.js"'
SEAL_RUN = 'node seal-evidence.js "results/${WALK_RUN}"'
CHECKOUT_WITH = {"sparse-checkout": "/walks/", "sparse-checkout-cone-mode": False, "persist-credentials": False}

# sha256 of each pinned file. Update an entry in the same change as its file.
RUNNER_DIGESTS = {
    ".github/workflows/staging-walks.yml": "96d0c43d5674635574e0da4d2382e30da6a8214ec7816d2ece72023321e0f881",
    "walks/.gitignore": "ac4b5073208c6e0a8aa9b72cbb9b32c9983ff451747037990f44182978f9ea81",
    "walks/lib/redact.js": "250778d6d1df14d3beb44be664f83e67cb95a8729cb3cad846c6512c078730b4",
    "walks/lib/registry.js": "dd97e31afe917b7bfec864a27671f4bb111ea2fc2e800eebd9b04a61eb729d1a",
    "walks/lib/reporter.js": "7e0d3381dff1b1028dcf3aa6dbd5dd0b1de2cff304e5aa1d68840766e311a71e",
    "walks/lib/sealed.js": "41e63caaee6153f8b85b3275e7ec5ac1d560e00daea0ccf88fb33b6c4dd04e9b",
    "walks/lib/staging.js": "845778d6b2d70001a026c49df26f63041acabdfbbe7262cbefb333a75446543d",
    "walks/lib/walk.js": "18c840775a4fc072f4627541722f6cdbe68b04af372b4076a7dff1bbb8bea4de",
    "walks/list-rows.js": "be424565b9f7f3db2e60cd054eaa2e71519dfdf07a623d1ac06354861b4252e3",
    "walks/open-evidence.js": "30033ee6b828a849be88ae826759b0ef912c791b0e459017f871deada509908d",
    "walks/package-lock.json": "aea7f99aae3ce7f26f99edae6508182bc9531149a2ec6e7129cded4382a034ee",
    "walks/package.json": "3dbfd6bbcd6a8f74befaa1651188baa3c6a075e9b486b11d2f7c0eb3e679f8a3",
    "walks/playwright.config.js": "539568276163bad88134059a32ba64779a04a93b972826659ef3f515a76d17b1",
    "walks/seal-evidence.js": "1ee942eced2ef61ca172b7d7eaab44130f0a749a7b5bb231234457abdcad1b42",
    "walks/tsconfig.json": "ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356",
    "walks/summarise.js": "200aab38b80497baba079b035b6ac990ea82bad929d5bef8c29524cbb018e9e9",
}


def _all_walk_files():
    """Every file under walks/ but the top-level folders an install or a run
    makes. A link fails: the digests read files, not where a link points."""
    found = []
    for top, dirs, files in os.walk(WALKS):
        here = Path(top)
        if here == WALKS:
            dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS]
        for name in dirs + files:
            assert not (here / name).is_symlink(), f"{(here / name).relative_to(ROOT)} is a link"
        found += [here / name for name in files]
    return sorted(found)


def _walk_files():
    return (path for path in _all_walk_files() if path.name != "package-lock.json")


def _runner_files():
    """Every file the walks run that is not a row's own: the workflow and walks/
    without the specs, rows.json and the README."""
    files = {".github/workflows/staging-walks.yml": WORKFLOW}
    for path in _all_walk_files():
        rel = path.relative_to(WALKS).as_posix()
        if rel in {"rows.json", "README.md"} or SPEC.fullmatch(rel):
            continue
        files["walks/" + rel] = path
    return files


def _specs():
    return [path for path in _all_walk_files() if SPEC.fullmatch(path.relative_to(WALKS).as_posix())]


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
    assert len(re.findall(r"\bsecrets\b", code)) == sum(len(re.findall(r"\bsecrets\b", e)) for e in SECRET_EXPRESSIONS)
    assert "secrets[" not in code, "a secret is read by a computed name"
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
    # Two writes are let through: signing in, and the private draft the app
    # opens by itself for a form on the page. The app's analytics event is the
    # one write stopped without failing the row. A write the route never sees (a
    # redirect hop) still fails the row through the request event.
    assert "const READ_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);" in source
    assert "const API_HOST = new URL(STAGING_API).hostname;" in source
    assert (
        "  letThrough: [\n"
        "    { method: 'POST', host: API_HOST, path: '/api/auth/login' },\n"
        "    { method: 'POST', host: API_HOST, path: '/api/recovery-drafts/open' },\n"
        "  ],\n"
        "  stopQuietly: [{ method: 'POST', host: API_HOST, path: '/api/events' }],\n"
    ) in source
    assert (
        "    if (!matches(policy.letThrough, method, url) && !matches(policy.stopQuietly, method, url)) "
        "report.write(method, request.url());"
    ) in source
    # The runner's own reads, from Node, follow no redirect.
    assert source.count("request.get(") == 1 and "maxRedirects: 0" in source
    walk = (WALKS / "lib/walk.js").read_text(encoding="utf-8")
    assert walk.count("await guardContext(context, {") == 1
    config = (WALKS / "playwright.config.js").read_text(encoding="utf-8")
    assert "baseURL: STAGING_SITE" in config
    assert "testDir: ROWS,\n  testMatch: ONLY_IN_ROWS," in config
    assert "retries: 0" in config
    assert "serviceWorkers: 'block'" in config
    assert "launchOptions: { args: [RESOLVER_RULE] }" in config
    # The production domain is written once, as the constant the guard and the
    # resolver rule are built from; no other file names a production host, in
    # any case.
    production = re.compile(r"equine-sync\.com", re.I)
    mentions = [
        (path.relative_to(WALKS).as_posix(), line.strip())
        for path in _walk_files()
        for line in path.read_text(encoding="utf-8").splitlines()
        if production.search(line)
    ]
    assert mentions == [("lib/staging.js", "const PRODUCTION_DOMAIN = 'equine-sync.com';")]


# --- What a spec may say ------------------------------------------------------
# A spec is read as tokens. It may use only the names and members listed here
# and the names it declares itself; it may not reach a member by a computed
# name, add strings together or escape a letter. That keeps Node, the process
# and the browser context's own controls (its routes, its request API) out of a
# spec's reach, which is what lets the guard in lib/ hold. The write-word check
# is a plain-sight one: string methods on page text could still spell a word,
# and the guard stops at run time any write that a click on it would send.
SPEC_KEYWORDS = {
    "async", "await", "const", "let", "for", "of", "if", "else", "return", "throw",
    "try", "catch", "finally", "new", "function", "true", "false", "null",
}
# What lib/walk gives a spec: walk() and WalkFailure from require, and page, step
# and expect as the walk's arguments.
SPEC_API = {"require", "walk", "WalkFailure", "page", "step", "expect"}
SPEC_MEMBERS = {
    # the page and its locators
    "boundingBox", "click", "context", "count", "fill", "filter", "first", "getAttribute", "getByRole",
    "getByTestId", "getByText", "goBack", "goto", "innerText", "locator", "nth", "scrollIntoViewIfNeeded",
    "setOffline", "waitForTimeout", "y",
    # assertions
    "not", "toBe", "toBeEnabled", "toBeGreaterThan", "toBeGreaterThanOrEqual", "toBeLessThan",
    "toBeLessThanOrEqual", "toBeVisible", "toContainText", "toEqual", "toHaveAttribute", "toHaveCount",
    "toHaveText", "toHaveURL", "toHaveValue", "toMatch",
    # page text
    "find", "length", "match", "replace", "slice", "split", "startsWith", "test", "trim",
}
SPEC_KEYS = {"row", "person", "name", "exact"}
SPEC_ROLES = {
    "alert", "cell", "heading", "img", "link", "list", "listbox", "listitem", "main", "navigation",
    "region", "row", "status", "table",
}
WRITE_WORDS = {
    "save", "submit", "send", "accept", "agree", "confirm", "delete", "remove", "approve",
    "acknowledge", "ack", "pay", "sign", "publish", "invite", "complete",
}

_JS_NAME = re.compile(r"[A-Za-z_$][\w$]*")
_JS_NUMBER = re.compile(r"\d[\d_]*(?:\.\d+)?")
_JS_PUNCT = re.compile(
    r">>>=|\*\*=|<<=|>>=|&&=|\|\|=|\?\?=|>>>|\*\*|<<|>>|"
    r"=>|\.\.\.|\?\.|===|!==|[+\-*/%&|^<>!=]=|&&|\|\||\?\?|\+\+|--|[{}()\[\];,.:?+\-*/%<>=!&|^~]"
)
# Specs divide nothing, so every / that is not a comment starts a regex. Node
# reads one too only after these; anywhere else it could read division.
_REGEX_SAFE_BEFORE = {"", "(", ",", "=", ":", "[", "!", "&&", "||", "??", "?", "{", ";", "=>"}
# Letters a regex may escape, read alike by JavaScript and by re in _aims_at.
_REGEX_LETTER_ESCAPES = set("dDwWsSbBnrtfv")
_REGEX_FLAGS = set("gim")
_COMPARE = {"==", "===", "!=", "!==", "<=", ">="}
STEP_ID = re.compile(r"[A-Z]\d+(?:\.\d+)?")
SITE_PATH = re.compile(r"/(?![/\\])[\w\-./]*")
FAILURE_KINDS = {"data", "setup", "check"}
# The read a data failure names: a path on the staging API, as lib/walk.js
# checks it too.
LIST_READ = re.compile(r"/api(/[a-z0-9-]+)+")
# The test reads no scopes, so a name a spec declares anywhere is allowed
# everywhere, where outside its scope it would mean a global of that name. So a
# spec may declare only a camelCase or ALL_CAPS name that is not one of Node
# 24's globals (Object.getOwnPropertyNames along globalThis and its prototype
# chain, in a script), CommonJS's own names, a keyword or the walk's own names.
# PascalCase is refused whole: Function, Proxy, Buffer and any global Node adds
# later.
_NODE_LOWERCASE = {
    "constructor", "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable", "toLocaleString", "toString",
    "valueOf",
    "__dirname", "__filename", "arguments", "atob", "btoa", "clearImmediate", "clearInterval",
    "clearTimeout", "console", "crypto", "decodeURI", "decodeURIComponent", "encodeURI",
    "encodeURIComponent", "escape", "eval", "exports", "fetch", "global", "globalThis", "isFinite",
    "isNaN", "module", "navigator", "parseFloat", "parseInt", "performance", "process",
    "queueMicrotask", "require", "setImmediate", "setInterval", "setTimeout", "structuredClone",
    "undefined", "unescape"
}
_NODE_ALL_CAPS = {"JSON", "URL"}


def _may_declare(name):
    if name in _NODE_LOWERCASE | _NODE_ALL_CAPS | SPEC_KEYWORDS | SPEC_API:
        return False
    return bool(re.fullmatch(r"[a-z][A-Za-z0-9]*|[A-Z][A-Z0-9_]*", name))


def _regex_problem(source):
    """What, if anything, takes a regex outside what JavaScript and Python's
    re read alike: escapes of d D w W s S b B n r t f v and of punctuation,
    non-empty classes with no [ inside, groups (, (?:, (?=, (?!, (?<= and (?<!,
    quantifiers *, +, ?, {n}, {n,} and {n,m}, and no non-ASCII letter."""
    i, n, in_class = 0, len(source), False
    while i < n:
        c = source[i]
        if not c.isascii() and c.isalpha():
            return "a non-ASCII letter"
        if c == "\\":
            escaped = source[i + 1:i + 2]
            if not escaped or escaped.isalnum() and escaped not in _REGEX_LETTER_ESCAPES or not escaped.isascii():
                return f"the escape \\{escaped}"
            i += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
            elif c == "[" or source.startswith(("&&", "--", "~~", "||"), i):
                return "a [ or a doubled operator inside a class"
            i += 1
            continue
        if c == "[":
            if source.startswith(("[]", "[^]"), i):
                return "an empty class"
            in_class = True
            i += 2 if source.startswith("[^", i) else 1
            continue
        if c == "(" and source.startswith("(?", i) and not re.match(r"\(\?(?::|=|!|<=|<!)", source[i:]):
            return "a (? group other than (?: or a lookaround"
        if c == "{":
            quantifier = re.match(r"\{\d+(?:,\d*)?\}", source[i:])
            if not quantifier:
                return "a { that is not a quantifier"
            i += quantifier.end()
            continue
        if c == "}":
            return "a } that closes no quantifier"
        i += 1
    return "an unclosed class" if in_class else None


_REQUIRES = (
    [("name", "const"), ("punct", "{"), ("name", "walk"), ("punct", "}"), ("punct", "=")],
    [("name", "const"), ("punct", "{"), ("name", "walk"), ("punct", ","), ("name", "WalkFailure"),
     ("punct", "}"), ("punct", "=")],
)
_REGEX_AFTER = {"return", "throw", "of", "in", "typeof", "case", "do", "else", "new", "await"}


def _js_tokens(text):
    """A spec as (kind, value) tokens: name, number, string, template, regex or
    punct, comments dropped. A template's value is (parts, names): its text and
    what is put between the parts; a regex's is (source, flags)."""
    out, i, n = [], 0, len(text)

    def regex_may_start():
        kind, value = out[-1] if out else ("punct", "")
        return value not in {")", "]", "}"} if kind == "punct" else kind == "name" and value in _REGEX_AFTER

    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif text.startswith("//", i):
            i = text.find("\n", i) % (n + 1) if "\n" in text[i:] else n
        elif text.startswith("/*", i):
            i = text.index("*/", i + 2) + 2
        elif c in "'\"":
            j = i + 1
            while text[j] != c:
                assert text[j] != "\n", "a string runs past its line"
                j += 2 if text[j] == "\\" else 1
            out.append(("string", text[i + 1:j]))
            i = j + 1
        elif c == "`":
            parts, names, j, start = [], [], i + 1, i + 1
            while text[j] != "`":
                if text[j] == "\\":
                    j += 2
                elif text.startswith("${", j):
                    end = text.index("}", j)
                    parts.append(text[start:j])
                    names.append(text[j + 2:end])
                    j = start = end + 1
                else:
                    j += 1
            parts.append(text[start:j])
            out.append(("template", (parts, names)))
            i = j + 1
        elif c == "/" and regex_may_start():
            j, in_class = i + 1, False
            while in_class or text[j] != "/":
                assert text[j] != "\n", "a regex runs past its line"
                if text[j] == "\\":
                    j += 2
                    continue
                in_class = (in_class or text[j] == "[") and text[j] != "]"
                j += 1
            k = j + 1
            while k < n and text[k].isalpha():
                k += 1
            out.append(("regex", (text[i + 1:j], text[j + 1:k])))
            i = k
        else:
            for kind, pattern in (("name", _JS_NAME), ("number", _JS_NUMBER), ("punct", _JS_PUNCT)):
                match = pattern.match(text, i)
                if match:
                    out.append((kind, match.group()))
                    i = match.end()
                    break
            else:
                raise AssertionError(f"an unexpected character {c!r}")
    return out


def _closing(tokens, start):
    """The index of the bracket that closes the one at start."""
    depth = 0
    for i in range(start, len(tokens)):
        if tokens[i][0] == "punct" and tokens[i][1] in "([{":
            depth += 1
        elif tokens[i][0] == "punct" and tokens[i][1] in ")]}":
            depth -= 1
            if depth == 0:
                return i
    raise AssertionError("an unclosed bracket")


def _opening(tokens, end):
    """The index of the bracket that the one at end closes."""
    depth = 0
    for i in range(end, -1, -1):
        if tokens[i][0] == "punct" and tokens[i][1] in ")]}":
            depth += 1
        elif tokens[i][0] == "punct" and tokens[i][1] in "([{":
            depth -= 1
            if depth == 0:
                return i
    raise AssertionError("an unopened bracket")


def _declared(tokens):
    """The names a spec declares: after const, let or function, and the plain
    parameters of its arrows and functions (destructured ones are keys)."""
    names = set()

    def parameters(open_at, close_at):
        depth = 0
        for kind, value in tokens[open_at + 1:close_at]:
            if kind == "punct" and value in "([{":
                depth += 1
            elif kind == "punct" and value in ")]}":
                depth -= 1
            elif kind == "name" and depth == 0:
                names.add(value)

    for i, (kind, value) in enumerate(tokens):
        if kind == "name" and value in {"const", "let", "function"} and tokens[i + 1][0] == "name":
            names.add(tokens[i + 1][1])
        if kind == "name" and value == "function":
            at = i + 1 + (tokens[i + 1][0] == "name")
            parameters(at, _closing(tokens, at))
        if (kind, value) == ("punct", "=>"):
            if tokens[i - 1][0] == "name":
                names.add(tokens[i - 1][1])
            elif tokens[i - 1] == ("punct", ")"):
                parameters(_opening(tokens, i - 1), i - 1)
    return names


def _uses(tokens):
    """Each name a spec uses, as (name, how): 'member' after a dot, 'key' as an
    object key or a destructured name, else 'bare'."""
    stack = []
    for i, (kind, value) in enumerate(tokens):
        if kind == "punct" and value in "([{":
            stack.append(value)
        elif kind == "punct" and value in ")]}":
            stack.pop()
        elif kind == "template":
            yield from ((name.strip(), "bare") for name in value[1])
        elif kind == "name":
            before = tokens[i - 1] if i else ("", "")
            after = tokens[i + 1] if i + 1 < len(tokens) else ("", "")
            if before in {("punct", "."), ("punct", "?.")}:
                yield value, "member"
            elif stack[-1:] == ["{"] and before[1] in {"{", ","} and after[1] in {",", "}", ":"}:
                yield value, "key"
            else:
                yield value, "bare"


def _arguments(tokens, open_at):
    """The arguments of the call whose ( is at open_at, each as its tokens."""
    close, args, depth, start = _closing(tokens, open_at), [], 0, open_at + 1
    for k in range(open_at + 1, close):
        kind, value = tokens[k]
        if kind == "punct" and value in {"(", "[", "{"}:
            depth += 1
        elif kind == "punct" and value in {")", "]", "}"}:
            depth -= 1
        elif (kind, value) == ("punct", ",") and depth == 0:
            args.append(tokens[start:k])
            start = k + 1
    args.append(tokens[start:close])
    return [arg for arg in args if arg]


_HEADER = [("name", "async"), ("punct", "("), ("punct", "{"), ("name", "page"), ("punct", ","), ("name", "step"),
           ("punct", ","), ("name", "expect"), ("punct", "}"), ("punct", ")"), ("punct", "=>")]


def _walk_header(tokens, name):
    """The positions of page, step and expect in the walk's header, which must
    read exactly walk({ row: '…', person: '…' }, async ({ page, step, expect }) => …):
    no renaming, no default and nothing else received."""
    calls = [w for w, t in enumerate(tokens) if t == ("name", "walk") and tokens[w + 1] == ("punct", "(")]
    assert len(calls) == 1 and tokens[calls[0] - 1] != ("name", "new"), f"{name} calls walk other than once"
    w = calls[0]
    assert tokens[w + 2] == ("punct", "{"), f"{name} gives walk other than its row and person first"
    at = _closing(tokens, w + 2) + 2
    assert tokens[at - 1] == ("punct", ",") and tokens[at:at + len(_HEADER)] == _HEADER, (
        f"{name}: the walk's header is not exactly async ({{ page, step, expect }}) =>"
    )
    return {at + 3, at + 5, at + 7}


def _binding_problem(tokens, allowed_at):
    """How a spec binds a name the scan cannot see, if it does. async, await and
    of are keywords a script may still bind, so a rename such as
    const { page: of } = … would make a keyword stand for a value. A spec may
    destructure only where allowed_at says (the require line's const and the
    walk header's parameters), never binds a catch parameter, and uses async,
    await and of only as keywords."""
    braces = {("punct", "{"), ("punct", "[")}
    for i, (kind, value) in enumerate(tokens):
        before = tokens[i - 1] if i else ("punct", "")
        after = tokens[i + 1] if i + 1 < len(tokens) else ("punct", "")
        if kind == "name" and value in {"const", "let"} and after[0] != "name" and i not in allowed_at:
            return f"destructures after {value}"
        if (kind, value) == ("name", "catch") and after == ("punct", "("):
            return "binds a catch parameter"
        if kind == "punct" and value in {"}", "]"} and after == ("punct", "=") and _opening(tokens, i) - 1 not in allowed_at:
            return "assigns by destructuring"
        if (kind, value) == ("punct", "=>") and before == ("punct", ")"):
            open_at = _opening(tokens, i - 1)
            if open_at not in allowed_at and braces & set(tokens[open_at:i - 1]):
                return "destructures a parameter"
        if (kind, value) == ("name", "function"):
            at = i + 1 + (after[0] == "name")
            if braces & set(tokens[at:_closing(tokens, at)]):
                return "destructures a parameter"
        if (kind, value) == ("name", "async") and after not in {("punct", "("), ("name", "function")}:
            return "uses async other than to make a function"
        if (kind, value) == ("name", "await") and not (after[0] == "name" or after == ("punct", "(")):
            return "uses await other than to wait"
        if (kind, value) == ("name", "of") and not (
            tokens[i - 4:i - 1] in ([("name", "for"), ("punct", "("), ("name", "const")],
                                    [("name", "for"), ("punct", "("), ("name", "let")]) and before[0] == "name"
        ):
            return "uses of other than in for (const x of …)"
    return None


def test_specs_use_only_the_listed_names_and_members():
    for spec in _specs():
        text = spec.read_bytes().decode("utf-8")  # as written: read_text() would turn \r into \n
        # Read as Node reads it: \n is the only line end (Node also ends a //
        # comment at \r, U+2028 and U+2029), with no HTML-like comment or #! line.
        assert not re.search(r"[\r\u2028\u2029]", text), f"{spec.name} ends a line other than with \\n"
        assert "<!--" not in text and "-->" not in text and not text.startswith("#!"), (
            f"{spec.name} has an HTML-like comment or a #! line"
        )
        tokens = _js_tokens(text)
        declared = _declared(tokens)
        bad = sorted(name for name in declared if not _may_declare(name))
        assert not bad, f"{spec.name} declares {bad}: a global, a keyword or the walk's own name, or not camelCase"
        bare_ok = SPEC_KEYWORDS | SPEC_API | declared
        # The walk's own functions are only called, never held or passed on,
        # except where the require takes walk and the walk's header receives
        # step and expect.
        header = _walk_header(tokens, spec.name)
        requires = {k for k in range(len(tokens)) if any(tokens[k:k + len(form)] == form for form in _REQUIRES)}
        received = header | {k + 2 for k in requires}
        problem = _binding_problem(tokens, requires | {min(header) - 2})
        assert not problem, f"{spec.name} {problem}"
        for k, t in enumerate(tokens):
            if t[0] == "name" and t[1] in {"walk", "step", "expect"} and k not in received:
                assert tokens[k + 1] == ("punct", "("), f"{spec.name} holds or passes {t[1]!r} instead of calling it"
        for name, how in _uses(tokens):
            allowed = {"member": SPEC_MEMBERS, "key": SPEC_KEYS | SPEC_API, "bare": bare_ok}[how]
            assert _JS_NAME.fullmatch(name) and name in allowed, f"{spec.name} uses {how} {name!r}"
        for i, (kind, value) in enumerate(tokens):
            before = tokens[i - 1] if i else ("punct", "")
            after = tokens[i + 1] if i + 1 < len(tokens) else ("punct", "")
            literal = {"string", "template", "regex"}
            # No member by a computed name: page['request'], x?.[k], f?.().
            # A [ opens an array only after punctuation that ends no value, or
            # after a reserved word that can start one (of, as above, only in
            # for (const x of [...])); after a name, a } or a literal it reaches
            # a member: {}['constructor'], true['constructor'].
            if (kind, value) == ("punct", "["):
                assert (before[0] == "punct" and before[1] not in {")", "]", "}", "?."}) or (
                    before[0] == "name" and before[1] in {"return", "throw", "else", "of"}
                ), (
                    f"{spec.name} reaches a member by a computed name"
                )
            if (kind, value) == ("punct", "?."):
                assert after[0] == "name", f"{spec.name} calls or indexes through ?."
            # No member set: page.goto = ...
            if kind == "name" and before[1] in {".", "?."}:
                assert not (after[0] == "punct" and after[1].endswith("=") and after[1] not in _COMPARE), (
                    f"{spec.name} sets {value!r}"
                )
            # A regex only where Node reads one too, and no division.
            assert not (kind == "punct" and value in {"/", "/="}), f"{spec.name} divides, or starts a regex after {before[1]!r}"
            if kind == "regex":
                assert before[0] == "punct" and before[1] in _REGEX_SAFE_BEFORE, f"{spec.name} starts a regex after {before[1]!r}"
            # No strings added together: + only adds a number.
            if kind == "punct" and value in {"+", "+="}:
                assert after[0] == "number" and before[0] not in literal, f"{spec.name} adds to a string"
            # Plain text only: an escape may stand for a quote or a backslash, not a letter.
            texts = [value] if kind == "string" else value[0] if kind == "template" else []
            for text in texts:
                # re.S: a backslash before a line end continues the string in Node.
                assert set(re.findall(r"\\(.)", text, re.S)) <= {"'", '"', "\\", "`"}, f"{spec.name} escapes {text!r}"
                assert "://" not in text and not text.startswith("//"), f"{spec.name} names an address: {text!r}"
            if kind == "regex":
                source, flags = value
                assert set(flags) <= _REGEX_FLAGS, f"{spec.name} uses flags {flags!r}"
                problem = _regex_problem(source)
                assert not problem, f"{spec.name} has {problem} in /{source}/"
            # A page opens by a site path only, never another address or javascript:.
            if (kind, value) == ("name", "goto"):
                call = tokens[i + 1:i + 4]
                assert len(call) == 3 and call[0] == ("punct", "(") and call[1][0] == "string" and SITE_PATH.fullmatch(
                    call[1][1]
                ) and call[2] == ("punct", ")"), f"{spec.name} opens something other than a site path"
            # What result.json shows: a step's id and title, and a failure's
            # message and kind, are plain text written here.
            if (kind, value) == ("name", "step") and after == ("punct", "("):
                id_, title = tokens[i + 2], tokens[i + 4]
                assert id_[0] == "string" and STEP_ID.fullmatch(id_[1]) and tokens[i + 3] == ("punct", ","), (
                    f"{spec.name} gives a step an id other than a clause's"
                )
                assert title[0] == "string" and tokens[i + 5] == ("punct", ","), f"{spec.name} titles a step with a value"
            if (kind, value) == ("name", "throw"):
                assert tokens[i + 1:i + 4] == [("name", "new"), ("name", "WalkFailure"), ("punct", "(")], (
                    f"{spec.name} throws something other than a WalkFailure"
                )
            if (kind, value) == ("name", "expect") and after == ("punct", "("):
                # Its message, if any, reaches only the sealed notes.
                assert len(_arguments(tokens, i + 1)) <= 2, f"{spec.name} gives expect more than a value and a message"
            if (kind, value) == ("name", "WalkFailure") and before == ("name", "new"):
                args = _arguments(tokens, i + 1)
                assert [len(a) for a in args] in ([1, 1], [1, 1, 1]) and args[0][0][0] == "string" and args[1][0] in [
                    ("string", k) for k in FAILURE_KINDS
                ], f"{spec.name} fails with other than plain text"
                # A data failure names its list's own read, and only it has one.
                assert (len(args) == 3) == (args[1][0] == ("string", "data")), (
                    f"{spec.name}: a data failure, and only one, names its list's read"
                )
                assert len(args) == 2 or (args[2][0][0] == "string" and LIST_READ.fullmatch(args[2][0][1])), (
                    f"{spec.name} names a list read other than a path on the staging API"
                )

            # A template puts in only a name, never against a letter or another name.
            if kind == "template":
                parts, names = value
                for k, name in enumerate(names):
                    assert _JS_NAME.fullmatch(name.strip()), f"{spec.name} puts {name!r} in a template"
                    assert not parts[k][-1:].isalnum() and not parts[k + 1][:1].isalnum(), f"{spec.name} joins a word"
                    assert k + 1 == len(names) or parts[k + 1], f"{spec.name} puts two names together"
        # It loads the walk library and nothing else.
        loads = [i for i, (kind, value) in enumerate(tokens) if (kind, value) == ("name", "require")]
        assert len(loads) == 1, spec.name
        assert tokens[loads[0] + 1:loads[0] + 4] == [("punct", "("), ("string", "../lib/walk"), ("punct", ")")], spec.name
        imports = [form for form in _REQUIRES if tokens[loads[0] - len(form):loads[0]] == form]
        assert imports, f"{spec.name} takes other than walk and WalkFailure from lib/walk"
        uses = [i for i, t in enumerate(tokens) if t == ("name", "WalkFailure")]
        made = [i for i in uses if tokens[i - 1] == ("name", "new")]
        assert len(uses) == len(made) + (imports[0] is _REQUIRES[1]), f"{spec.name} passes WalkFailure on"


def _spec_literals(tokens):
    """Every string, template text and regex in a spec, step titles included,
    leaving out the walk's row and person (checked against rows.json below)."""
    skip = set()
    for i, (kind, value) in enumerate(tokens):
        if (kind, value) == ("name", "walk") and tokens[i + 1:i + 3] == [("punct", "("), ("punct", "{")]:
            skip.update({i + 5, i + 9})
    for i, (kind, value) in enumerate(tokens):
        if i in skip:
            continue
        if kind == "string":
            yield "string", value
        elif kind == "template":
            yield from (("string", part) for part in value[0] if part)
        elif kind == "regex":
            yield "regex", value


def _aims_at(pattern, flags, word):
    """Whether a regex finds this write word but not a made-up word of its
    length: a regex aimed at the word, not one that finds any word."""
    regex = re.compile(re.sub(r"\(\?<(?=[A-Za-z])", "(?P<", pattern), re.I if "i" in flags else 0)
    made_up = ("qz" * len(word))[: len(word)]
    forms = lambda w: (w, w.capitalize(), w.upper())  # noqa: E731
    return any(regex.search(f) for f in forms(word)) and not any(regex.search(f) for f in forms(made_up))


def test_specs_only_read():
    # The walks click links, rows, search results, Try again, an invoice
    # group's toggle and a row's expander, and type only into the search box.
    # The guard stops at run time any write a click sends; this test keeps the
    # specs from aiming at one.
    looked_at_only = {
        "SELFTEST-SIGN-IN-PAGE.SIGNED_OUT.spec.js": {"login-submit", "The sign-in page opens and shows its form"},
    }
    for spec in _specs():
        tokens = _js_tokens(spec.read_text(encoding="utf-8"))
        allowed = looked_at_only.get(spec.name, set())
        if allowed:
            assert ("name", "click") not in tokens, spec.name
        for kind, value in _spec_literals(tokens):
            if kind == "string":
                text = value.strip().lower()
                words = set(re.findall(r"[a-z]+", text))
                part_of_one = len(text) >= 3 and any(text in word for word in WRITE_WORDS)
                assert value in allowed or not (words & WRITE_WORDS or part_of_one), f"{spec.name} names {value!r}"
            else:
                source, flags = value
                words = set(re.findall(r"[a-z]+", source.lower()))
                aimed = [word for word in WRITE_WORDS if _aims_at(source, flags, word)]
                assert not words & WRITE_WORDS and not aimed, f"{spec.name} names /{source}/ ({aimed})"
        for i, (kind, value) in enumerate(tokens):
            if (kind, value) == ("name", "getByRole"):
                role = tokens[i + 2]
                assert role[0] == "string" and role[1] in SPEC_ROLES, f"{spec.name} finds a {role[1]!r} by role"
            # Typing: only into the search box, defined once.
            if (kind, value) == ("name", "fill"):
                assert tokens[i - 2:i] == [("name", "box"), ("punct", ".")], f"{spec.name} types outside the search box"
        box = [("name", "const"), ("name", "box"), ("punct", "="), ("name", "page"), ("punct", "."),
               ("name", "getByTestId"), ("punct", "("), ("string", "global-search"), ("punct", ")")]
        declared = [i for i in range(len(tokens)) if tokens[i:i + len(box)] == box]
        assigned = [i for i, t in enumerate(tokens) if t == ("name", "box") and tokens[i + 1] == ("punct", "=")]
        assert len(declared) == len(assigned) <= 1 and [i + 1 for i in declared] == assigned, spec.name
        # Past its one declaration, box is only read or checked, never bound
        # again (as a parameter, say) to another field.
        for k, t in enumerate(tokens):
            if t == ("name", "box") and k - 1 not in declared:
                checked = tokens[k - 2:k] == [("name", "expect"), ("punct", "(")] and tokens[k + 1] == ("punct", ")")
                assert tokens[k + 1] == ("punct", ".") or checked, f"{spec.name} binds or passes box"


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


# The walks whose clauses need no data of their own: the notice settings every
# barn has, and the signed-out self-test. Every other walk names what is missing
# when its list is empty, with a WalkFailure of kind 'data'.
NEEDS_NO_DATA = {"FF-21-R007.BARN_MANAGER", "SELFTEST-SIGN-IN-PAGE.SIGNED_OUT"}


def test_a_walk_that_needs_data_says_what_is_missing():
    for spec in _specs():
        run = spec.name[: -len(".spec.js")]
        tokens = _js_tokens(spec.read_text(encoding="utf-8"))
        data = [
            i for i, t in enumerate(tokens)
            if t == ("name", "WalkFailure") and tokens[i - 1] == ("name", "new")
            and tokens[i + 1] == ("punct", "(") and tokens[i + 2][0] == "string"
            and tokens[i + 3:i + 6] == [("punct", ","), ("string", "data"), ("punct", ",")]
        ]
        assert bool(data) != (run in NEEDS_NO_DATA), f"{run}: a walk that needs data fails as 'data' when it has none"


def test_the_app_sends_nothing_as_a_page_unloads():
    # A keepalive fetch or a beacon that a page sends as it unloads reaches
    # staging past the guard: neither the route handler nor the request event
    # sees it. So the app's own code sends neither.
    found = []
    for path in sorted((ROOT / "frontend/src").rglob("*")):
        if path.suffix not in {".js", ".jsx", ".ts", ".tsx"} or ".test." in path.name or "__tests__" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\bsendBeacon\b|\bkeepalive\b", line):
                found.append(f"{path.relative_to(ROOT)}:{number}")
    assert not found, found
