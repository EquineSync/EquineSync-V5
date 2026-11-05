import React from "react";
import { render, screen } from "@testing-library/react";
import { readFileSync } from "fs";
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
