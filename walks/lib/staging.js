// Where a scripted walk may go, and what staging was running when it went.
//
// The target is fixed here, on main, and never read from the environment, a
// secret or a dispatch input: a scripted walk signs in, so the place it signs
// in must not be something a caller can change. These are the one staging pair
// (25 Oct 2026): the git-main site, whose API is app-development.
'use strict';

const STAGING_SITE = 'https://equine-sync-v5-git-main-equine-sync.vercel.app';
const STAGING_API = 'https://equinesync-api-app-development.onrender.com';

// The only hosts a walk's browser may reach.
const STAGING_HOSTS = [new URL(STAGING_SITE).hostname, new URL(STAGING_API).hostname];

// Production lives under this domain. A walk never reaches it: the browser
// resolves only STAGING_HOSTS (RESOLVER_RULE), the context aborts any request to
// another host, and any request or WebSocket seen going to this domain fails the
// row (see guardContext).
const PRODUCTION_DOMAIN = 'equine-sync.com';

function hostIsUnder(domain, hostname) {
  const host = String(hostname || '').toLowerCase().replace(/\.$/, '');
  return host === domain || host.endsWith('.' + domain);
}

// A Chromium switch, passed by the config: every name but the listed hosts
// answers "not found", in any form (a subdomain, a trailing full stop, another
// platform's name for the same service). It also covers redirect hops and
// WebSockets, which a route handler never sees.
function resolverRule(hosts) {
  return `--host-resolver-rules=MAP * ~NOTFOUND, ${hosts.map((host) => `EXCLUDE ${host}`).join(', ')}`;
}

const RESOLVER_RULE = resolverRule(STAGING_HOSTS);

function isProductionHost(hostname) {
  return hostIsUnder(PRODUCTION_DOMAIN, hostname);
}

// Refuse to start if the constants above were ever pointed at production.
for (const origin of [STAGING_SITE, STAGING_API]) {
  if (isProductionHost(new URL(origin).hostname)) {
    throw new Error('A scripted walk target is a production host; walks run on staging only.');
  }
}

// What staging runs right now, read without signing in: the API's
// /api/health/ready release.commit (its /api/health "version" is a stale
// label), and the site's /version.json. These reads go from Node, not the
// browser, so they follow no redirect: a reply that is not a 200 from the host
// asked is unread. Never throws: an unread value is null, and its status says
// why.
async function readOne(request, url, timeout) {
  try {
    const reply = await request.get(url, { timeout, failOnStatusCode: false, maxRedirects: 0 });
    const status = reply.status();
    if (status !== 200 || new URL(reply.url()).hostname !== new URL(url).hostname) return { status, body: null };
    return { status, body: await reply.json().catch(() => null) };
  } catch (_) {
    return { status: null, body: null };
  }
}

async function readStagingRelease(request) {
  const out = {
    api_status: null, api_commit: null,
    site_status: null, site_commit: null, site_ref: null, site_env: null, site_built_at: null,
  };
  const api = await readOne(request, STAGING_API + '/api/health/ready', 60_000);
  out.api_status = api.status;
  const commit = api.body && api.body.release && api.body.release.commit;
  if (typeof commit === 'string' && /^[0-9a-f]{40}$/.test(commit)) out.api_commit = commit;
  const site = await readOne(request, STAGING_SITE + '/version.json', 30_000);
  out.site_status = site.status;
  const body = site.body || {};
  if (typeof body.commit === 'string' && /^[0-9a-f]{40}$/.test(body.commit)) out.site_commit = body.commit;
  if (typeof body.ref === 'string' && /^[\w./-]{1,100}$/.test(body.ref)) out.site_ref = body.ref;
  if (typeof body.vercel_env === 'string' && /^[a-z]{1,20}$/.test(body.vercel_env)) out.site_env = body.vercel_env;
  if (typeof body.built_at === 'string' && /^[0-9TZ:.-]{10,30}$/.test(body.built_at)) out.site_built_at = body.built_at;
  return out;
}

// A site that reports itself as production is not staging, whatever its address.
function stagingProblem(release) {
  for (const [what, status] of [['API', release.api_status], ['site', release.site_status]]) {
    if (status >= 300 && status < 400) return `the staging ${what} answered a read with a redirect`;
  }
  if (release.site_env === 'production') return 'the staging site reports vercel_env production';
  if (release.site_ref && release.site_ref !== 'main') return 'the staging site is not built from main';
  return null;
}

