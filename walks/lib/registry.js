// The rows a scripted walk can run, from rows.json. Every row has exactly one
// spec file, rows/<row>.spec.js, and every spec file has a row here.
'use strict';

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const ROW_ID = /^(FF-\d{2}-R\d{3}|SELFTEST-[A-Z0-9-]{1,30})$/;
// SIGNED_OUT walks with no account. Every other person is a script-only
// account whose details are the secrets WALK_<PERSON>_EMAIL and
// WALK_<PERSON>_PASSWORD of the staging-walks environment.
const PERSON = /^(SIGNED_OUT|[A-Z][A-Z0-9_]{1,30})$/;

function loadRegistry() {
  const file = path.join(ROOT, 'rows.json');
  const data = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (!data || !Array.isArray(data.rows)) throw new Error('rows.json needs a "rows" list');
  const seen = new Set();
  for (const entry of data.rows) {
    if (!entry || !ROW_ID.test(entry.row || '')) throw new Error('rows.json: a row id is missing or malformed');
    if (seen.has(entry.row)) throw new Error(`rows.json: ${entry.row} is listed twice`);
    seen.add(entry.row);
    if (!PERSON.test(entry.person || '')) throw new Error(`rows.json: ${entry.row} has no valid person`);
    if (typeof entry.title !== 'string' || !entry.title.trim()) throw new Error(`rows.json: ${entry.row} has no title`);
    if (typeof entry.evidence !== 'boolean') throw new Error(`rows.json: ${entry.row} must say whether it is evidence`);
    if (!fs.existsSync(specPath(entry.row))) throw new Error(`rows.json: ${entry.row} has no spec file`);
  }
  for (const name of fs.readdirSync(path.join(ROOT, 'rows'))) {
    const match = /^(.+)\.spec\.js$/.exec(name);
    if (match && !seen.has(match[1])) throw new Error(`rows/${name} has no entry in rows.json`);
  }
  return data.rows;
}

function specPath(row) {
  return path.join(ROOT, 'rows', `${row}.spec.js`);
}

function registryEntry(row) {
  const entry = loadRegistry().find((r) => r.row === row);
  if (!entry) throw new Error(`${row} is not in rows.json`);
  return entry;
}

module.exports = { ROW_ID, PERSON, loadRegistry, registryEntry, specPath };
