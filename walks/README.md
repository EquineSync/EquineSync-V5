# Scripted staging walks

Playwright replays of walk-pack rows on staging, one run per row and person,
each signed in with an account made only for these scripts (route decision D2,
27 Dec 2026). A checked row can then be checked again after every promotion
and every day, without anyone at a keyboard.

The workflow is `.github/workflows/staging-walks.yml`. It runs only from
`main`, by hand (Actions, Staging walks, Run workflow) or daily at 06:41 UTC.
It never runs from a pull request.

## Staging only

The site and API are constants in `lib/staging.js`. A walk's browser reaches
them and nothing else:

- Chromium is started able to resolve only those two hosts
  (`--host-resolver-rules`). Every other name, including production, its
  subdomains, a name with a trailing full stop or another platform's name for
  the same service, answers "not found". That covers redirect hops and
  WebSockets too.
- The browser context aborts any request to another host, and any request or
  WebSocket seen going to the production domain fails the row.
- A read (`GET`, `HEAD`, `OPTIONS`) goes through. Two writes are let through:
  signing in, and `POST /api/recovery-drafts/open`, the private draft the app
  opens by itself for a form on the page (one per form and person, reused after;
  nothing is typed into it). The app's own analytics event (`POST /api/events`)
  is stopped without failing the row. Every other write is stopped and fails
  the row, listed by route in `result.json`, so a spec cannot save, send or
  agree even by mistake, and a write the app sends by itself that isn't listed
  here shows on the first run.
- A redirect hop never reaches the route handler, so the context's request
  event is watched as well: a write hop to staging (a let-through write
  redirected to another path) fails the row, after it was sent. A request a page
  sends as it unloads (a keepalive fetch, a beacon) reaches neither; a guard
  test checks that the app's code sends none.
- The page opens the site by path only (`/billing`): the runner refuses any
  other address, so no `javascript:` address runs code in the page out of the
  guard's sight.
- The runner's own reads of staging's commits go from Node, not the browser.
  They follow no redirect, and a redirect stops the walk before it signs in.

Each job checks out `walks/` alone, so no file at the repository root reaches
a run. The config also names its own empty `tsconfig.json`, which Playwright
would otherwise look for from each file's folder up to the root.

A spec uses only the names and members listed in
`backend/tests/test_staging_walks_workflow.py`, loads nothing but `lib/walk`,
and reaches no member by a computed name. The tests read no scopes, so a name
a spec declares is allowed everywhere, and outside its scope it would mean a
global of that name: a spec may declare only a camelCase or ALL_CAPS name
that is none of Node 24's globals (inherited ones too) or CommonJS's own
names. A spec calls `walk` once, its header is exactly
`async ({ page, step, expect }) =>`, and `walk`, `step` and `expect` are
only called, never held or passed on. The same tests keep a
spec readable the way the test reads it: `\n` line ends only, no HTML-like
comments, no line continued inside a string, no division (so every `/`
starts a regex where Node reads one too) and regexes in a subset that
JavaScript and Python read alike. Those tests catch
mistakes and plain-sight breaks. They are not a sandbox against someone who can commit to
main, who could change the tests too; review of every change is that boundary.

The server still writes what it writes for anyone who reads, and the guard
can't stop a write made while answering a read. Those a read of the code finds
on the walked pages: signing in stores a session and an audit row; the manager
dashboard can create its setup-progress record; the sidebar's instruction-review
read can close reviews and settle them; a refused call (403) writes an audit
row. A first run may make such a write and a later one not.

## Walks and run ids

