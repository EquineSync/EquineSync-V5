// Words people need to read are at least 14px. Reads the source files for smaller sizes written as classes or inline.
const fs = require("fs");
const path = require("path");
const { TOAST_TEXT } = require("./toastText");

const SRC = path.resolve(__dirname, "..");
const MINIMUM = 14;

const sources = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
  const full = path.join(dir, entry.name);
  if (entry.isDirectory()) return sources(full);
  return /\.(jsx?|css|html)$/.test(entry.name) && !/\.test\.jsx?$/.test(entry.name) ? [full] : [];
});
// The admin portal has its own change to come.
const ADMIN = /^pages\/(?:admin\/|AdminBillingDashboard\.jsx$)/;
const PUBLIC = path.resolve(SRC, "../public");
const FILES = [...sources(SRC), ...sources(PUBLIC)]
  .map((full) => ({ name: path.relative(full.startsWith(PUBLIC) ? path.dirname(PUBLIC) : SRC, full).split(path.sep).join("/"), text: fs.readFileSync(full, "utf8") }))
  .filter(({ name }) => !ADMIN.test(name));

// A count in a small round badge, one in each file, is 12px.
const BADGES = { "components/NotificationsBell.jsx": ["text-[12px]"], "components/Sidebar.jsx": ["text-[12px]"] };

const UNIT = { px: 1, rem: 16, em: 16, pt: 4 / 3 };
const pixels = (number, unit) => parseFloat(number) * UNIT[unit || "px"];

const small = (text) => [
  ...(text.match(/<(?:small|sub|sup)(?![\w-])/g) || []),
  ...(text.match(/(?<![\w-])text-xs(?![\w-])/g) || []),
  ...[...text.matchAll(/(?<![\w-])text-\[(?:length:)?([\d.]+)(px|rem|em|pt)\]/g)]
    .filter(([, n, unit]) => pixels(n, unit) < MINIMUM).map(([found]) => found),
  ...[...text.matchAll(/(?:fontSize|font-size)["']?\s*[:=]\s*\{?["']?([\d.]+)(px|rem|em|pt)?/g)]
    .filter(([, n, unit]) => pixels(n, unit) < MINIMUM).map(([found]) => found),
];

test("the scan reads the app's files and knows a small size when it sees one", () => {
  expect(FILES.length).toBeGreaterThan(200);
  expect(small('a text-xs b text-[11px] c text-[0.8rem] d fontSize: 12 e fontSize="13" f font-size: 10px g <small>')).toHaveLength(7);
  expect(small("a text-sm b text-[14px] c text-[15px] d fontSize: 14 e font-size: 1rem")).toEqual([]);
});

test("nothing outside the admin portal is under 14px, except the two count badges", () => {
  const found = Object.fromEntries(FILES.map(({ name, text }) => [name, small(text)]).filter(([, list]) => list.length));
  expect(found).toEqual(BADGES);
});

test("pop-up messages and their buttons are set to 14px, over the library's smaller sizes", () => {
  expect(TOAST_TEXT).toEqual({ style: { fontSize: "14px" }, actionButtonStyle: { fontSize: "14px" }, cancelButtonStyle: { fontSize: "14px" } });
  expect(fs.readFileSync(path.join(SRC, "App.js"), "utf8")).toContain("toastOptions={TOAST_TEXT}");
});
