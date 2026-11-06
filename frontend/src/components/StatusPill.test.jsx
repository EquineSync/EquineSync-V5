import React from "react";
import { render, screen } from "@testing-library/react";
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
// unsafe spot is a label sitting over a photo (an unknown colour), which must opt in to the
// Frost White backing with surface="photo". That opt-in is per call site, so this guards the
// consumers: any StatusPill laid over an image must declare a surface, or it reads dark-on-
// unknown and can fall below 4.5:1. A new photo badge that forgets surface fails here.
const walkJsx = (dir) => readdirSync(dir).flatMap((name) => {
  const p = path.join(dir, name);
  if (statSync(p).isDirectory()) return name === "node_modules" ? [] : walkJsx(p);
  return /\.jsx?$/.test(name) && !/\.test\.jsx?$/.test(name) ? [p] : [];
});

test("every StatusPill laid over a photo declares a surface, so none silently loses contrast", () => {
  const root = path.join(__dirname, "..");
  let overlaysSeen = 0;
  const offenders = [];
  for (const file of walkJsx(root)) {
    const lines = readFileSync(file, "utf8").split("\n");
    lines.forEach((line, i) => {
      if (!/<StatusPill\b/.test(line)) return;
      const wrapper = lines.slice(Math.max(0, i - 8), i + 1).join("\n"); // the absolute overlay box sits just above
      const imageAbove = lines.slice(Math.max(0, i - 15), i + 1).join("\n"); // the image it covers
      const overPhoto = /className="[^"]*\babsolute\b/.test(wrapper)
        && /object-cover|<img\b|bg-gradient|backgroundImage|bg-\[url/.test(imageAbove);
      if (!overPhoto) return;
      overlaysSeen += 1;
      const openingTag = lines.slice(i, i + 4).join("\n"); // surface= is an attribute of this pill
      if (!/surface=/.test(openingTag)) offenders.push(`${path.relative(root, file)}:${i + 1}`);
    });
  }
  expect(overlaysSeen).toBeGreaterThan(0); // the detector still finds the known photo badges, so an empty pass is not a silent no-op
  expect(offenders).toEqual([]);
});
