import React from "react";
import { render, screen } from "@testing-library/react";
import { readFileSync } from "fs";
import path from "path";
import { StatusPill } from "./Primitives";

const TONES = ["success", "warning", "critical", "info", "brass", "saddle", "neutral"];
const config = readFileSync(path.join(__dirname, "../../tailwind.config.js"), "utf8");

test.each(TONES)("%s has a text colour the theme defines", tone => {
  render(<StatusPill tone={tone}>Planned</StatusPill>);
  const name = screen.getByText("Planned").className.match(/text-equine-([A-Za-z]+)/)[1];
  expect(config).toMatch(new RegExp(`\\b${name}:\\s+'#`));   // an unknown token emits no CSS and fails silently
});

test.each(["muted", "something-new"])("a tone the map doesn't have reads as neutral, not as no styling", tone => {
  render(<StatusPill tone={tone}>Planned</StatusPill>);
  const pill = screen.getByText("Planned");
  expect(pill.className).not.toMatch(/undefined/);
  expect(pill.className).toMatch(/text-equine-inkMuted/);
});

test("no pill uses an accent too pale to read", () => {
  render(<>{TONES.map(tone => <StatusPill key={tone} tone={tone}>{tone}</StatusPill>)}</>);
  for (const tone of TONES) expect(screen.getByText(tone).className).not.toMatch(/text-equine-(icyLight|lilac|platinum|sage|amber)\b/);
});
