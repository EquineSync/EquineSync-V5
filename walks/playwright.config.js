// Scripted staging walks. One row per run: the workflow starts this once per
// row, with that row's spec file and that row's person's secrets.
'use strict';

const path = require('path');
const { defineConfig } = require('@playwright/test');
const { STAGING_SITE, RESOLVER_RULE } = require('./lib/staging');

// A walk is a file directly in rows/. A spec in a folder under it would match
// the workflow's file filter and run beside the real one, with its secrets.
const ROWS = path.join(__dirname, 'rows');
const ONLY_IN_ROWS = new RegExp(`^${ROWS.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}[\\\\/][^\\\\/]+\\.spec\\.js$`);

module.exports = defineConfig({
  testDir: ROWS,
  testMatch: ONLY_IN_ROWS,
  // One fixed, empty tsconfig for every file. Playwright otherwise looks for a
  // tsconfig.json or jsconfig.json from each file's folder upward, and one at
  // the repository root could map Playwright's test package to other code. The file
  // here also ends that search for the config itself.
  tsconfig: path.join(__dirname, 'tsconfig.json'),
  workers: 1,
  fullyParallel: false,
  // No retries: a row that passes only on a second try is not a checked row.
  retries: 0,
  timeout: 5 * 60_000,
  expect: { timeout: 15_000 },
  reporter: [['./lib/reporter.js']],
  outputDir: './test-results',
  use: {
    baseURL: STAGING_SITE,
    browserName: 'chromium',
    headless: true,
    viewport: { width: 1280, height: 900 },
    locale: 'en-US',
    // The walk keeps its own screenshots (results/<row>/screenshots); traces
    // and videos would hold page text outside the sealed bundle.
    screenshot: 'off',
    trace: 'off',
    video: 'off',
    serviceWorkers: 'block',
    // The browser cannot resolve a production host (see lib/staging.js).
    launchOptions: { args: [RESOLVER_RULE] },
    actionTimeout: 20_000,
    navigationTimeout: 60_000,
  },
});