A walk is one row walked by one person. A row whose clauses need several
people (a walk pack's "leg 1 of 3") has one walk per person. Its run id is
`<row>.<PERSON>`, for example `FF-16-R001.TRAINER`; its spec is
`rows/<run id>.spec.js` and its artifact `walk-row-<run id>`. To run by hand,
give row ids (every person's walk of that row), run ids, or `all`.

## What a run leaves

One artifact per walk, `walk-row-<row>.<PERSON>`, with:

- `result.json`: the row, its person, each step (id, title, route, pass or
  fail, screenshot name and sha256), the failure kind and a summary if any
  (a `WalkFailure`'s message, or the failed check or call in fixed words,
  never the error's own text; a stopped write or a failed read is named by
  its method and its route, ids masked), the commit the
  workflow ran from, and the commits staging's API and site were on before
  and after the walk (`staging.changed_during_walk` says when staging
  redeployed mid-walk).
- `evidence.sealed`: the row's screenshots and full failure text, encrypted
  with `WALK_EVIDENCE_KEY`. Logs and artifacts of a public repository are
  public, so nothing a page showed is uploaded in the clear. Even inside it,
  the account's address and password are replaced by `<WALK_EMAIL>` and
  `<WALK_PASSWORD>` before any note is written (Playwright's own call log
  repeats a typed value), and the sign-in fields are blacked out in every
  screenshot.

And `walk-summary` with `summary.json`: every walk's outcome in one file. The
run's summary page shows the same as a table.

To open a sealed file, pass the key in the environment, read straight from
where it is stored (never typed or printed):

```bash
WALK_EVIDENCE_KEY="$(<command that prints the stored key>)" node walks/open-evidence.js evidence.sealed opened/
```

## Setting it up (once)

1. In the repository's settings, create the environment `staging-walks` and
   limit its deployment branches to `main`. Create it before the first run:
   a run that names a missing environment creates it with no branch limit.
2. Add these environment secrets. No value goes anywhere else:
   - `WALK_<PERSON>_EMAIL` and `WALK_<PERSON>_PASSWORD` for each person in
     `rows.json` other than `SIGNED_OUT`. The walk step names each of them in
     full (a secret read by a computed name would send the runner every
     secret), so a new person is also added there; the guard tests build the
     expected expressions from `rows.json`;
   - `WALK_EVIDENCE_KEY`, at least 20 characters.
3. Each person's account is new and used only by these scripts: synthetic,
   no second factor, the current terms already agreed (again whenever the
   terms version changes: a walk stops at the terms gate and never agrees),
   onboarding finished, and the same
   barn and records as the walk pack's hand walk reads. The walks in this
   folder also need: one open task assigned to the barn manager's script
   account (FF-01-R003 C2 checks its due pill), at least one invoice the barn
   manager can see (FF-32-R001), and at least one horse on the groom's Horses
   page (FF-01-R004, FF-01-R010). A walk without its data fails and says what
   is missing; it never passes on an empty list.

## Adding a row

1. Add the walk to `rows.json`: `row` (the Build Plan id), `person`, `leg`
   when the row has several people (`"1 of 3"`), `title`, and `evidence`
   (true for a Build Plan row).
2. Add `rows/<row>.<PERSON>.spec.js`:

   ```js
   const { walk } = require('../lib/walk');

   walk({ row: 'FF-00-R000', person: 'BARN_MANAGER' }, async ({ page, step, expect }) => {
     await step('C1', 'What the person sees, in the walk pack\'s words', async () => {
       await page.goto('/some/route');
       await expect(page.getByTestId('some-testid')).toBeVisible();
     });
   });
   ```

   A signed-in row signs in first, as its own step. Each `step` takes a
   screenshot; the first failing step stops the row. Read only: a row that
   would write on staging is not scripted here. `page.goto` takes a site path
   written in the spec.
3. Keep page text out of the spec: check test ids, headings and button
   labels, not people's names. The spec is public, and so is what it puts in
   `result.json`. A step's id and title and a `WalkFailure`'s message and
   kind (`data`, `setup` or `check`) are plain text written in the spec,
   never a value read from the page. Any other failure is summarised in fixed
   words; its own text, an `expect` message included, goes only into the
   sealed notes. A row with no data to check fails with a `data` failure
   that says what is missing; the guard tests require one unless the row is
   in their `NEEDS_NO_DATA`. A step reports the root cause first: a write the
   guard stopped (`write-stopped`), then a read of the staging API that
   failed in that step or is still waiting after 5 seconds, which turns a
   `data` failure into `read-failed` naming the read, since an empty list
   after a failed read may not mean missing data. A read fails with a server
   error (5xx), 408, 429 or no answer; another 4xx is an answer the app may
   expect (the menu asks whether a feature is there and is told 403 or 404),
   and a read the page cancelled does not count. A read counts in the step it
   failed in, so a walk whose list is read in an earlier step checks the
   list's own error state, as FF-01-R003 C2 does with its alert.
4. A card that can fail to read shows a failed form ("Unavailable", a
   "Checked" time with an alert). Wait for the card's answer, then refuse the
   failed form: a read that failed must never pass.
5. The guard tests allow only the names and members they list, typing only
   into the search box, and no literal, step title or regex that names a
   control that saves, sends or agrees. A new Playwright call means adding its name to
   `SPEC_MEMBERS` there, in the same change, where review can see it.
6. A spec is a file directly in `rows/`. The runner runs nothing else, and any
   other file there fails the digest pin.

## Changing the runner

The workflow and every file here but the specs, `rows.json` and this README
are pinned by digest in the guard tests. A change to one fails them until
its entry in `RUNNER_DIGESTS` is updated in the same change, so the change
shows in review. Check it against the rules at the top of that test file.

## Running locally

Signed-out rows need no secrets:

```bash
cd walks
npm ci --ignore-scripts
npx playwright install --only-shell chromium
npx playwright test --config playwright.config.js rows/SELFTEST-SIGN-IN-PAGE.SIGNED_OUT.spec.js
```

A signed-in row reads `WALK_PERSON`, `WALK_EMAIL` and `WALK_PASSWORD` from the
environment; locally there are none, so its sign-in step fails and says so.
