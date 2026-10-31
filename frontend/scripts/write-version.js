#!/usr/bin/env node
/*
 * FF-44-R001: every build publishes which commit it is, at /version.json, so
 * the readiness probe can tell what www actually serves. From 30 Oct 19:40Z
 * to 31 Oct 10:00Z 2026, Vercel's production branch was `main` and
 * www.equine-sync.com served unpromoted main builds; nothing noticed, because
 * every check read only the backend's release.commit.
 *
 * Runs as the `postbuild` npm hook. Vercel injects VERCEL_GIT_COMMIT_SHA,
 * VERCEL_GIT_COMMIT_REF and VERCEL_ENV at build time; elsewhere (CI, local,
 * native shells) they are absent and the file says so with nulls. Each value
 * is shape-checked, so nothing unexpected is ever published.
 */
const fs = require("fs");
const path = require("path");

const ENVS = new Set(["production", "preview", "development"]);

function versionInfo(env, now = new Date()) {
  const sha = String(env.VERCEL_GIT_COMMIT_SHA || "").trim().toLowerCase();
  const ref = String(env.VERCEL_GIT_COMMIT_REF || "").trim();
  const vercelEnv = String(env.VERCEL_ENV || "").trim();
  return {
    commit: /^[0-9a-f]{40}$/.test(sha) ? sha : null,
    ref: /^[A-Za-z0-9._/-]{1,200}$/.test(ref) ? ref : null,
    vercel_env: ENVS.has(vercelEnv) ? vercelEnv : null,
    built_at: now.toISOString(),
  };
}

function writeVersion(buildDir, env) {
  if (!fs.existsSync(buildDir)) {
    throw new Error(`build directory not found: ${buildDir}`);
  }
  const info = versionInfo(env);
  fs.writeFileSync(path.join(buildDir, "version.json"), JSON.stringify(info) + "\n");
  return info;
}

if (require.main === module) {
  const buildDir = process.argv[2] || path.join(__dirname, "..", "build");
  const info = writeVersion(buildDir, process.env);
  console.log(`version.json: commit=${info.commit || "none"} ref=${info.ref || "none"} env=${info.vercel_env || "none"}`);
}

module.exports = { versionInfo, writeVersion };
