import { readFileSync, readdirSync, statSync } from "fs";
import path from "path";

// Tailwind's colour opacity modifiers step in 5s. An unknown step such as bg-equine-clay/8
// builds without a warning and emits no CSS, so the tint is simply missing. Arbitrary values
// (bg-x/[0.08]) are real and aren't matched. Undefined colour names, opacity-12 and
// bg-opacity-12 aren't covered here. text-sm/7 is a font size with a line height, not a colour.
const COLOUR_UTILITY = /(?<![\w/-])(?:[a-z-]+:)*-?(?:bg|text|border(?:-[trblxy])?|ring|ring-offset|from|via|to|divide|placeholder|shadow|outline|decoration|accent|caret|fill|stroke)-(?:[A-Za-z][\w-]*|\[[^\]\s]+\])\/(\d+(?:\.\d+)?)(?![\w.\]])/g;
const LINE_HEIGHT = /(?:^|:)text-(?:xs|sm|base|lg|xl|\dxl|\[[\d.]+(?:px|rem|em)\])\//;
const unknownSteps = text => [...text.matchAll(COLOUR_UTILITY)]
  .filter(m => (Number(m[1]) % 5 !== 0 || Number(m[1]) > 100) && !LINE_HEIGHT.test(m[0]))
  .map(m => m[0]);

const walk = dir => readdirSync(dir).flatMap((name) => {
  const p = path.join(dir, name);
  if (statSync(p).isDirectory()) return walk(p);
  return /\.(jsx?|css)$/.test(name) && !/\.test\.jsx?$/.test(name) ? [p] : [];
});

test("every colour opacity step in the app is one Tailwind emits", () => {
  const root = path.join(__dirname, "..");
  const offenders = walk(root).flatMap(file => unknownSteps(readFileSync(file, "utf8")).map(step => `${path.relative(root, file)}: ${step}`));
  expect(offenders).toEqual([]);
});

test.each([
  ["bg-equine-clay/8", ["bg-equine-clay/8"]],
  ["from-equine-amber/12", ["from-equine-amber/12"]],
  ["md:hover:bg-equine-lilac/12", ["md:hover:bg-equine-lilac/12"]],
  ["border-l-equine-clay/33 text-white", ["border-l-equine-clay/33"]],
  ["bg-equine-clay/110", ["bg-equine-clay/110"]],
  ["bg-equine-clay/7.5", ["bg-equine-clay/7.5"]],
  ["bg-[#fff]/8 bg-[var(--x)]/12", ["bg-[#fff]/8", "bg-[var(--x)]/12"]],
  ["bg-equine-clay/10 text-equine-ink/55 border-equine-sage/100", []],
  ["w-1/2 h-3/4 bg-equine-clay/[0.08] rounded-1/8", []],
  ["text-sm/7 md:text-lg/8 text-[13px]/7", []],
])("unknownSteps reads %s", (classes, found) => {
  expect(unknownSteps(classes)).toEqual(found);
});
