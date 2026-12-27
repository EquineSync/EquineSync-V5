// Takes the script account's address and password out of any text before it is
// written down, even in the sealed notes. Playwright's own call log repeats a
// fill() value (`fill("…")`), so an error from the sign-in step can carry the
// secret itself; nothing that reads an error may trust it to be clean.
'use strict';

// name -> whether letter case is ignored. The password goes first, in case it
// contains the address. An address is the same address in any case (the server
// may store it lower-cased); a password is not.
const NAMES = [['WALK_PASSWORD', false], ['WALK_EMAIL', true]];

const escapeHtml = (value) => value
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

// The forms a value can take in an error: as typed, JSON-quoted (once or
// twice), URL-encoded (as a path or as a query string), HTML-escaped.
function formsOf(value) {
  const json = JSON.stringify(value).slice(1, -1);
  const forms = new Set([
    value,
    json,
    JSON.stringify(json).slice(1, -1),
    encodeURIComponent(value),
    new URLSearchParams({ v: value }).toString().slice(2),
    escapeHtml(value),
  ]);
  return [...forms].filter((form) => form.length >= 4).sort((a, b) => b.length - a.length);
}

const escapeRegExp = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

function redact(text) {
  let out = String(text);
  for (const [name, anyCase] of NAMES) {
    const raw = process.env[name] || '';
    for (const value of new Set([raw, raw.trim()])) {
      if (value.length < 4) continue;
      for (const form of formsOf(value)) {
        out = out.replace(new RegExp(escapeRegExp(form), anyCase ? 'gi' : 'g'), `<${name}>`);
      }
    }
  }
  return out;
}

module.exports = { redact };
