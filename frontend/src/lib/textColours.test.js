// The app's cards are light, so words in the pale palette colours cannot be read on them, and a class whose colour name
// the theme does not have draws nothing (an error can lose its colour without anyone noticing). Reads the source files.
const fs = require("fs");
const path = require("path");
const { colors } = require("../../tailwind.config.js").theme.extend;

const SRC = path.resolve(__dirname, "..");

const sources = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
  const full = path.join(dir, entry.name);
  if (entry.isDirectory()) return sources(full);
  return /\.jsx?$/.test(entry.name) && !/\.test\.jsx?$/.test(entry.name) ? [full] : [];
});
const FILES = sources(SRC).map((full) => ({ name: path.relative(SRC, full).split(path.sep).join("/"), text: fs.readFileSync(full, "utf8") }));

// Never for text or icons, on any ground in the app.
const RULED_OUT = /text-equine-(?:platinum|inkSoft|amber)(?![A-Za-z])/g;
// Pale colours on an element that holds words. An icon component may still use one as decoration.
const PALE_WORDS = /<(?:Link|NavLink|a|button|span|div|p|h[1-6]|dt|dd|label|strong|em|td|th|li|pre|aside)\b[^<]*?text-equine-(?:lilac|lavender|lavenderSoft|lavenderDeep|icy|icyLight|ice|sage|glacier)(?![A-Za-z])/g;
// These files put pale words on a dark ground (the barn switcher, which no screen draws). The role pages left this
// list on 20 Dec 2026, when they took the public site's lilac look.
const DARK_GROUND = new Set([
  "components/BarnSwitcher.jsx",
]);
const CLASS_COLOUR = /(?:text|bg|border|ring|divide|outline|fill|stroke|from|via|to|placeholder|accent|border-[trblxy])-(equine|equinesync|brand)-([A-Za-z][A-Za-z0-9]*)/g;
// Borders still naming a colour that was never added; they fall back to the default border. Remove when they are fixed.
const KNOWN_MISSING = new Set(["equine-cloud"]);

const uses = (pattern, files = FILES) => files.flatMap(({ name, text }) => (text.match(pattern) || []).map((found) => `${name}: ${found.slice(-90)}`));

test("the scan reads the app's own files and the theme's colours", () => {
  expect(FILES.length).toBeGreaterThan(200);
  expect(colors.equine.ink).toBe("rgb(var(--look-ink, 42 42 50) / <alpha-value>)"); // #2A2A32, a look setting since Night step 1
});

test("platinum, inkSoft and amber are never a text or icon colour", () => {
  expect(uses(RULED_OUT)).toEqual([]);
});

test("words are not in a pale colour, outside the files with a dark ground", () => {
  expect(uses(PALE_WORDS, FILES.filter(({ name }) => !DARK_GROUND.has(name)))).toEqual([]);
});

test("every equine, equinesync and brand class names a colour the theme has", () => {
  const missing = FILES.flatMap(({ name, text }) => [...text.matchAll(CLASS_COLOUR)]
    .map(([, family, colour]) => [family, colour])
    .filter(([family, colour]) => !(colour in colors[family]) && !KNOWN_MISSING.has(`${family}-${colour}`))
    .map(([family, colour]) => `${name}: ${family}-${colour}`));
  expect(missing).toEqual([]);
});

// The Admin Portal writes its words in Midnight Graphite on white cards and Frost White pages, faded for second
// lines. At 70% graphite reads at 5.4:1 on Frost White; at 60% it is 4.0:1, under the 4.5:1 that text needs.
const FADED_GRAPHITE = /(?<![\w-])(?:[a-z-]+:)*!?text-equinesync-graphite\/(\d+)(?![\w])/g;

test("Admin Portal words in a faded graphite are at least 70%", () => {
  const faint = FILES.flatMap(({ name, text }) => [...text.matchAll(FADED_GRAPHITE)]
    .filter(([, step]) => Number(step) < 70).map(([found]) => `${name}: ${found}`));
  expect(faint).toEqual([]);
  expect("text-equinesync-graphite/55 hover:text-equinesync-graphite/40".match(FADED_GRAPHITE)).toHaveLength(2);
});
