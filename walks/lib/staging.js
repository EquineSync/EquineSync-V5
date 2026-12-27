// Where a scripted walk may go, and what staging was running when it went.
//
// The target is fixed here, on main, and never read from the environment, a
// secret or a dispatch input: a scripted walk signs in, so the place it signs
// in must not be something a caller can change. These are the one staging pair
// (25 Oct 2026): the git-main site, whose API is app-development.
'use strict';

const STAGING_SITE = 'https://equine-sync-v5-git-main-equine-sync.vercel.app';
const STAGING_API = 'https://equinesync-api-app-development.onrender.com';

// Production lives under this domain. A walk never sends a request there: the
// browser context aborts any request to it and the row fails (see guardContext).
const PRODUCTION_DOMAIN = 'equine-sync.com';

function isProductionHost(hostname) {
  const host = String(hostname || '').toLowerCase().replace(/\.$/, '');
  return host === PRODUCTION_DOMAIN || host.endsWith('.' + PRODUCTION_DOMAIN);
}

// Refuse to start if the constants above were ever pointed at production.
for (const origin of [STAGING_SITE, STAGING_API]) {
  if (isProductionHost(new URL(origin).hostname)) {
    throw new Error('A scripted walk target is a production host; walks run on staging only.');
  }
}

// What staging runs right now, read without signing in: the API's
// /api/health/ready release.commit (its /api/health "version" is a stale
// label), and the site's /version.json. Never throws: an unread value is null
// and the result says so.
async function readStagingRelease(request) {
  const out = { api_commit: null, site_commit: null, site_ref: null, site_env: null, site_built_at: null };
  try {
    const reply = await request.get(STAGING_API + '/api/health/ready', { timeout: 60_000, failOnStatusCode: false });
    const body = await reply.json().catch(() => ({}));
    const commit = body && body.release && body.release.commit;
    if (typeof commit === 'string' && /^[0-9a-f]{40}$/.test(commit)) out.api_commit = commit;
  } catch (_) { /* recorded as null */ }
  try {
    const reply = await request.get(STAGING_SITE + '/version.json', { timeout: 30_000, failOnStatusCode: false });
    const body = await reply.json().catch(() => ({}));
    if (typeof body.commit === 'string' && /^[0-9a-f]{40}$/.test(body.commit)) out.site_commit = body.commit;
    if (typeof body.ref === 'string' && /^[\w./-]{1,100}$/.test(body.ref)) out.site_ref = body.ref;
    if (typeof body.vercel_env === 'string' && /^[a-z]{1,20}$/.test(body.vercel_env)) out.site_env = body.vercel_env;
    if (typeof body.built_at === 'string' && /^[0-9TZ:.-]{10,30}$/.test(body.built_at)) out.site_built_at = body.built_at;
  } catch (_) { /* recorded as null */ }
  return out;
}

// A site that reports itself as production is not staging, whatever its address.
function stagingProblem(release) {
  if (release.site_env === 'production') return 'the staging site reports vercel_env production';
  if (release.site_ref && release.site_ref !== 'main') return 'the staging site is not built from main';
  return null;
}

// Abort every request to a production host, and remember it so the row fails.
async function guardContext(context, onBlocked) {
  await context.route('**/*', async (route) => {
    let host = '';
    try { host = new URL(route.request().url()).hostname; } catch (_) { /* not a URL we can read */ }
    if (isProductionHost(host)) {
      onBlocked(host);
      await route.abort('blockedbyclient');
      return;
    }
    await route.continue();
  });
}

module.exports = { STAGING_SITE, STAGING_API, isProductionHost, readStagingRelease, stagingProblem, guardContext };
