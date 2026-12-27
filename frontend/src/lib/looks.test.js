// Each look in index.css sets every colour the theme lets a look change, the server takes the same three names, and the
// words and controls in each look can be read. Reads the source files, as textColours.test.js does.
import fs from "fs";
import path from "path";
import { DEFAULT_LOOK, LOOKS, applyLook, clearLook, lookFor } from "./looks";

const { colors } = require("../../tailwind.config.js").theme.extend;
const css = fs.readFileSync(path.resolve(__dirname, "../index.css"), "utf8");

const blocks = Object.fromEntries([...css.matchAll(/html\[data-look="([a-z-]+)"\] \{([^}]*)\}/g)]
  .map(([, id, body]) => [id, Object.fromEntries([...body.matchAll(/--look-([A-Za-z]+): (\d+) (\d+) (\d+);/g)]
    .map(([, name, ...channels]) => [name, channels.map(Number)]))]));
const settings = (palette) => Object.values(palette).map((value) => value.match(/^rgb\(var\(--look-([A-Za-z]+),/)?.[1]).filter(Boolean);
const ADMIN = settings(colors.equinesync);
const themed = [...settings(colors.equine), ...ADMIN];
// A colour as its three channels: from "#RRGGBB", or from a look setting's fallback ("rgb(var(--look-ink, 42 42 50) / ...").
const hex = (value) => (value.startsWith("#")
  ? [1, 3, 5].map((i) => parseInt(value.slice(i, i + 2), 16))
  : value.match(/, (\d+) (\d+) (\d+)\)/).slice(1).map(Number));

const luminance = (c) => c.map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };

const WHITE = [255, 255, 255];
const INK = hex(colors.equine.ink);
const MUTED = hex(colors.equine.inkMuted);
const NAVY = hex(colors.equine.navy);
const TAGLINE = hex(fs.readFileSync(path.resolve(__dirname, "../components/Logo.jsx"), "utf8").match(/circuits \? "(#\w{6})"/)[1]);

test("the stylesheet has exactly the looks a person can choose, and the server takes the same ones", () => {
  const ids = LOOKS.map((look) => look.id).sort();
  expect(Object.keys(blocks).sort()).toEqual(ids);
  expect(ids).toContain(DEFAULT_LOOK);
  const route = fs.readFileSync(path.resolve(__dirname, "../../../backend/routes/account.py"), "utf8");
  const accepted = route.match(/look: Literal\[([^\]]+)\]/)[1];
  expect(accepted.split(",").map((s) => s.trim().replace(/"/g, ""))).toEqual(ids);
});

test.each(LOOKS.map((look) => look.id))("%s sets every colour the theme lets a look change", (id) => {
  expect(themed.length).toBeGreaterThan(20);
  expect(Object.keys(blocks[id]).sort()).toEqual([...themed].sort());
});

test.each(LOOKS.map((look) => look.id))("%s: words read at 4.5:1 and on/off controls differ by 3:1", (id) => {
  const c = blocks[id];
  const words = {
    "button": [c.onAction, c.action], "button under the pointer": [c.onAction, c.actionHover],
    "white on a chosen item": [WHITE, c.chosen],
    "link on white": [c.deepIce, WHITE], "link on the page": [c.deepIce, c.black], "link on a soft panel": [c.deepIce, c.soft],
    "ink on the page": [INK, c.black], "ink on a soft panel": [INK, c.soft], "ink in the menu": [INK, c.menu],
    "ink on an open section": [INK, c.menuActive], "navy on the current page": [NAVY, c.menuActive], "tagline in the menu": [TAGLINE, c.menu], "navy on a pale badge": [NAVY, c.lavender],
    "grey on the page": [MUTED, c.black], "grey on a soft panel": [MUTED, c.soft], "grey on white": [MUTED, WHITE],
    "grey on the open menu profile": [MUTED, c.menuPanel],
  };
  const faint = Object.entries(words).filter(([, pair]) => contrast(...pair) < 4.5).map(([name, pair]) => `${name} ${contrast(...pair).toFixed(2)}`);
  expect(faint).toEqual([]);
  for (const ground of [WHITE, c.black, c.soft, c.menuActive]) expect(contrast(c.chosen, ground)).toBeGreaterThanOrEqual(3);
});

test("a chosen tab, switch or option is never drawn as the main button, which is as pale as the others in a look", () => {
  const read = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return read(full);
    return /\.jsx$/.test(entry.name) && !/\.test\.jsx$/.test(entry.name) ? [[entry.name, fs.readFileSync(full, "utf8")]] : [];
  });
  // One button's opening tag: from its name to the next tag, so an arrow function's ">" does not end it early.
  const buttons = read(path.resolve(__dirname, "..")).flatMap(([name, text]) => (text.match(/<button\b[^<]*/g) || []).map((tag) => [name, tag]));
  const chosen = buttons.filter(([, tag]) => /aria-(?:selected|pressed|checked|current)=/.test(tag));
  expect(chosen.length).toBeGreaterThan(10);
  expect(chosen.filter(([, tag]) => tag.includes("btn-primary")).map(([name]) => name)).toEqual([]);
});