// What a walk's browser may do. A read (GET, HEAD, OPTIONS) to a staging host
// goes through. So do two writes: signing in, and the private draft the app
// opens by itself for a form on the page (one per form and person, reused
// after; nothing is typed into it). The app's own analytics event is stopped
// without failing the row; every other write is stopped and fails the row.
// Nothing reaches any other host.
const READ_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);
const API_HOST = new URL(STAGING_API).hostname;
const POLICY = {
  hosts: STAGING_HOSTS,
  apiHost: API_HOST,
  isProduction: isProductionHost,
  letThrough: [
    { method: 'POST', host: API_HOST, path: '/api/auth/login' },
    { method: 'POST', host: API_HOST, path: '/api/recovery-drafts/open' },
  ],
  stopQuietly: [{ method: 'POST', host: API_HOST, path: '/api/events' }],
};

const matches = (rules, method, url) =>
  rules.some((rule) => rule.method === method && rule.host === url.hostname && rule.path === url.pathname);

// report: { production(host), offsite(), quiet(), write(method, url) }. It
// returns { lastRead(method, path) }, how the latest read of that path on the
// staging API ended, or null if none was sent. A
// request goes through the route handler, but a redirect hop and a WebSocket do
// not, so the request and websocket events are watched too. A hop to production
// fails the row, and so does a write to staging that the route never saw (a
// let-through write redirected to another path); that one is caught only after
// it was sent. A request a page sends as it unloads (a keepalive fetch, a
// beacon) reaches neither; a test checks the app sends none.
async function guardContext(context, report, policy = POLICY) {
  const hostOf = (url) => { try { return new URL(url).hostname; } catch (_) { return ''; } };
  const watchProduction = (url) => { const host = hostOf(url); if (policy.isProduction(host)) report.production(host); };
  const watch = (page) => page.on('websocket', (socket) => watchProduction(socket.url()));
  // Every read of the staging API, oldest first: { method, path, status,
  // state }, where state is waiting, answered, failed (no answer) or cancelled.
  // A redirect keeps its first path and takes the answer at the end of the
  // chain; an event for a hop already redirected is ignored.
  const reads = [];
  const entries = new Map();
  const readOf = (request) => { const entry = entries.get(request); return entry && entry.request === request ? entry : null; };
  context.on('request', (request) => {
    watchProduction(request.url());
    let url = null;
    try { url = new URL(request.url()); } catch (_) { return; }
    const method = request.method().toUpperCase();
    if (url.hostname === policy.apiHost && READ_METHODS.has(method)) {
      const from = request.redirectedFrom();
      let entry = from ? entries.get(from) : null;
      if (entry) Object.assign(entry, { request, status: null, state: 'waiting' });
      else reads.push(entry = { request, method, path: url.pathname, status: null, state: 'waiting' });
      entries.set(request, entry);
    }
    if (!policy.hosts.includes(url.hostname) || READ_METHODS.has(method)) return;
    if (!matches(policy.letThrough, method, url) && !matches(policy.stopQuietly, method, url)) report.write(method, request.url());
  });
  context.on('response', (response) => { const entry = readOf(response.request()); if (entry) entry.status = response.status(); });
  context.on('requestfinished', (request) => { const entry = readOf(request); if (entry) entry.state = 'answered'; });
  context.on('requestfailed', (request) => {
    const entry = readOf(request);
    const failure = request.failure();
    if (entry) entry.state = failure && /\bERR_ABORTED\b/.test(failure.errorText) ? 'cancelled' : 'failed';
  });
  context.pages().forEach(watch);
  context.on('page', watch);
  await context.route('**/*', async (route) => {
    const request = route.request();
    let url = null;
    try { url = new URL(request.url()); } catch (_) { /* aborted below */ }
    if (url && (url.protocol === 'data:' || url.protocol === 'blob:')) { await route.continue(); return; }
    if (!url || !policy.hosts.includes(url.hostname)) {
      if (url && policy.isProduction(url.hostname)) report.production(url.hostname);
      else report.offsite();
      await route.abort('blockedbyclient');
      return;
    }
    const method = request.method().toUpperCase();
    if (READ_METHODS.has(method) || matches(policy.letThrough, method, url)) { await route.continue(); return; }
    if (matches(policy.stopQuietly, method, url)) report.quiet();
    else report.write(method, request.url());
    await route.abort('blockedbyclient');
  });
  return {
    lastRead: (method, path) => {
      const read = [...reads].reverse().find((r) => r.method === method && r.path === path);
      return read ? { status: read.status, state: read.state } : null;
    },
  };
}

module.exports = {
  STAGING_SITE, STAGING_API, STAGING_HOSTS, RESOLVER_RULE, POLICY,
  hostIsUnder, resolverRule, isProductionHost, readStagingRelease, stagingProblem, guardContext,
};
