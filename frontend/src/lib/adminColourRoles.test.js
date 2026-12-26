// The Admin Portal's colour names are roles a look sets (tailwind.config.js, equinesync). At night graphite turns light
// and frost dark, so a name used for another role's job would put dark words on a dark ground, although it looks right
// in every day look. This test names the right role. It fails only on an increase, as fixedColours.test.js does.
const fs = require("fs");
const path = require("path");
const { colors } = require("../../tailwind.config.js").theme.extend;

const SRC = path.resolve(__dirname, "..");
const sources = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
  const full = path.join(dir, entry.name);
  if (entry.isDirectory()) return sources(full);
  return /\.jsx?$/.test(entry.name) && !/\.test(\.fixture)?\.jsx?$/.test(entry.name) ? [full] : [];
});

const cls = (kinds, names, after = "") => new RegExp(`(?<![A-Za-z0-9-])(?:${kinds})-equinesync-(?:${names})(?![A-Za-z0-9-])${after}`, "g");
const TEXT = "text|placeholder";
const GROUND = "bg|from|via|to";
// What each wrong use should be instead.
const WRONG = {
  "a graphite ground: use action for a button or a chosen option, dark for the menu, a dark page or a drawer's shade":
    cls(GROUND, "graphite", "(?!/(?:5|10)(?!\\d))"),
  "a solid graphite border: use action, to match the button it outlines": cls("border", "graphite", "(?!/)"),
  "frost words: use onAction on action or slate, onDark on dark or darkLift": cls(TEXT, "frost"),
  "words in a ground's colour: use graphite for words, onLilac on solid lilac": cls(TEXT, "action|dark|darkLift"),
  "a ground in a words colour: use frost for the page, action or dark for a dark ground": cls(GROUND, "onAction|onDark|onLilac"),
};
// Pairs in one class list, whichever comes first.
const LISTS = /"[^"\n]*"|'[^'\n]*'|`[^`]*`/g;
const has = (list, kind, names) => new RegExp(`(?<![A-Za-z0-9:-])${kind}-(?:${names})(?![A-Za-z0-9/-])`).test(list);
const WRONG_PAIRS = {
  "graphite words on solid lilac: use onLilac": (list) => has(list, "bg", "equinesync-lilac") && has(list, "text", "equinesync-graphite"),
  "white or the app's onAction on an admin ground: use onAction or onDark from this family":
    (list) => has(list, "text", "(?:white|equine-onAction)") && has(list, "bg", "equinesync-(?:action|slate|dark|darkLift)"),
};

const wrongUses = (text) => Object.fromEntries([
  ...Object.entries(WRONG).map(([why, re]) => [why, (text.match(re) || []).length]),
  ...Object.entries(WRONG_PAIRS).map(([why, wrong]) => [why, (text.match(LISTS) || []).filter(wrong).length]),
].filter(([, n]) => n > 0));

const [GRAPHITE_GROUND, , FROST_WORDS] = Object.keys(WRONG);
// Two files another open change holds. Lower or remove an entry when its file moves to the roles; never add one.
const BASELINE = {
  "pages/admin/AdminAssist.jsx": { [GRAPHITE_GROUND]: 2, [FROST_WORDS]: 2 },
  "pages/admin/AdminLayout.jsx": { [FROST_WORDS]: 2 },
};
const increases = (found, baseline) => Object.entries(found).flatMap(([file, kinds]) => Object.entries(kinds)
  .filter(([why, n]) => n > (baseline[file]?.[why] || 0))
  .map(([why, n]) => `${file} has ${n} (allowed ${baseline[file]?.[why] || 0}) of ${why}`));

test("no file uses an admin colour name for another role's job", () => {
  const files = sources(SRC);
  expect(files.length).toBeGreaterThan(200);
  const found = Object.fromEntries(files.map((full) => [path.relative(SRC, full).split(path.sep).join("/"), wrongUses(fs.readFileSync(full, "utf8"))]));
  expect(increases(found, BASELINE)).toEqual([]);
});

test.each([
  ["bg-equinesync-graphite", GRAPHITE_GROUND], ["hover:bg-equinesync-graphite", GRAPHITE_GROUND], ["bg-equinesync-graphite/60", GRAPHITE_GROUND],
  ["border border-equinesync-graphite", Object.keys(WRONG)[1]],
  ["text-equinesync-frost", FROST_WORDS], ["placeholder-equinesync-frost/55", FROST_WORDS],
  ["text-equinesync-action", Object.keys(WRONG)[3]], ["bg-equinesync-onDark", Object.keys(WRONG)[4]],
  ["text-equinesync-graphite bg-equinesync-lilac", Object.keys(WRONG_PAIRS)[0]],
  // The app's onAction is dark in the day looks, so on an admin button its words would go dark on dark.
  ["bg-equinesync-action text-white", Object.keys(WRONG_PAIRS)[1]], ["bg-equinesync-action text-equine-onAction", Object.keys(WRONG_PAIRS)[1]],
])("it refuses %s and names the right role", (list, why) => {
  expect(increases({ "a.jsx": wrongUses(`className="${list}"`) }, {})).toEqual([`a.jsx has 1 (allowed 0) of ${why}`]);
});

test("it passes each name in its own role, and a lower count than the baseline", () => {
  for (const list of ["text-equinesync-graphite/70 border-equinesync-graphite/15 bg-equinesync-graphite/5 hover:bg-equinesync-frost",
    "bg-equinesync-action text-equinesync-onAction border-equinesync-action", "bg-equinesync-slate text-equinesync-onAction",
    "bg-equinesync-dark/40 text-equinesync-onDark text-equinesync-lilac", "bg-equinesync-lilac text-equinesync-onLilac",
    "bg-equinesync-lilac/40 text-equinesync-graphite"]) {
    expect(wrongUses(`className="${list}"`)).toEqual({});
  }
  expect(increases({ "a.jsx": { [FROST_WORDS]: 1 } }, { "a.jsx": { [FROST_WORDS]: 2 } })).toEqual([]);
});

test("every admin colour is a look setting of its own, never the app's setting of the same name", () => {
  expect(Object.keys(colors.equinesync).sort())
    .toEqual(["action", "dark", "darkLift", "frost", "graphite", "lilac", "onAction", "onDark", "onLilac", "slate"]);
  for (const value of Object.values(colors.equinesync)) expect(value).toMatch(/^rgb\(var\(--look-admin[A-Z][A-Za-z]*, \d+ \d+ \d+\) \/ <alpha-value>\)$/);
});
