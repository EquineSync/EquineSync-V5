// One walk-pack row as one Playwright test, with a result file a person can
// keep as evidence: results/<row>/result.json.
//
// The repository is public, and so are its Actions logs and artifacts. So the
// result file and the console carry only what the repository already says
// (row ids, step titles, routes) plus pass or fail. Anything read off a page
// (error text, screenshots) goes under results/<row>/private/ and
// results/<row>/screenshots/, which seal-evidence.js encrypts before upload.
'use strict';

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const { test, expect } = require('@playwright/test');
const { readStagingRelease, stagingProblem, guardContext } = require('./staging');
const { registryEntry } = require('./registry');
const { redact } = require('./redact');

const RESULTS = path.resolve(__dirname, '..', 'results');
const SCHEMA = 'equinesync-staging-walk/1';
const STEP_ID = /^[A-Za-z0-9][A-Za-z0-9.-]{0,19}$/;
const LIST_READ = /^\/api(\/[a-z0-9-]+)+$/;

// A failure whose message is already safe to show in public. A 'data'
// failure names its list's own read, a path on the staging API such as
// /api/horses, so the runner can tell an empty list from one it could not read.
class WalkFailure extends Error {
  constructor(message, kind, read) {
    super(message);
    this.name = 'WalkFailure';
    this.kind = kind || 'setup';
    this.read = typeof read === 'string' && LIST_READ.test(read) ? read : null;
  }
}

// The public line for a failure. A WalkFailure's message is text written in
// a spec or here; a stopped write also names each request by its method and
// its route, with ids masked. Any other error is named in fixed words only (the check or
// the call that failed, or the kind of error), never by its text: Playwright
// puts an expect message, and some of its own errors put a value, on the
// first line. The sealed notes keep the whole text.
const MATCHERS = new Set([
  'toBe', 'toBeEnabled', 'toBeGreaterThan', 'toBeGreaterThanOrEqual', 'toBeLessThan', 'toBeLessThanOrEqual',
  'toBeVisible', 'toContainText', 'toEqual', 'toHaveAttribute', 'toHaveCount', 'toHaveText', 'toHaveURL',
  'toHaveValue', 'toMatch',
]);
const CALLS = new Set([
  'boundingBox', 'click', 'count', 'fill', 'getAttribute', 'goBack', 'goto', 'innerText', 'scrollIntoViewIfNeeded',
  'setOffline', 'waitFor', 'waitForResponse', 'waitForURL',
]);
const ERROR_NAMES = new Set(['Error', 'TypeError', 'RangeError', 'ReferenceError', 'SyntaxError', 'TimeoutError']);

