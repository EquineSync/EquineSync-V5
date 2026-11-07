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
// surface="photo". This reads the JSX of one file at a time, so it catches a pill inside an
// absolutely placed box when that box's positioned parent holds an image.
// It does not catch: a pill rendered by a child component or passed in as a prop, an image
// drawn by a child component or from a CSS class, or a box placed by a class from index.css.
// Those need a person looking, so a new photo badge should still declare its surface.
const hasClass = (source, element, name) => {
  const attribute = element.openingElement.attributes.find(a => a.name?.name === "className");
  return !!attribute && new RegExp(`\\b${name}\\b`).test(source.slice(attribute.start, attribute.end));
};
const isOverlay = (source, element) => hasClass(source, element, "absolute")
  || /position:\s*["']absolute/.test(source.slice(element.openingElement.start, element.openingElement.end));
const IMAGE = /<img\b|object-cover|backgroundImage|bg-gradient|bg-\[url/;
const elementChildren = node => Object.values(node).flat().filter(v => v && typeof v.type === "string");

const photoPills = (source) => {
  const found = [];
  const visit = (node, ancestors) => {
    const chain = node.type === "JSXElement" ? [...ancestors, node] : ancestors;
    if (node.type === "JSXElement" && node.openingElement.name.name === "StatusPill") {
      const overlay = [...chain].reverse().findIndex(e => isOverlay(source, e));
      if (overlay >= 0) {
        // An absolute box sits over the nearest positioned parent, so the image is looked for up to there.
        const above = chain.slice(0, chain.length - overlay).reverse();
        const box = above.slice(1).find(e => hasClass(source, e, "relative")) || above[above.length - 1];
        if (IMAGE.test(source.slice(box.start, box.end))) {
          const surface = node.openingElement.attributes.find(a => a.name?.name === "surface");
          found.push({ line: node.loc.start.line, declared: surface?.value?.value === "photo" });
        }
      }
    }
    elementChildren(node).forEach(child => visit(child, chain));
  };
  visit(parse(source, { sourceType: "module", plugins: ["jsx"] }), []);
  return found;
};

const walkJsx = (dir) => readdirSync(dir).flatMap((name) => {
  const p = path.join(dir, name);
  if (statSync(p).isDirectory()) return name === "node_modules" ? [] : walkJsx(p);
  return /\.jsx?$/.test(name) && !/\.test\.jsx?$/.test(name) ? [p] : [];
});

test("every StatusPill laid over a photo declares surface=\"photo\", so none silently loses contrast", () => {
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
  expect(seen).toContain("pages/Horses.jsx"); // the detector still finds the known photo badges, so an empty pass is not a silent no-op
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
])("the guard leaves alone %s", (_, source) => {
  expect(photoPills(source)).toEqual([]);
});
