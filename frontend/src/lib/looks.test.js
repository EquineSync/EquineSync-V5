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
const themed = Object.entries(colors.equine).filter(([, value]) => value.startsWith("rgb(var(--look-")).map(([name]) => name);
const hex = (value) => [1, 3, 5].map((i) => parseInt(value.slice(i, i + 2), 16));

const luminance = (c) => c.map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };

const WHITE = [255, 255, 255];
const INK = hex(colors.equine.ink);
const MUTED = hex(colors.equine.inkMuted);
const NAVY = hex(colors.equine.navy);

test("the stylesheet has exactly the looks a person can choose, and the server takes the same ones", () => {
  const ids = LOOKS.map((look) => look.id);
  expect(Object.keys(blocks)).toEqual(ids);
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
    "ink on an open section": [INK, c.menuActive], "navy on the current page": [NAVY, c.menuActive], "navy on a pale badge": [NAVY, c.lavender],
    "grey on the page": [MUTED, c.black], "grey on a soft panel": [MUTED, c.soft], "grey on white": [MUTED, WHITE],
    "grey on the open menu profile": [MUTED, c.menuPanel],
  };
  const faint = Object.entries(words).filter(([, pair]) => contrast(...pair) < 4.5).map(([name, pair]) => `${name} ${contrast(...pair).toFixed(2)}`);
  expect(faint).toEqual([]);
  for (const ground of [WHITE, c.black, c.soft, c.menuActive]) expect(contrast(c.chosen, ground)).toBeGreaterThanOrEqual(3);
});

test("without a look the colours are the ones the public site has always had", () => {
  expect(colors.equine.black).toBe("rgb(var(--look-black, 247 245 250) / <alpha-value>)");
  expect(colors.equine.lilac).toBe("rgb(var(--look-lilac, 184 174 207) / <alpha-value>)");
  expect(colors.equine.action).toBe("rgb(var(--look-action, 46 52 72) / <alpha-value>)");
});

test("an account with no choice, or one this version does not know, gets the starting look", () => {
  expect([null, {}, { app_look: "sage" }, { app_look: "toString" }].map(lookFor)).toEqual(Array(4).fill("blue-grey"));
  expect(lookFor({ app_look: "lilac" })).toBe("lilac");
});

test("the look goes on the page itself and comes off again", () => {
  applyLook("lagoon");
  expect(document.documentElement).toHaveAttribute("data-look", "lagoon");
  clearLook();
  expect(document.documentElement).not.toHaveAttribute("data-look");
});
