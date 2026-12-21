// Night look, step 1 (docs/brand/night-look-plan.md): a fixed white card or a hex colour in code stays white or that
// colour in every look, so a Night look cannot change it. Each feature area moves its own to look settings
// (bg-equine-surface, the inks and the status colours in tailwind.config.js), and lowers its counts in
// fixedColours.baseline.json in the same change. This test fails a new fixed colour anywhere, and a count the
// baseline still allows after an area has moved off it (so the baseline only ever shrinks).
const fs = require("fs");
const path = require("path");
const BASELINE = require("./fixedColours.baseline.json");
const { colors } = require("../../tailwind.config.js").theme.extend;

const SRC = path.resolve(__dirname, "..");
const sources = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
  const full = path.join(dir, entry.name);
  if (entry.isDirectory()) return sources(full);
  return /\.jsx?$/.test(entry.name) && !/\.test(\.fixture)?\.jsx?$/.test(entry.name) ? [full] : [];
});

// A white card or panel, with or without a fade or a state (hover:bg-white, bg-white/80), and a six-digit hex colour.
// "name" is a class using an equine colour that is not a look setting: ivory and silver (old names for ink and
// inkMuted), card, graphite, navy and so on. They keep one colour in every look, although they read as themed.
const FIXED_NAMES = Object.keys(colors.equine).filter((name) => !colors.equine[name].startsWith("rgb(var(--look-"));
const FIXED = {
  white: /(?<![\w-])bg-white(?![A-Za-z-])/g,
  hex: /#[0-9A-Fa-f]{6}(?![0-9A-Za-z])/g,
  name: new RegExp(`(?<![A-Za-z0-9])[a-z]+(?:-[a-z]+)*-equine-(?:${FIXED_NAMES.join("|")})(?![A-Za-z0-9])`, "g"),
};

const counts = () => Object.fromEntries(sources(SRC).map((full) => {
  const text = fs.readFileSync(full, "utf8");
  const found = Object.fromEntries(Object.entries(FIXED).map(([kind, re]) => [kind, (text.match(re) || []).length])
    .filter(([, n]) => n > 0));
  return [path.relative(SRC, full).split(path.sep).join("/"), found];
}).filter(([, found]) => Object.keys(found).length > 0));

test("the scan finds the app's fixed colours", () => {
  const all = counts();
  expect(Object.keys(all).length).toBeGreaterThan(50);
  expect(all["components/Logo.jsx"]).toBeDefined();
  expect(FIXED_NAMES).toEqual(expect.arrayContaining(["ivory", "silver", "card", "graphite", "navy"]));
  expect(FIXED_NAMES).not.toContain("ink");
  expect("hover:text-equine-ivory border-t-equine-graphite/40 text-equine-ink bg-equine-cardinal".match(FIXED.name))
    .toEqual(["text-equine-ivory", "border-t-equine-graphite"]);
});

test("no file has more fixed white cards, hex colours or fixed colour names than the baseline allows, and none fewer", () => {
  // Fewer is good news: lower that file's count in fixedColours.baseline.json, or remove it once it reaches nothing.
  expect(counts()).toEqual(BASELINE);
});
