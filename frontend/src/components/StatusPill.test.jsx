import React from "react";
import { render, screen } from "@testing-library/react";
import { parse } from "@babel/parser";
import { readFileSync, readdirSync, statSync } from "fs";
import path from "path";
import { StatusPill } from "./Primitives";

// Named per tone, so a tone dropped from the map can't pass on neutral's styling. Only urgent carries an icon.
const TONES = {
  urgent: "lucide-triangle-alert", warning: null, success: null,
  critical: null, info: null, brass: null, saddle: null, neutral: null,
};
const css = readFileSync(path.join(__dirname, "../index.css"), "utf8");
const brand = name => (css.match(new RegExp(`${name}:\\s+(#[0-9A-Fa-f]{6})`)) || [])[1];
const toneRule = tone => {
  const [, tint, ink] = css.match(new RegExp(`\\.status-label\\[data-tone="${tone}"\\] \\{ --status-tint: (#[0-9A-Fa-f]{6}); --status-ink: (#[0-9A-Fa-f]{6});`)) || [];
  return { tint, ink };
};
const luminance = hex => {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
const label = () => screen.getByText("Planned");
// The surfaces a label sits on: a card, the tinted panel, Frost White and the navy panel.
const SURFACES = ["#FFFFFF", "#EAE7F2", "#F7F8FA", "#2E3550"];

test.each(Object.entries(TONES))("%s is a tinted pill with its own mark, and its words read at 6.3:1", (tone, icon) => {
  render(<StatusPill tone={tone}>Planned</StatusPill>);
  expect(label()).toHaveAttribute("data-tone", tone);
  expect(label().className).toBe("status-label");
  const mark = label().firstElementChild;
  expect(mark).toHaveAttribute("aria-hidden", "true");   // the words carry the meaning; the mark only supports them
  if (icon) expect(mark).toHaveClass(icon, "status-label-icon");
  else expect(mark).toHaveClass("status-label-dot");
  const { tint, ink } = toneRule(tone);
  [tint, ink].forEach(hex => expect(hex).toBeDefined());   // a rule this can't read would paint nothing
  expect(contrast(ink, tint)).toBeGreaterThanOrEqual(6.3);   // the brand guide promises 6.3:1 or better
});

test("the label paints with its tone's colours, edge and ring, and the dot takes the ink", () => {
  const block = (css.match(/\.status-label \{[^}]*\}/) || [""])[0];
  expect(block).toMatch(/color: var\(--status-ink\);/);
  expect(block).toMatch(/background: var\(--status-tint\);/);
  expect(block).toMatch(/box-shadow: var\(--status-edge, 0 0 0 0 transparent\), var\(--status-ring, 0 0 0 0 transparent\);/);
  expect(css).toMatch(/\.status-label-dot \{[^}]*background: currentColor;/);
});

test("each label rule appears once, so a later rule can't quietly override what these tests read", () => {
  const selectors = ["\\.status-label \\{", "\\.status-label-dot \\{", "\\.status-label-dark\\[", "\\.status-label-photo \\{",
    ...Object.keys(TONES).map(tone => `\\.status-label\\[data-tone="${tone}"\\]`)];
  for (const selector of selectors) expect([selector, (css.match(new RegExp(selector, "g")) || []).length]).toEqual([selector, 1]);
});

test("each tone has its own colours, so two tones can't quietly share one", () => {
  const pairs = Object.keys(TONES).map(tone => Object.values(toneRule(tone)).join(" "));
  expect(new Set(pairs).size).toBe(pairs.length);
});

test("the urgent label is solid, so it stands out on every surface before anyone reads it", () => {
  const { tint } = toneRule("urgent");
  for (const surface of SURFACES.slice(0, 3)) expect(contrast(tint, surface)).toBeGreaterThanOrEqual(3);
  expect(css).toMatch(/\.status-label-dark\[data-tone="urgent"\] \{ --status-ring: 0 0 0 1px var\(--es-frost\); \}/);
  expect(contrast(brand("--es-frost"), brand("--es-slate"))).toBeGreaterThanOrEqual(3);   // the ring that carries it on navy
});

test("the warning edge reads as a shape on every light surface", () => {
  const edge = (css.match(/\.status-label\[data-tone="warning"\][^}]*--status-edge: inset 0 0 0 1\.5px (#[0-9A-Fa-f]{6})/) || [])[1];
  expect(edge).toBeDefined();
  for (const surface of SURFACES.slice(0, 3)) expect(contrast(edge, surface)).toBeGreaterThanOrEqual(3);
});

test("on a photo every label gets a Frost White ring", () => {
  render(<StatusPill tone="success" surface="photo">Planned</StatusPill>);
  expect(label()).toHaveClass("status-label", "status-label-photo");
  expect(css).toMatch(/\.status-label-photo \{ --status-ring: 0 0 0 1px var\(--es-frost\); \}/);
});

test("on a navy panel the urgent label is marked for its Frost White ring", () => {
  render(<StatusPill tone="urgent" surface="dark">Planned</StatusPill>);
  expect(label()).toHaveClass("status-label", "status-label-dark");
  expect(label()).toHaveAttribute("data-tone", "urgent");
});

test("on a navy panel every tinted label keeps its own pale fill, so it shows as a shape", () => {
  render(<StatusPill tone="brass" surface="dark">Planned</StatusPill>);
  expect(label()).toHaveClass("status-label", "status-label-dark");
  for (const tone of Object.keys(TONES).filter(t => t !== "urgent")) expect(contrast(toneRule(tone).tint, SURFACES[3])).toBeGreaterThanOrEqual(3);
});

test("a tone the map doesn't have reads as neutral, not as no styling", () => {
  render(<StatusPill tone="something-new" surface="something-else">Planned</StatusPill>);
  expect(label()).toHaveAttribute("data-tone", "neutral");
  expect(label().className).toBe("status-label");
  expect(label().firstElementChild).toHaveClass("status-label-dot");
});

test("the older dot prop stays off the span, and test hooks still reach it", () => {
  render(<StatusPill tone="info" dot data-testid="hook">Planned</StatusPill>);
  expect(screen.getByTestId("hook")).toBe(label());
  expect(label()).not.toHaveAttribute("dot");
  expect(label().querySelectorAll(".status-label-dot")).toHaveLength(1);
});

// Every label carries its own fill, and a ring keeps its edge visible over the darker parts of a photo, so a label
// over a photo opts in to the Frost White ring with surface="photo". This reads one file's JSX at a time. It finds a pill inside an absolutely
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
  ["a surface other than photo", onPhoto('<div className="absolute"><StatusPill surface="dark" tone="info">A</StatusPill></div>')],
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