test("each choice in Settings shows its own two colours, under a class name the build can find", () => {
  const source = fs.readFileSync(path.resolve(__dirname, "./looks.js"), "utf8");
  for (const { id, swatch } of LOOKS) {
    expect(source).toContain(`"${swatch}"`);
    const shown = css.match(new RegExp(`\\.${swatch} \\{ background: linear-gradient\\(135deg, (#\\w{6}) 50%, (#\\w{6}) 50%\\)`));
    expect([hex(shown[1]), hex(shown[2])]).toEqual([blocks[id].action, blocks[id].chosen]);
  }
});

test("without a look the colours are the ones the public site has always had", () => {
  expect(colors.equine.black).toBe("rgb(var(--look-black, 247 245 250) / <alpha-value>)");
  expect(colors.equine.lilac).toBe("rgb(var(--look-lilac, 184 174 207) / <alpha-value>)");
  expect(colors.equine.action).toBe("rgb(var(--look-action, 46 52 72) / <alpha-value>)");
  // Night look step 1: cards, inks and status colours are look settings, at today's colours.
  expect(colors.equine.surface).toBe("rgb(var(--look-surface, 255 255 255) / <alpha-value>)");
  expect(hex(colors.equine.ink)).toEqual([42, 42, 50]);
  expect(hex(colors.equine.inkMuted)).toEqual([102, 102, 116]);
  expect(colors.equine.card).toBe("rgb(var(--look-card, 253 251 255) / <alpha-value>)");
  expect(colors.equine.graphite).toBe("rgb(var(--look-graphite, 184 189 201) / <alpha-value>)");
  expect(colors.equine.navy).toBe("rgb(var(--look-navy, 46 52 72) / <alpha-value>)");
});

test("every day look sets cards, inks, borders, navy and status colours to the same day colours (Night look, step 1)", () => {
  const day = { surface: [255, 255, 255], ink: [42, 42, 50], inkMuted: [102, 102, 116], sage: [122, 160, 138], amber: [181, 137, 74], clay: [139, 94, 107],
    card: [253, 251, 255], graphite: [184, 189, 201], navy: [46, 52, 72] };
  for (const id of LOOKS.map((look) => look.id)) {
    for (const [name, channels] of Object.entries(day)) expect([id, name, blocks[id][name]]).toEqual([id, name, channels]);
  }
});

test("every day look sets the Admin Portal's roles to the colours the portal has with no look (Night look, step 1)", () => {
  const today = Object.fromEntries(Object.values(colors.equinesync).map((value) => [value.match(/--look-([A-Za-z]+)/)[1], hex(value)]));
  expect(today).toEqual({ adminGraphite: [35, 39, 52], adminSlate: [46, 52, 72], adminFrost: [247, 248, 250], adminLilac: [184, 174, 207],
    adminAction: [35, 39, 52], adminOnAction: [247, 248, 250], adminDark: [35, 39, 52], adminDarkLift: [46, 52, 72],
    adminOnDark: [247, 248, 250], adminOnLilac: [35, 39, 52] });
  for (const id of LOOKS.map((look) => look.id)) {
    expect([id, Object.fromEntries(ADMIN.map((name) => [name, blocks[id][name]]))]).toEqual([id, today]);
  }
});

test("an account with no choice, or one this version does not know, gets the starting look", () => {
  expect([null, {}, { app_look: "sage" }, { app_look: "toString" }].map(lookFor)).toEqual(Array(4).fill("lilac"));
  expect(lookFor({ app_look: "lilac" })).toBe("lilac");
});

test("the look goes on the page itself and comes off again", () => {
  applyLook("lagoon");
  expect(document.documentElement).toHaveAttribute("data-look", "lagoon");
  clearLook();
  expect(document.documentElement).not.toHaveAttribute("data-look");
});
