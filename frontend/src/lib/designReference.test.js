// designReference.json is one reference for what the app draws (FF-47-R009): its colour names, the three looks, the type
// rules and the font files. The app doesn't read it. This test reads the files the app does use and fails when the two
// differ either way: a value that changed, one the reference doesn't have, or one the app no longer has. An approved
// change edits both in the same pull request. looks.test.js checks that each look can be read; this one, that nothing moved.
import crypto from "crypto";
import fs from "fs";
import path from "path";
import { parse } from "postcss";
import reference from "./designReference.json";
import { DEFAULT_LOOK, LOOKS } from "./looks";

const config = require("../../tailwind.config.js");
const { theme } = config;
const SRC = path.resolve(__dirname, "..");
const PUBLIC = path.resolve(SRC, "../public");
const FONTS = path.join(PUBLIC, "fonts/typography");
const read = (...file) => fs.readFileSync(path.join(...file), "utf8");
const page = new DOMParser().parseFromString(read(PUBLIC, "index.html"), "text/html");
const flat = (text) => text.replace(/\s+/g, " ").trim();
const under = (dir, wanted) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
  const full = path.join(dir, entry.name);
  if (entry.isDirectory()) return under(full, wanted);
  return wanted.test(entry.name) ? [full] : [];
});

// A look's colour is written as channels, "42 42 50", so that a class can fade it. The reference shows it as "#2A2A32".
const hex = (channels) => (/^\d+ \d+ \d+$/.test(channels)
  ? `#${channels.split(" ").map((n) => Number(n).toString(16).padStart(2, "0")).join("").toUpperCase()}`
  : `not three channels: ${channels}`);