function summarize(error) {
  if (error instanceof WalkFailure) return redact(error.message).slice(0, 300);
  const text = String((error && error.message) || '');
  for (const found of text.matchAll(/\bexpect\((locator|page|received)\)\.(not\.)?([A-Za-z]+)\(/g)) {
    if (MATCHERS.has(found[3])) return `expect(${found[1]}).${found[2] || ''}${found[3]}() failed`;
  }
  const timeout = text.match(/\b(locator|page)\.([A-Za-z]+): Timeout \d+ms exceeded/);
  if (timeout && CALLS.has(timeout[2])) return `${timeout[1]}.${timeout[2]}: Timeout exceeded`;
  const name = error && ERROR_NAMES.has(error.name) ? error.name : 'Error';
  return `${name}, its text in the sealed notes`;
}

function failureKind(error) {
  if (error instanceof WalkFailure) return error.kind;
  if (error && error.name === 'TimeoutError') return 'timeout';
  if (/expect\(/.test(String(error && error.message))) return 'check';
  return 'error';
}

// A route with no query or fragment (which can carry tokens), keeping only
// segments that read as route words: lowercase letters and dashes. Any other
// segment (an id, a number, a name with capitals) becomes :id.
function maskedPath(url) {
  try {
    return new URL(url).pathname
      .split('/')
      .map((part) => (part === '' || /^[a-z][a-z-]{0,39}$/.test(part) ? part : ':id'))
      .join('/');
  } catch (_) {
    return null;
  }
}

function writeJson(file, value) {
  const temporary = `${file}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(value, null, 2) + '\n');
  fs.renameSync(temporary, file);
}

function workflowContext() {
  const env = process.env;
  if (!env.GITHUB_ACTIONS) return { local: true };
  return {
    local: false,
    repository: env.GITHUB_REPOSITORY || null,
    workflow: env.GITHUB_WORKFLOW || null,
    run_id: env.GITHUB_RUN_ID || null,
    run_attempt: env.GITHUB_RUN_ATTEMPT || null,
    event: env.GITHUB_EVENT_NAME || null,
    ref: env.GITHUB_REF || null,
    commit: env.GITHUB_SHA || null,
  };
}

class Recorder {
  constructor(entry) {
    this.dir = path.join(RESULTS, entry.run);
    fs.rmSync(this.dir, { recursive: true, force: true });
    fs.mkdirSync(path.join(this.dir, 'screenshots'), { recursive: true });
    fs.mkdirSync(path.join(this.dir, 'private'), { recursive: true });
    this.page = null;
    this.blocked = new Set();
    this.writes = new Set();
    this.lastRead = null;
    this.result = {
      schema: SCHEMA,
      run: entry.run,
      row: entry.row,
      person: entry.person,
      leg: entry.leg || null,
      title: entry.title,
      evidence: entry.evidence,
      outcome: 'running',
      started_at: new Date().toISOString(),
      finished_at: null,
      workflow: workflowContext(),
      staging: { before: null, after: null, changed_during_walk: null },
      account: null,
      blocked_production_hosts: [],
      // Writes the guard stopped (method and route, ids masked): any one fails
      // the row. The counts are requests stopped without failing it.
      writes_stopped: [],
      requests_stopped: { other_hosts: 0, app_analytics: 0 },
      failure: null,
      steps_passed: 0,
      steps_total: 0,
      steps: [],
      sealed_evidence: null,
    };
    this.write();
  }

  write() {
    writeJson(path.join(this.dir, 'result.json'), this.result);
  }

  // The full error, for the sealed notes only, with the account's address and
  // password taken out first.
  note(label, error) {
    const text = `${new Date().toISOString()} ${label}\n${redact((error && error.stack) || error)}\n\n`;
    fs.appendFileSync(path.join(this.dir, 'private', 'failures.txt'), text);
  }

  onBlocked(host) {
    this.blocked.add(host);
    this.result.blocked_production_hosts = [...this.blocked].sort();
  }

  // Why an empty list may not mean missing data: how the list's own read
  // ended, if it did not answer 2xx. Null when the read answered 2xx.
  listUnread(path) {
    if (!path || !this.lastRead) return null;
    const read = this.lastRead('GET', path);
    if (!read) return 'was never sent';
    if (read.state === 'waiting') return 'is still waiting';
    if (read.state === 'cancelled') return 'was cancelled before it answered';
    if (read.state === 'failed' || read.status === null) return 'got no answer';
    if (read.status < 200 || read.status > 299) return `answered ${read.status}`;
    return null;
  }

  onWrite(method, url) {
    this.writes.add(`${method} ${maskedPath(url)}`);
    this.result.writes_stopped = [...this.writes].sort();
  }

  // What the guard saw that fails the row, if anything.
  guardFailure() {
    if (this.blocked.size) return new WalkFailure('a request to a production host was blocked', 'production-request');
    if (this.writes.size) return new WalkFailure(`a write was stopped: ${[...this.writes].sort().join(', ')}`, 'write-stopped');
    return null;
  }

  async screenshot(entry) {
    if (!this.page || this.page.isClosed()) return;
    const name = `${this.result.run}__${String(entry.n).padStart(2, '0')}__${entry.id}.png`;
    const file = path.join(this.dir, 'screenshots', name);
    try {
      // The sign-in fields are blacked out, so a screenshot taken while the
      // sign-in page is open never shows the address typed into it.
      const mask = [this.page.getByTestId('login-email'), this.page.getByTestId('login-password')];
      await this.page.screenshot({ path: file, fullPage: true, timeout: 15_000, mask });
      entry.screenshot = name;
      entry.screenshot_sha256 = crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
    } catch (error) {
      this.note(`screenshot for step ${entry.n} ${entry.id}`, error);
    }
  }

  // Run one check. A step that fails stops the row: later steps usually
  // depend on it, and a row passes only when every step it ran passed.
  async step(id, title, fn) {
    if (!STEP_ID.test(id)) throw new Error(`step id ${JSON.stringify(id)} must be short letters, digits, dots or dashes`);
    if (this.result.steps.some((s) => s.id === id)) throw new Error(`step id ${id} is used twice in ${this.result.run}`);
    const entry = {
      n: this.result.steps.length + 1, id, title, outcome: 'running',
      started_at: new Date().toISOString(), duration_ms: null, path: null,
      screenshot: null, screenshot_sha256: null, failure: null,
    };
    this.result.steps.push(entry);
    this.write();
    const started = Date.now();
    try {
      await fn();
      const stopped = this.guardFailure();
      if (stopped) throw stopped;
      entry.outcome = 'pass';
    } catch (error) {
      entry.outcome = 'fail';
      // The root cause first: what the guard stopped, then a list whose own
      // read did not answer 2xx, then the error itself.
      let reason = this.guardFailure() || error;
      const unread = reason === error && error instanceof WalkFailure && error.kind === 'data' ? this.listUnread(error.read) : null;
      if (unread) {
        reason = new WalkFailure(`the list's read GET ${error.read} ${unread}, so the empty list may not mean missing data`, 'read-failed');
      }
      entry.failure = { kind: failureKind(reason), summary: summarize(reason) };
      this.note(`step ${entry.n} ${id}`, error);
    } finally {
      entry.duration_ms = Date.now() - started;
      entry.path = this.page ? maskedPath(this.page.url()) : null;
      await this.screenshot(entry);
      this.write();
    }
    if (entry.outcome === 'fail') {
      throw new WalkFailure(`step ${id} failed (${entry.failure.kind}): ${entry.failure.summary}`, entry.failure.kind);
    }
  }

  finish(testInfo) {
    const r = this.result;
    r.finished_at = new Date().toISOString();
    for (const s of r.steps) if (s.outcome === 'running') s.outcome = 'interrupted';
    r.steps_total = r.steps.length;
    r.steps_passed = r.steps.filter((s) => s.outcome === 'pass').length;
    const before = r.staging.before || {};
    const after = r.staging.after || {};
    r.staging.changed_during_walk = Boolean(
      (before.api_commit && after.api_commit && before.api_commit !== after.api_commit)
      || (before.site_commit && after.site_commit && before.site_commit !== after.site_commit),
    );
    const allPassed = r.steps_total > 0 && r.steps_passed === r.steps_total;
    const stopped = this.guardFailure();
    r.outcome = testInfo.status === 'passed' && allPassed && !stopped ? 'pass' : 'fail';
    if (r.outcome === 'fail' && !r.failure) {
      const failed = r.steps.find((s) => s.outcome !== 'pass');
      if (failed && failed.failure) r.failure = { step: failed.id, ...failed.failure };
      else if (testInfo.status === 'timedOut') r.failure = { step: failed ? failed.id : null, kind: 'timeout', summary: 'the row ran past its time limit' };
      else if (testInfo.error) {
        r.failure = { step: failed ? failed.id : null, kind: failureKind(testInfo.error), summary: summarize(testInfo.error) };
        this.note('row', testInfo.error.stack || testInfo.error.message);
      } else if (stopped) r.failure = { step: null, kind: stopped.kind, summary: summarize(stopped) };
      else r.failure = { step: null, kind: 'error', summary: 'the row ended without passing a step' };
    }
    this.write();
  }
}

