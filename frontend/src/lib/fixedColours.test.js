// Night look, step 1 (docs/brand/night-look-plan.md): a fixed white card or a hex colour in code stays white or that
// colour in every look, so a Night look cannot change it. Each feature area moves its own to look settings
// (bg-equine-surface, the inks and the status colours in tailwind.config.js), and lowers its counts in
// fixedColours.baseline.json in the same change. This test fails only on an increase: a fixed colour in a file the
// baseline doesn't list, or more of a kind than it allows. Fewer, or a deleted file, passes.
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
// inkMuted), field, cream, slate and so on. They keep one colour in every look, although they read as themed.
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
  // Count the files it reads, not the files with a fixed colour: that second number falls with each area moved.
  expect(sources(SRC).length).toBeGreaterThan(500);
  const all = counts();
  expect(all["components/Logo.jsx"]).toBeDefined();
  expect(FIXED_NAMES).toEqual(expect.arrayContaining(["ivory", "silver", "field", "cream"]));
  for (const name of ["ink", "card", "graphite", "navy"]) expect(FIXED_NAMES).not.toContain(name);
  expect("bg-white hover:bg-white/80 bg-whitesmoke".match(FIXED.white)).toEqual(["bg-white", "bg-white"]);
  expect("hover:text-equine-ivory border-t-equine-silver/40 text-equine-ink bg-equine-navy bg-equine-fielder".match(FIXED.name))
    .toEqual(["text-equine-ivory", "border-t-equine-silver"]);
});

// Each count above what the baseline allows, as "file kind: found (allowed n)".
const increases = (found, baseline) => Object.entries(found).flatMap(([file, kinds]) => Object.entries(kinds)
  .filter(([kind, n]) => n > (baseline[file]?.[kind] || 0))
  .map(([kind, n]) => `${file} ${kind}: ${n} (allowed ${baseline[file]?.[kind] || 0})`));

test("no file has more fixed white cards, hex colours or fixed colour names than the baseline allows", () => {
  // Use the look setting instead: bg-equine-surface for bg-white, text-equine-ink for ivory, -inkMuted for silver.
  expect(increases(counts(), BASELINE)).toEqual([]);
});

test("only an increase fails: a lower count, a kind that reached nothing and a deleted file all pass", () => {
  const baseline = { "a.jsx": { white: 2, name: 3 }, "gone.jsx": { hex: 1 } };
  expect(increases({ "a.jsx": { white: 2, name: 3 }, "gone.jsx": { hex: 1 } }, baseline)).toEqual([]);
  expect(increases({ "a.jsx": { white: 1 } }, baseline)).toEqual([]);
  expect(increases({ "a.jsx": { white: 3, hex: 1 }, "new.jsx": { name: 1 } }, baseline))
    .toEqual(["a.jsx white: 3 (allowed 2)", "a.jsx hex: 1 (allowed 0)", "new.jsx name: 1 (allowed 0)"]);
});

// index.css gives a form field its 3:1 outline by matching the light border class it was given, by name. A border moved
// from silver to inkMuted has the same colour but a new name, so without its own entry the field's outline goes faint.
test("a form field keeps its outline when its border moves from silver to inkMuted", () => {
  const css = fs.readFileSync(path.join(SRC, "index.css"), "utf8");
  const rule = css.match(/:is\(input, select, textarea\):is\(([^)]*)\)\s*\{\s*border-color: var\(--field-border\)/)[1];
  const steps = (name) => [...rule.matchAll(new RegExp(`\\.border-equine-${name}(?:\\\\/(\\d+))?(?![\\w\\\\])`, "g"))].map(([, step]) => step);
  expect(steps("silver")).toEqual(["10", "15", "20"]);
  expect(steps("inkMuted")).toEqual(steps("silver"));
});
