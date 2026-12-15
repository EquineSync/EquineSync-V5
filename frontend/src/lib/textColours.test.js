// Text and icon colours that are too faint to read on the app's light cards, and colour names the Tailwind theme does
// not have (a class with one draws nothing, so an error can lose its colour without anyone noticing).
const fs = require("fs");
const path = require("path");

const SRC = path.resolve(__dirname, "..");
const FAINT = /text-equine-(?:platinum|inkSoft|amber)(?![A-Za-z])/g;
const UNKNOWN = /(?:equine-(?:lilacDeep|critical|silverBlue)|equinesync-rose)(?![A-Za-z])/g;

const sources = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
  const full = path.join(dir, entry.name);
  if (entry.isDirectory()) return sources(full);
  return /\.jsx?$/.test(entry.name) && !/\.test\.jsx?$/.test(entry.name) ? [full] : [];
});

const uses = (pattern) => sources(SRC).flatMap((file) =>
  (fs.readFileSync(file, "utf8").match(pattern) || []).map((found) => `${path.relative(SRC, file)}: ${found}`));

test("the scan reads the app's own files", () => {
  expect(sources(SRC).length).toBeGreaterThan(200);
});

test("no text or icon uses a colour that is too faint on a light card", () => {
  expect(uses(FAINT)).toEqual([]);
});

test("no class uses a colour name the theme does not have", () => {
  expect(uses(UNKNOWN)).toEqual([]);
});
