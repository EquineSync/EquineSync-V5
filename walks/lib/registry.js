// The walks a scripted run can make, from rows.json.
//
// A walk is one row walked by one person: a row whose clauses need several
// people (a walk pack's "leg 1 of 3") has one entry per person. Its run id is
// <row>.<PERSON>, for example FF-16-R001.TRAINER, and its spec file is
// rows/<run id>.spec.js. Every entry has exactly one spec file and every spec
// file has an entry.
'use strict';

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const ROW_ID = /^(FF-\d{2}-R\d{3}|SELFTEST-[A-Z0-9-]{1,30})$/;
// SIGNED_OUT walks with no account. Every other person is a script-only
// account whose details are the secrets WALK_<PERSON>_EMAIL and
// WALK_<PERSON>_PASSWORD of the staging-walks environment.
const PERSON = /^(SIGNED_OUT|[A-Z][A-Z0-9_]{1,30})$/;
const LEG = /^\d of \d$/;

function runId(entry) {
  return `${entry.row}.${entry.person}`;
}

function specPath(id) {
  return path.join(ROOT, 'rows', `${id}.spec.js`);
}

function loadRegistry() {
  const data = JSON.parse(fs.readFileSync(path.join(ROOT, 'rows.json'), 'utf8'));
  if (!data || !Array.isArray(data.rows)) throw new Error('rows.json needs a "rows" list');
  const seen = new Set();
  const entries = data.rows.map((entry) => {
    if (!entry || !ROW_ID.test(entry.row || '')) throw new Error('rows.json: a row id is missing or malformed');
    if (!PERSON.test(entry.person || '')) throw new Error(`rows.json: ${entry.row} has no valid person`);
    const id = runId(entry);
    if (seen.has(id)) throw new Error(`rows.json: ${id} is listed twice`);
    seen.add(id);
    if (entry.leg !== undefined && !LEG.test(entry.leg)) throw new Error(`rows.json: ${id} leg must read like "2 of 3"`);
    if (typeof entry.title !== 'string' || !entry.title.trim()) throw new Error(`rows.json: ${id} has no title`);
    if (typeof entry.evidence !== 'boolean') throw new Error(`rows.json: ${id} must say whether it is evidence`);
    if (!fs.existsSync(specPath(id))) throw new Error(`rows.json: ${id} has no spec file rows/${id}.spec.js`);
    return { ...entry, run: id };
  });
  for (const name of fs.readdirSync(path.join(ROOT, 'rows'))) {
    const match = /^(.+)\.spec\.js$/.exec(name);
    if (match && !seen.has(match[1])) throw new Error(`rows/${name} has no entry in rows.json`);
  }
  return entries;
}

function registryEntry(row, person) {
  const id = runId({ row, person });
  const entry = loadRegistry().find((r) => r.run === id);
  if (!entry) throw new Error(`${id} is not in rows.json`);
  return entry;
}

module.exports = { ROW_ID, PERSON, runId, loadRegistry, registryEntry, specPath };
