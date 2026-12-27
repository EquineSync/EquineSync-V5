// designReference.json is the app's one design reference (FF-47-R009): its colour names, the three looks, the type rules
// and the font files. The app doesn't read it. This test reads the files the app does use and fails when the two differ
// either way: a value that changed, one the reference doesn't have, or one the app no longer has. An approved change
// edits both in the same pull request. looks.test.js checks that each look can be read; this one, that nothing moved.
import crypto from "crypto";
import fs from "fs";
import path from "path";
import { parse } from "postcss";
import reference from "./designReference.json";
import { DEFAULT_LOOK, LOOKS } from "./looks";

const { theme } = require("../../tailwind.config.js");
const SRC = path.resolve(__dirname, "..");
const PUBLIC = path.resolve(SRC, "../public");
const FONTS = path.join(PUBLIC, "fonts/typography");
const read = (...file) => fs.readFileSync(path.join(...file), "utf8");
const flat = (text) => text.replace(/\s+/g, " ").trim();

// "42 42 50" as "#2A2A32". Anything else stays as written.
const hex = (value) => (/^\d+ \d+ \d+$/.test(value)
  ? `#${value.split(" ").map((n) => Number(n).toString(16).padStart(2, "0")).join("").toUpperCase()}` : value);

const TYPE = /^(font(-.+)?|line-height|letter-spacing|text-transform)$/;
const TYPE_CLASS = /^(es-|font-|leading-|tracking-|text-(xs|sm|base|lg|\d?xl)$)/;
const TYPE_THEME = ["fontFamily", "fontSize", "fontWeight", "letterSpacing", "lineHeight"];

// Where a line of CSS applies: its selector, after any @media or @container around it.
const where = (node) => {
  const around = [];
  for (let at = node.parent; at.type !== "root"; at = at.parent) {
    if (at.name !== "layer") around.unshift(flat(at.selector || `@${at.name} ${at.params}`));
  }
  return around.join(" ");
};
// Every variable and every type rule in a stylesheet, by where it applies. The same one set twice in the same place is
// refused: only one of the two is what the app draws.
const readCss = (text) => {
  const css = parse(text);
  const found = { variables: {}, rules: {} };
  const hold = (kind, node, name, value) => {
    const place = found[kind][where(node)] ||= {};
    if (name in place) throw new Error(`${name} is set twice in ${where(node)}`);
    place[name] = value;
  };
  css.walk((node) => {
    if (node.type === "decl") {
      const kind = (node.prop.startsWith("--") && "variables") || (TYPE.test(node.prop) && "rules");
      if (kind) hold(kind, node, node.prop, flat(node.value) + (node.important ? " !important" : ""));
    } else if (node.type === "atrule" && node.name === "apply") {
      const classes = node.params.split(/\s+/).filter((name) => TYPE_CLASS.test(name));
      if (classes.length) hold("rules", node, "@apply", classes.join(" "));
    }
  });
  return found;
};

const LOOK_BLOCK = /^html\[data-look="([a-z-]+)"\]$/;
const css = readCss(read(SRC, "index.css"));
const split = (inLook) => Object.entries(css.variables).filter(([place]) => LOOK_BLOCK.test(place) === inLook);

// A colour name a look can change is a var() with the usual colour behind it: { hex, look }, look being the variable.
const colour = (value) => {
  if (typeof value === "object") return Object.fromEntries(Object.entries(value).map(([name, inner]) => [name, colour(inner)]));
  const [, look, channels] = value.match(/^rgb\(var\((--look-[A-Za-z]+), (\d+ \d+ \d+)\) \/ <alpha-value>\)$/) || [];
  return look ? { hex: hex(channels), look } : value;
};

// The same places in the same order: of two rules that both apply, the app draws the later one.
const expectPlaces = (app, held) => {
  expect(app).toStrictEqual(held);
  expect(Object.keys(app)).toEqual(Object.keys(held));
};

test("the colour names a screen can use are the reference's", () => {
  expect(Object.keys(theme)).toEqual(["extend"]); // a theme.colors beside it would replace Tailwind's own colours
  expect(colour(theme.extend.colors)).toStrictEqual(reference.colours);
});

test("every variable in the stylesheet is the reference's", () => {
  expectPlaces(Object.fromEntries(split(false)), reference.variables);
});

test("the looks a person can choose, the one they start with and each one's colours are the reference's", () => {
  const colours = Object.fromEntries(split(true).map(([place, set]) => [
    place.match(LOOK_BLOCK)[1], Object.fromEntries(Object.entries(set).map(([name, value]) => [name, hex(value)])),
  ]));
  expect({ start: DEFAULT_LOOK, choices: LOOKS, colours }).toStrictEqual(reference.looks);
});

test("the type rules are the reference's", () => {
  const families = Object.fromEntries(TYPE_THEME.filter((name) => name in theme.extend).map((name) => [name, theme.extend[name]]));
  expect(families).toStrictEqual(reference.typography.theme);
  expectPlaces(css.rules, reference.typography.rules);
});

test("the font files are the reference's, byte for byte, and load from one stylesheet", () => {
  const faces = [];
  parse(read(FONTS, "font-faces.css")).walkAtRules("font-face", (rule) => {
    faces.push(Object.fromEntries(rule.nodes.map((decl) => [decl.prop, decl.value])));
  });
  const files = Object.fromEntries(fs.readdirSync(FONTS).filter((name) => !/\.(css|json|md|txt)$/.test(name)).sort()
    .map((name) => [name, crypto.createHash("sha256").update(fs.readFileSync(path.join(FONTS, name))).digest("hex")]));
  const stylesheets = [...read(PUBLIC, "index.html").matchAll(/<link[^>]*rel="stylesheet"[^>]*>/g)].map(([link]) => link.match(/href="([^"]+)"/)[1]);
  expect({ stylesheets, faces, files }).toStrictEqual(reference.fonts);
});

test("no other stylesheet sets a variable or a font", () => {
  const sheets = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return sheets(full);
    return entry.name.endsWith(".css") && full !== path.join(SRC, "index.css") ? [full] : [];
  });
  const others = sheets(SRC);
  expect(others.length).toBeGreaterThan(0);
  expect(others.flatMap((full) => {
    const { variables, rules } = readCss(read(full));
    const fonts = Object.entries(rules).filter(([, set]) => Object.keys(set).some((name) => /^(font|@)/.test(name)));
    return [...Object.keys(variables), ...fonts.map(([place]) => place)].map((place) => `${path.relative(SRC, full)}: ${place}`);
  })).toEqual([]);
});

test("a value set again further down is seen, in a media query or outside one", () => {
  const base = ":root { --ink: #111111; } .title { font-size: 1rem; }";
  expect(readCss(`${base} @media print { :root { --ink: #222222; } }`).variables)
    .toEqual({ ":root": { "--ink": "#111111" }, "@media print :root": { "--ink": "#222222" } });
  expect(() => readCss(`${base} :root { --ink: #222222; }`)).toThrow("--ink is set twice in :root");
  expect(() => readCss(`${base} .title { font-size: 2rem; }`)).toThrow("font-size is set twice in .title");
});