// Sign in through the sign-in page, as a person does, then confirm the session
// is the account the secrets name. Errors here never repeat the address.
async function signIn(page, person, recorder) {
  const email = (process.env.WALK_EMAIL || '').trim();
  const password = process.env.WALK_PASSWORD || '';
  if (process.env.WALK_PERSON && process.env.WALK_PERSON !== person) {
    throw new WalkFailure(`this job was started for ${process.env.WALK_PERSON}, not ${person}`);
  }
  if (!email || !password) {
    throw new WalkFailure(`the secrets WALK_${person}_EMAIL and WALK_${person}_PASSWORD are not set for this job`);
  }
  await page.goto('/login');
  const reply = page.waitForResponse(
    (r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/auth/login',
    { timeout: 60_000 },
  );
  await page.getByTestId('login-email').fill(email);
  await page.getByTestId('login-password').fill(password);
  await page.getByTestId('login-submit').click();
  const answer = await reply;
  if (answer.status() !== 200) throw new WalkFailure(`sign-in answered ${answer.status()}`, 'sign-in');
  const body = await answer.json().catch(() => ({}));
  if (body.mfa_required) {
    throw new WalkFailure('the account asks for a second factor; a script account must not have one', 'sign-in');
  }
  const user = body.user || {};
  if (String(user.email || '').toLowerCase() !== email.toLowerCase()) {
    throw new WalkFailure('the session is not the account the secrets name', 'sign-in');
  }
  // A role name, never other text the server sent.
  recorder.result.account = { role: /^[a-z][a-z_]{0,39}$/.test(String(user.role)) ? user.role : null };
  recorder.write();
  await page.waitForURL((url) => !url.pathname.startsWith('/login'), { timeout: 60_000 });
  const termsHeld = await page.getByTestId('terms-gate')
    .waitFor({ state: 'visible', timeout: 3_000 }).then(() => true, () => false);
  if (termsHeld) {
    throw new WalkFailure('the account must first agree to the current terms; staging set-up does that once, a walk never does', 'sign-in');
  }
}

// walk({ row, person }, async ({ page, step, expect }) => { ... })
//
// The row and person must be an entry in rows.json. A signed-in walk signs in
// first, as its own step; the body then runs its checks with
// step(id, title, fn).
function walk(meta, body) {
  const entry = registryEntry(meta.row, meta.person);
  let recorder = null;

  test(entry.run, async ({ page, context, request }) => {
    recorder = new Recorder(entry);
    recorder.page = page;
    // The page opens the site by path only: a javascript: or data: address
    // would run code in the signed-in page, out of the guard's sight, and a
    // path starting // or with a tab or backslash could name another host.
    const goto = page.goto.bind(page);
    Object.defineProperty(page, 'goto', {
      value: (target, options) => {
        if (typeof target !== 'string' || !/^\/(?![/\\])[\w\-./?=&%~]*$/.test(target)) {
          throw new WalkFailure('a walk opens the site by path only', 'setup');
        }
        return goto(target, options);
      },
      writable: false,
      configurable: false,
    });
    const guard = await guardContext(context, {
      production: (host) => recorder.onBlocked(host),
      offsite: () => { recorder.result.requests_stopped.other_hosts += 1; },
      quiet: () => { recorder.result.requests_stopped.app_analytics += 1; },
      write: (method, url) => recorder.onWrite(method, url),
    });
    recorder.lastRead = guard.lastRead;
    recorder.result.staging.before = await readStagingRelease(request);
    recorder.write();
    const problem = stagingProblem(recorder.result.staging.before);
    if (problem) {
      recorder.result.failure = { step: null, kind: 'preflight', summary: problem };
      throw new WalkFailure(problem, 'preflight');
    }
    const step = (id, title, fn) => recorder.step(id, title, fn);
    if (entry.person !== 'SIGNED_OUT') {
      await step('sign-in', 'Sign in on the sign-in page with the row\'s script account', () => signIn(page, entry.person, recorder));
    }
    await body({ page, step, expect });
  });

  test.afterEach(async ({ request }, testInfo) => {
    if (!recorder) return;
    recorder.result.staging.after = await readStagingRelease(request);
    recorder.finish(testInfo);
  });
}

module.exports = { walk, expect, WalkFailure, summarize, maskedPath };
