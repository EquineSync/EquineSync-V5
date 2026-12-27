// Takes the script account's address and password out of any text before it is
// written down, even in the sealed notes. Playwright's own call log repeats a
// fill() value (`fill("…")`), so an error from the sign-in step can carry the
// secret itself; nothing that reads an error may trust it to be clean.
'use strict';

const NAMES = ['WALK_PASSWORD', 'WALK_EMAIL'];

// The forms a value can take in an error: as typed, JSON-quoted, URL-encoded.
function formsOf(value) {
  const forms = new Set([value, JSON.stringify(value).slice(1, -1), encodeURIComponent(value)]);
  return [...forms].filter((form) => form.length >= 4).sort((a, b) => b.length - a.length);
}

function redact(text) {
  let out = String(text);
  for (const name of NAMES) {
    const raw = process.env[name] || '';
    for (const value of new Set([raw, raw.trim()])) {
      if (value.length < 4) continue;
      for (const form of formsOf(value)) out = out.split(form).join(`<${name}>`);
    }
  }
  return out;
}

module.exports = { redact };
