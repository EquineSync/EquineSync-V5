// One CSV cell, quoted. A value that a spreadsheet would read as a formula
// (leading =, +, -, @, tab or carriage return) is prefixed with an apostrophe
// so it opens as text (FF-37-R010). Numbers are written as they are.
const FORMULA_START = /^[=+\-@\t\r]/;

export const csvCell = (value) => {
  if (typeof value === "number" && Number.isFinite(value)) return `"${value}"`;
  const text = String(value ?? "");
  const safe = FORMULA_START.test(text) ? `'${text}` : text;
  return `"${safe.replace(/"/g, '""')}"`;
};
