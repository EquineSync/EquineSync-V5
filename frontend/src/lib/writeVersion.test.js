/**
 * FF-44-R001: the build publishes its commit at /version.json
 * (frontend/scripts/write-version.js, run as the `postbuild` npm hook).
 */
const fs = require("fs");
const os = require("os");
const path = require("path");
const { versionInfo, writeVersion } = require("../../scripts/write-version");

const SHA = "a".repeat(40);
const NOW = new Date("2026-10-31T12:00:00Z");

test("publishes the commit, ref and environment Vercel injects", () => {
  const info = versionInfo(
    { VERCEL_GIT_COMMIT_SHA: SHA.toUpperCase(), VERCEL_GIT_COMMIT_REF: "release/production", VERCEL_ENV: "production" },
    NOW,
  );
  expect(info).toEqual({ commit: SHA, ref: "release/production", vercel_env: "production", built_at: NOW.toISOString() });
});

test("outside Vercel every value is null rather than guessed", () => {
  expect(versionInfo({}, NOW)).toEqual({ commit: null, ref: null, vercel_env: null, built_at: NOW.toISOString() });
});

test.each([
  ["a short id", { VERCEL_GIT_COMMIT_SHA: "abc1234" }],
  ["not hex", { VERCEL_GIT_COMMIT_SHA: "z".repeat(40) }],
  ["a ref with spaces", { VERCEL_GIT_COMMIT_REF: "main; rm -rf /" }],
  ["an unknown environment", { VERCEL_ENV: "staging-ish" }],
])("never publishes %s", (_label, env) => {
  const info = versionInfo(env, NOW);
  expect([info.commit, info.ref, info.vercel_env]).toEqual([null, null, null]);
});

test("writes version.json into the build directory", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "version-json-"));
  try {
    writeVersion(dir, { VERCEL_GIT_COMMIT_SHA: SHA });
    const written = JSON.parse(fs.readFileSync(path.join(dir, "version.json"), "utf8"));
    expect(written.commit).toBe(SHA);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("refuses to run without a build directory", () => {
  expect(() => writeVersion(path.join(os.tmpdir(), "no-such-build-dir-ff44"), {})).toThrow(/build directory not found/);
});
