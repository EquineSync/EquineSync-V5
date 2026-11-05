import React from "react";
import { render, screen } from "@testing-library/react";
import { readFileSync } from "fs";
import path from "path";
import { StatusPill } from "./Primitives";

// Named per tone: a tone missing from the map falls back to neutral, which meets the contrast check too.
const INKS = { success: "sageInk", warning: "amberInk", critical: "clay", info: "navyLift", brass: "navyLift", saddle: "lilacInk", neutral: "inkMuted" };
const config = readFileSync(path.join(__dirname, "../../tailwind.config.js"), "utf8");
const token = name => (config.match(new RegExp(`\\b${name}:\\s+'(#[0-9A-Fa-f]{6})'`)) || [])[1];
const luminance = hex => {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

test.each(Object.keys(INKS))("%s reads at 4.5:1 or better, whatever is behind it", tone => {
  render(<StatusPill tone={tone}>Planned</StatusPill>);
  const { className } = screen.getByText("Planned");
  // A solid token and no opacity: an unknown token or modifier emits no CSS and fails silently, which left six tones with no fill.
  const fill = className.match(/\bbg-equine-([A-Za-z]+)(\S*)/);
  const text = className.match(/\btext-equine-([A-Za-z]+)(\S*)/);
  expect([fill[2], text[2]]).toEqual(["", ""]);
  expect(text[1]).toBe(INKS[tone]);
  expect(token(fill[1])).toBeDefined();
  expect(token(text[1])).toBeDefined();
  expect(contrast(token(text[1]), token(fill[1]))).toBeGreaterThanOrEqual(4.5);
});

test("a tone the map doesn't have reads as neutral, not as no styling", () => {
  render(<StatusPill tone="something-new">Planned</StatusPill>);
  const pill = screen.getByText("Planned");
  expect(pill.className).not.toMatch(/undefined/);
  expect(pill.className).toMatch(/text-equine-inkMuted/);
});
