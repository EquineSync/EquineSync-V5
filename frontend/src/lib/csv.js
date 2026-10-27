// One CSV cell, quoted. A value that a spreadsheet would read as a formula
// (leading =, +, -, @, tab or carriage return) is prefixed with an apostrophe
// so it opens as text (FF-37-R010). Numbers, and strings that are plain signed
// decimals, are written as they are.
const FORMULA_START = /^[=+\-@\t\r]/;
// A plain signed decimal such as "-50.00" (amounts arrive as strings) is a
// number, not a formula, and must stay importable as one.
const PLAIN_NUMBER = /^[+-]?\d+(\.\d+)?$/;

export const csvCell = (value) => {
  if (typeof value === "number" && Number.isFinite(value)) return `"${value}"`;
  const text = String(value ?? "");
  const safe = FORMULA_START.test(text) && !PLAIN_NUMBER.test(text) ? `'${text}` : text;
  return `"${safe.replace(/"/g, '""')}"`;
};
