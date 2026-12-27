# Scripted staging walks

Playwright replays of walk-pack rows on staging, one run per row and person,
each signed in with an account made only for these scripts (route decision D2,
27 Dec 2026). A checked row can then be checked again after every promotion
and every day, without anyone at a keyboard.

The workflow is `.github/workflows/staging-walks.yml`. It runs only from
`main`, by hand (Actions, Staging walks, Run workflow) or daily at 06:41 UTC.
It never runs from a pull request.

## Staging only

The site and API are constants in `lib/staging.js`. Production is kept out
three ways: Chromium is started unable to resolve the production domain or any
subdomain of it (which also stops redirect hops and WebSockets), the browser
context aborts any request to it, and any request or WebSocket seen going there
fails the row. Specs send no requests of their own; the guard tests in
`backend/tests/test_staging_walks_workflow.py` refuse an absolute URL or a
request API in a spec.

## Walks and run ids

A walk is one row walked by one person. A row whose clauses need several
people (a walk pack's "leg 1 of 3") has one walk per person. Its run id is
`<row>.<PERSON>`, for example `FF-16-R001.TRAINER`; its spec is
`rows/<run id>.spec.js` and its artifact `walk-row-<run id>`. To run by hand,
give row ids (every person's walk of that row), run ids, or `all`.

## What a run leaves

One artifact per walk, `walk-row-<row>.<PERSON>`, with:

- `result.json`: the row, its person, each step (id, title, route, pass or
  fail, screenshot name and sha256), the failure kind if any, the commit the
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
     `rows.json` other than `SIGNED_OUT`;
   - `WALK_EVIDENCE_KEY`, at least 20 characters.
3. Each person's account is new and used only by these scripts: synthetic,
   no second factor, terms already agreed, onboarding finished, and the same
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
   would write on staging is not scripted here.
3. Keep page text out of the spec: check test ids, headings and button
   labels, not people's names. The spec is public.
4. A card that can fail to read shows a failed form ("Unavailable", a
   "Checked" time with an alert). Wait for the card's answer, then refuse the
   failed form: a read that failed must never pass.
5. The guard tests refuse controls that save, send or agree, typing anywhere
   but the search box, and any request a spec makes itself.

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
