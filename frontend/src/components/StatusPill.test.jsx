import React from "react";
import { render, screen } from "@testing-library/react";
import { parse } from "@babel/parser";
import { readFileSync, readdirSync, statSync } from "fs";
import path from "path";
import { StatusPill } from "./Primitives";

// Named per tone: a tone missing from the map falls back to neutral, which would still render a dot.
const DOTS = { success: "--es-success", warning: "--es-warning", critical: "--es-critical", info: "--es-silver-blue", brass: "--status-navy-dot", saddle: "--es-lilac", neutral: "--es-disabled" };
const css = readFileSync(path.join(__dirname, "../index.css"), "utf8");
const brand = name => (css.match(new RegExp(`${name}:\\s+(#[0-9A-Fa-f]{6})`)) || [])[1];
const luminance = hex => {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
const label = () => screen.getByText("Planned");
const dot = () => label().querySelector(".status-label-dot");

test.each(Object.entries(DOTS))("%s is plain words with its own dot, and no fill", (tone, variable) => {
  render(<StatusPill tone={tone}>Planned</StatusPill>);
  expect(label()).toHaveAttribute("data-tone", tone);
  expect(label().className).toBe("status-label");
  expect(dot().className).toContain(`bg-[var(${variable})]`);
  expect(css).toContain(`${variable}:`);   // an undefined variable paints nothing and fails silently
});

test("the words read at 4.5:1 or better on a card, a tinted panel, a navy panel and the photo backing", () => {
  const [ink, frost] = [brand("--es-text"), brand("--es-frost")];
  [ink, frost].forEach(hex => expect(hex).toBeDefined());
  for (const surface of ["#FFFFFF", frost, "#EAE7F2"]) expect(contrast(ink, surface)).toBeGreaterThanOrEqual(4.5);
  expect(contrast(frost, brand("--es-slate"))).toBeGreaterThanOrEqual(4.5);
});

test("on a photo the label has a Frost White backing, because no text colour is safe on an unknown image", () => {
  render(<StatusPill tone="success" surface="photo">Planned</StatusPill>);
  expect(label()).toHaveClass("status-label", "status-label-photo");
  expect(css).toMatch(/\.status-label-photo \{[^}]*background: var\(--es-frost\)/);
});

test("on a navy panel the words go light and the navy dot gives way to Ice Blue", () => {
  render(<StatusPill tone="brass" surface="dark">Planned</StatusPill>);
  expect(label()).toHaveClass("status-label", "status-label-dark");
  expect(css).toMatch(/\.status-label-dark \{ --ink: var\(--es-frost\); --status-navy-dot: var\(--es-ice\); \}/);
});

test("a tone the map doesn't have reads as neutral, not as no styling", () => {
  render(<StatusPill tone="something-new" surface="something-else">Planned</StatusPill>);
  expect(label()).toHaveAttribute("data-tone", "neutral");
  expect(label().className).toBe("status-label");
  expect(dot().className).toContain("bg-[var(--es-disabled)]");
});

test("the older dot prop stays off the span, and test hooks still reach it", () => {
  render(<StatusPill tone="info" dot data-testid="hook">Planned</StatusPill>);
  expect(screen.getByTestId("hook")).toBe(label());
  expect(label()).not.toHaveAttribute("dot");
  expect(label().querySelectorAll(".status-label-dot")).toHaveLength(1);
});

// The label's colour follows --ink, which is safe on every theme-following card. The only
// unsafe spot is a label over a photo, which must opt in to the Frost White backing with
// surface="photo". This reads one file's JSX at a time. It finds a pill inside an absolutely
// placed box whose positioned parent holds an image, and a pill inside a positioned parent
// that a full-size absolute image fills. Anything else counts as not over a photo, so it does
// not catch:
// - a pill from a child component, a prop, a local const or helper, or an aliased import
// - an image from a child component or a CSS class
// - a box placed by a class from index.css, or by a className or style held in a variable
// - fixed or sticky boxes, CSS grid stacking and negative margins
// - a full-size layer sized another way than FULL_SIZE below, such as size-full, width and
//   height of 100%, inset-x-0 with inset-y-0, or inset written as a string
// - an image further out than the pill's own positioned group, such as an in-flow image, then
//   a full-size scrim, then a separate relative group holding an absolute box with the pill
// - <svg> images and <canvas>
// Those need a person looking, so a new photo badge should still declare its surface.
const attributeText = (source, element, name) => {
  const attribute = element.openingElement?.attributes.find(a => a.name?.name === name);
  return attribute ? source.slice(attribute.start, attribute.end) : "";
};
const hasClass = (source, element, name) => new RegExp(`\\b${name}\\b`).test(attributeText(source, element, "className"));
const isOverlay = (source, element) => hasClass(source, element, "absolute")
  || /position:\s*["']absolute/.test(attributeText(source, element, "style"));
const PHOTO = /<img\b|<picture\b|<video\b|object-cover|backgroundImage|bg-\[url|url\(/;
const IMAGE = new RegExp(`${PHOTO.source}|bg-gradient`);
const isJsx = node => node.type === "JSXElement" || node.type === "JSXFragment";
const childNodes = node => Object.values(node).flat().filter(v => v && typeof v.type === "string");

// A full-size absolute image, or a full-size box with one in it, fills its positioned parent.
// object-cover isn't a size, but it nearly always means one, so a small avatar using it alarms.
const FULL_SIZE = /\b(inset-0|h-full|object-cover)\b|inset:\s*0/;
const filledByPhoto = (source, parent) => {
  const fills = (node) => {
    if (node !== parent && isJsx(node)) {
      const own = source.slice(node.start, node.end);
      if (isOverlay(source, node)) return PHOTO.test(own) && FULL_SIZE.test(attributeText(source, node, "className") + attributeText(source, node, "style"));
      if (hasClass(source, node, "relative")) return false;
    }
    return childNodes(node).some(fills);
  };
  return fills(parent);
};

const overPhoto = (source, chain) => {
  if (chain.some((e, i) => (i === 0 || hasClass(source, e, "relative")) && filledByPhoto(source, e))) return true;
  const overlay = [...chain].reverse().findIndex(e => isOverlay(source, e));
  if (overlay < 0) return false;
  // An absolute box sits over the nearest positioned parent, so the image is looked for up to there.
  const above = chain.slice(0, chain.length - overlay).reverse();
  const parent = above.slice(1).find(e => hasClass(source, e, "relative")) || above[above.length - 1];
  return IMAGE.test(source.slice(parent.start, parent.end));
};

const photoPills = (source) => {
  const found = [];
  const visit = (node, ancestors) => {
    const chain = isJsx(node) ? [...ancestors, node] : ancestors;
    if (node.type === "JSXElement" && node.openingElement.name.name === "StatusPill" && overPhoto(source, chain)) {
      const surface = node.openingElement.attributes.find(a => a.name?.name === "surface");
      found.push({ line: node.loc.start.line, declared: surface?.value?.value === "photo" });
    }
    childNodes(node).forEach(child => visit(child, chain));
  };
  visit(parse(source, { sourceType: "module", plugins: ["jsx"] }), []);
  return found;
};

const walkJsx = (dir) => readdirSync(dir).flatMap((name) => {
  const p = path.join(dir, name);
  if (statSync(p).isDirectory()) return name === "node_modules" ? [] : walkJsx(p);
  return /\.jsx?$/.test(name) && !/\.test\.jsx?$/.test(name) ? [p] : [];
});

test("every StatusPill this scan can see over a photo declares surface=\"photo\"", () => {
  const root = path.join(__dirname, "..");
  const seen = [];
  const offenders = [];
  for (const file of walkJsx(root)) {
    const source = readFileSync(file, "utf8");
    if (!source.includes("<StatusPill")) continue;
    for (const pill of photoPills(source)) {
      seen.push(path.relative(root, file));
      if (!pill.declared) offenders.push(`${path.relative(root, file)}:${pill.line}`);
    }
  }
  expect(seen.filter(file => file === "pages/Horses.jsx")).toHaveLength(2); // the detector still finds the known photo badges, so an empty pass is not a silent no-op
  expect(offenders).toEqual([]);
}, 60000);

const onPhoto = pills => `export const A = () => <div className="relative"><img src="x" alt="" />${pills}</div>;`;

test.each([
  ["a plain class", onPhoto('<div className="absolute top-3"><StatusPill tone="info">A</StatusPill></div>')],
  ["a template class", onPhoto('<div className={`absolute ${spot}`}><StatusPill tone="info">A</StatusPill></div>')],
  ["an inline position", onPhoto('<div style={{ position: "absolute" }}><StatusPill tone="info">A</StatusPill></div>')],
  ["a surface with no backing", onPhoto('<div className="absolute"><StatusPill surface="dark" tone="info">A</StatusPill></div>')],
  ["a surface the guard can't read", onPhoto('<div className="absolute"><StatusPill surface={where} tone="info">A</StatusPill></div>')],
  ["a wrapper between the box and the pill", onPhoto('<div className="absolute"><span><StatusPill tone="info">A</StatusPill></span></div>')],
  ["an absolute image behind a pill in normal flow", '<div className="relative"><img className="absolute inset-0 object-cover" src="x" alt="" /><p><StatusPill tone="info">A</StatusPill></p></div>'],
  ["an image layer behind a pill in normal flow", '<div className="relative"><div className="absolute inset-0"><img src="x" alt="" /></div><StatusPill tone="info">A</StatusPill></div>'],
  ["a positioned layer over an absolute image", '<div className="relative"><img className="absolute inset-0" src="x" alt="" /><div className="relative z-10"><StatusPill tone="info">A</StatusPill></div></div>'],
  ["an absolute box in a positioned layer over an absolute image", '<div className="relative"><img className="absolute inset-0" src="x" alt="" /><div className="relative z-10"><div className="absolute top-2"><StatusPill tone="info">A</StatusPill></div></div></div>'],
  ["a fragment around the image", '<><img className="w-full" src="x" alt="" /><div className="absolute top-2"><StatusPill tone="info">A</StatusPill></div></>'],
  ["a filled root with no relative class", '<div><img className="absolute inset-0" src="x" alt="" /><p><StatusPill tone="info">A</StatusPill></p></div>'],
  ["a full-size layer spelled out", '<div className="relative"><div className="absolute top-0 left-0 w-full h-full"><img src="x" alt="" /></div><StatusPill tone="info">A</StatusPill></div>'],
  ["a full-size layer set inline", '<div className="relative"><div style={{ position: "absolute", inset: 0, backgroundImage: x }} /><StatusPill tone="info">A</StatusPill></div>'],
  ["an absolute image sized by object-cover", '<div className="relative"><img className="absolute object-cover" src="x" alt="" /><StatusPill tone="info">A</StatusPill></div>'],
  ["a picture", '<div className="relative"><picture className="absolute inset-0"><source srcSet="x" /></picture><StatusPill tone="info">A</StatusPill></div>'],
  ["a video", '<div className="relative"><video className="absolute inset-0" src="x" /><StatusPill tone="info">A</StatusPill></div>'],
  ["a background set inline", '<div className="relative"><div className="absolute top-2" style={{ background: `url(${x})` }}><StatusPill tone="info">A</StatusPill></div></div>'],
  ["a far-off image", `export const A = () => <div className="relative"><img src="x" alt="" />${"\n<p />".repeat(30)}<div className="absolute">${"\n<p />".repeat(30)}<StatusPill tone="info">A</StatusPill></div></div>;`],
])("the guard catches a photo pill written with %s", (_, source) => {
  expect(photoPills(source)).toEqual([expect.objectContaining({ declared: false })]);
});

test("a declared neighbour doesn't hide a pill that has no surface", () => {
  const source = onPhoto('<div className="absolute"><StatusPill tone="info">A</StatusPill><StatusPill surface="photo" tone="info">B</StatusPill></div>');
  expect(photoPills(source).map(p => p.declared)).toEqual([false, true]);
});

test.each([
  ["a pill beside the photo, not over it", onPhoto('<StatusPill tone="info">A</StatusPill>')],
  ["a box over a parent with no image", `export const A = () => <div><img src="x" alt="" /><div className="relative"><div className="absolute"><StatusPill tone="info">A</StatusPill></div></div></div>;`],
  ["a small absolute image", '<div className="relative"><img className="absolute top-2 w-6 h-6" src="x" alt="" /><p><StatusPill tone="info">A</StatusPill></p></div>'],
  ["a small placed box with an image in it", '<div className="relative"><div className="absolute top-2"><img src="x" alt="" /></div><p><StatusPill tone="info">A</StatusPill></p></div>'],
  ["a scrim with no photo behind it", '<div className="relative"><div className="absolute inset-0 bg-gradient-to-t" /><p><StatusPill tone="info">A</StatusPill></p></div>'],
  ["a pill in a positioned card beside a filled one", '<div><div className="relative"><img className="absolute inset-0" src="x" alt="" /></div><div className="relative"><StatusPill tone="info">A</StatusPill></div></div>'],
])("the guard leaves alone %s", (_, source) => {
  expect(photoPills(source)).toEqual([]);
});