const TYPE = /^(font(-.+)?|line-height|letter-spacing|text-transform|all)$/i; // "all" resets every one of them
const TYPE_THEME = ["fontFamily", "fontSize", "fontWeight", "letterSpacing", "lineHeight"];
// A class in an @apply line that sets type, once what comes before it (a screen size, a state, a "!") is off: one of
// Tailwind's, or one of the stylesheet's own that carries a type rule. (Tailwind reads this file for class names
// too; the brackets near its end make sure it finds none there to add to the app's CSS.)
const setsType = (name) => /^((es|label|btn|pill|status|font|leading|-?tracking)(-|$)|text-(xs|sm|base|lg|\d?xl)(\/|$)|(text-)?\[)|(case|italic|nums|fractions|slashed-zer[o]|ordina[l]|capitalize)$/
  .test(name.split(/:(?![^[]*\])/).pop().replace(/^!/, ""));

// Where a line of CSS applies: its selector, after the @layer, @media or @container around it.
const where = (node) => {
  const around = [];
  for (let at = node.parent; at.type !== "root"; at = at.parent) around.unshift(flat(at.selector || `@${at.name} ${at.params}`));
  return around.join(" ");
};
const drawn = (line) => flat(line.value) + (line.important ? " !important" : "");
// Every variable and every type rule in a stylesheet, by where it applies. The same one set twice in the same place
// says so, which the reference never does: only one of the two is what the app draws. So does one in a second block for
// a place further down, past another place: it's drawn over that one.
const readCss = (text) => {
  const found = { variables: {}, rules: {} };
  const hold = (kind, node, name, text) => {
    const at = where(node);
    const before = Object.keys(found[kind]).pop();
    const value = at in found[kind] && at !== before ? `${text}, in a second block after ${before}` : text;
    const place = found[kind][at] ||= {};
    place[name] = name in place ? `set twice: ${place[name]}, then ${value}` : value;
  };
  parse(text).walk((node) => {
    if (node.type === "decl") {
      const kind = (node.prop.startsWith("--") && "variables") || (TYPE.test(node.prop) && "rules");
      if (kind) hold(kind, node, node.prop, drawn(node));
    } else if (/^(import|config)$/.test(node.name)) { // another stylesheet, or other settings for this one
      hold("rules", node, `@${node.name}`, node.params);
    } else if (node.name === "apply") {
      const classes = node.params.split(/\s+/).filter(setsType).join(" ");
      if (classes) hold("rules", node, "@apply", classes + (/!important$/.test(node.params) ? " !important" : ""));
    }
  });
  return found;
};

const LOOK_BLOCK = /^@layer base html\[data-look="([a-z-]+)"\]$/;
const css = readCss(read(SRC, "index.css"));
const split = (inLook) => Object.entries(css.variables).filter(([place]) => LOOK_BLOCK.test(place) === inLook);

// A colour name a look can change is a var() with the usual colour behind it: { hex, look }, look being the variable.
const colour = (value) => {
  if (typeof value === "object") return Object.fromEntries(Object.entries(value).map(([name, inner]) => [name, colour(inner)]));
  const [, look, channels] = value.match(/^rgb\(var\((--look-[A-Za-z]+), (\d+ \d+ \d+)\) \/ <alpha-value>\)$/) || [];
  return look ? { hex: hex(channels), look } : value;
};

// The same places in the same order: of two rules that apply equally, the app draws the later one. So too for the type lines
// inside one rule; its variables each have their own name, so their order draws nothing.
const order = (places) => Object.entries(places).map(([place, set]) => [place, Object.keys(set).filter((name) => !name.startsWith("--"))]);
const expectPlaces = (app, held) => {
  expect(app).toStrictEqual(held);
  expect(order(app)).toEqual(order(held));
};

test("Tailwind's layers, in order, and its plugins are the reference's", () => {
  const top = parse(read(SRC, "index.css")).nodes.filter((node) => node.type !== "comment");
  const layers = top.filter((node) => node.name === "tailwind");
  expect(layers.map((node) => node.params)).toEqual(reference.tailwind.layers);
  expect(layers.map((node) => top.indexOf(node))).toEqual(layers.map((_, i) => i)); // before every rule of the app's own
  expect(config.plugins.map((plugin) => reference.tailwind.plugins.find((name) => require(name) === plugin) || "not in the reference"))
    .toEqual(reference.tailwind.plugins);
  expect(Object.keys(config).sort()).toEqual(["content", "darkMode", "plugins", "theme"]); // a preset, or most other settings, could change every class
});

test("the colour names a screen can use are the reference's", () => {
  expect(Object.keys(theme)).toEqual(["extend"]); // a theme.colors beside it would replace Tailwind's own colours
  expect(Object.keys(theme.extend).filter((name) => /color|^(fill|stroke)$/i.test(name))).toEqual(["colors"]); // nor a textColor
  expect(colour(theme.extend.colors)).toStrictEqual(reference.colours);
});

test("every variable in the stylesheet is the reference's", () => {
  expectPlaces(Object.fromEntries(split(false)), reference.variables);
});

test("the looks a person can choose, the one they start with and each one's colours are the reference's", () => {
  const colours = Object.fromEntries(split(true).map(([place, set]) => [place.match(LOOK_BLOCK)[1],
    Object.fromEntries(Object.entries(set).map(([name, value]) => [name, name.startsWith("--look-") ? hex(value) : value]))]));
  expect({ start: DEFAULT_LOOK, choices: LOOKS, colours }).toStrictEqual(reference.looks);
  expect(page.documentElement.getAttributeNames()).toEqual(["lang"]); // a look or "dark" written there would be drawn first
});

test("the type rules are the reference's", () => {
  const families = Object.fromEntries(TYPE_THEME.filter((name) => name in theme.extend).map((name) => [name, theme.extend[name]]));
  expect(families).toStrictEqual(reference.typography.theme);
  expectPlaces(css.rules, reference.typography.rules);
});

test("the font files are the reference's, byte for byte, and load from one stylesheet", () => {
  const faces = parse(read(FONTS, "font-faces.css")).nodes.filter((node) => node.type !== "comment")
    .map((node) => (node.name === "font-face"
      ? Object.fromEntries(node.nodes.filter((line) => line.type === "decl").map((line) => [line.prop, drawn(line)]))
      : node.toString())); // anything but a font there is not in the reference
  const files = Object.fromEntries(fs.readdirSync(FONTS).filter((name) => /\.(woff2?|ttf|otf|eot)$/i.test(name)).sort()
    .map((name) => [name, crypto.createHash("sha256").update(fs.readFileSync(path.join(FONTS, name))).digest("hex")]));
  // A plain stylesheet link draws; one with anything more to it (print only, a preload) may not, and shows as its whole tag.
  // One inside <noscript> draws nothing in the app.
  const stylesheets = [...page.querySelectorAll('link[rel~="stylesheet"], link[as="style"]')].filter((link) => !link.closest("noscript"))
    .map((link) => (link.getAttribute("rel") === "stylesheet" && link.attributes.length === 2 ? link.getAttribute("href") : link.outerHTML));
  expect({ stylesheets, faces, files }).toStrictEqual(reference.fonts);

  // A package's stylesheet would bring its own type and fonts: the app's code imports only its own.
  const imported = under(SRC, /^(?!.*\.test\.).*\.jsx?$/).flatMap((full) => [...read(full)
    .matchAll(/\b(?:import|from|require)\b[\s(]*["']([^"']+\.css|@fontsource[^"']*)["']/g)].map(([, name]) => name));
  expect(imported.length).toBeGreaterThan(0);
  expect(imported.filter((name) => !/^(\.|@\/)/.test(name))).toEqual([]);
});

test("no other stylesheet sets one of the reference's variables, and their type rules are the reference's", () => {
  const held = [path.join(SRC, "index.css"), path.join(FONTS, "font-faces.css")];
  const others = [...under(SRC, /\.css$/), ...under(PUBLIC, /\.css$/)].filter((full) => !held.includes(full))
    .map((full) => [path.relative(path.dirname(SRC), full).split(path.sep).join("/"), readCss(read(full))]);
  const inPage = [...page.querySelectorAll("style")].map((style, i) => [`public/index.html, style ${i + 1}`, readCss(style.textContent)]);
  expect(others.length).toBeGreaterThan(0);
  expect(inPage.length).toBeGreaterThan(0);

  const names = new Set(Object.values(css.variables).flatMap((set) => Object.keys(set)));
  expect([...others, ...inPage].flatMap(([sheet, { variables }]) => Object.values(variables)
    .flatMap((set) => Object.keys(set)).filter((name) => names.has(name)).map((name) => `${sheet}: ${name}`))).toEqual([]);
  const typed = [...others, ...inPage].filter(([, { rules }]) => Object.keys(rules).length > 0);
  expect(typed.map(([sheet]) => sheet).sort()).toEqual(Object.keys(reference.typography.otherStylesheets).sort());
  typed.forEach(([sheet, { rules }]) => expectPlaces(rules, reference.typography.otherStylesheets[sheet]));
});

test("a value set again further down is seen, in a media query, in another layer or in the same place", () => {
  const base = "@layer base { :root { --ink: #111111; } }";
  expect(readCss(`${base} :root { --ink: #222222; } @media print { :root { --ink: #333333; } }`).variables).toEqual({
    "@layer base :root": { "--ink": "#111111" }, ":root": { "--ink": "#222222" }, "@media print :root": { "--ink": "#333333" },
  });
  expect(readCss(`${base} ${base}`).variables).toEqual({ "@layer base :root": { "--ink": "set twice: #111111, then #111111" } });
  expect(readCss(":root { --ink: #111111; } .dark { --mist: #222222; } :root { --mist: #333333; }").variables).toEqual({
    ":root": { "--ink": "#111111", "--mist": "#333333, in a second block after .dark" }, ".dark": { "--mist": "#222222" },
  });
});

// Tailwind reads this file for class names too, and would add each one it finds to the app's CSS. The "~" hides them.
const hidden = (...names) => names.map((name) => name.replace("~", ""));

test("a class that sets type is read from an @apply line, whatever comes before it", () => {
  const type = hidden("!fo~nt-bold", "sm:!ita~lic", "sm:te~xt-lg", "data-[state=open]:tra~cking-wide", "te~xt-[1.1rem]", "te~xt-base/6", "[fo~nt-size:2rem]",
    "slashed-ze~ro", "ordi~nal", "diagonal-frac~tions", "-tra~cking-wide");
  const other = hidden("te~xt-equine-ink", "te~xt-left", "roun~ded-full", "min~-h-[44px]");
  expect(readCss(`.a { @apply ${other.join(" ")} ${type.join(" ")}; }`).rules).toEqual({ ".a": { "@apply": type.join(" ") } });
});
