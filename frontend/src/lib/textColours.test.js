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
// These files put pale words on a dark ground (the sidebar, dark banners, a code block, the role pages).
const DARK_GROUND = new Set([
  "components/AppShell.jsx", "components/BarnSwitcher.jsx", "components/ProfileMenu.jsx", "components/RiderBirthdatePrompt.jsx",
  "components/Sidebar.jsx", "components/landing/RoleShowcase.jsx", "pages/AiAutomation.jsx", "pages/RolePage.jsx",
]);
const CLASS_COLOUR = /(?:text|bg|border|ring|divide|outline|fill|stroke|from|via|to|placeholder|accent|border-[trblxy])-(equine|equinesync|brand)-([A-Za-z][A-Za-z0-9]*)/g;
// Borders still naming a colour that was never added; they fall back to the default border. Remove when they are fixed.
const KNOWN_MISSING = new Set(["equine-cloud"]);

const uses = (pattern, files = FILES) => files.flatMap(({ name, text }) => (text.match(pattern) || []).map((found) => `${name}: ${found.slice(-90)}`));

test("the scan reads the app's own files and the theme's colours", () => {
  expect(FILES.length).toBeGreaterThan(200);
  expect(colors.equine.ink).toBe("#2A2A32");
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
