// Where the chat button rests and how it moves (placement.js, chat-button.css). The resting spot is tied to the Add
// button's and the menu's own rules, read from their sources, so a change there that would put the two together
// fails here.
import fs from "fs";
import path from "path";
import {
  ADD_BUTTON_BOTTOM_PX, ADD_BUTTON_SIZE_PX, DEFAULT_SIDE, DRAG_THRESHOLD_PX, SIDES,
  dragOffset, isDrag, isSide, nearestSide, otherSide,
} from "./placement";

const SRC = path.resolve(__dirname, "../..");
const read = (relative) => fs.readFileSync(path.join(SRC, relative), "utf8");
// The rule whose selector is exactly this one, at the start of its line (not, say, "html[data-look] .fab").
const rule = (css, selector) => {
  const found = new RegExp(`^[ \\t]*${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")} \\{`, "m").exec(css);
  expect(found).not.toBeNull();
  return css.slice(found.index, css.indexOf("}", found.index));
};

test("it rests at the lower right, and moves only between the two sides", () => {
  expect(DEFAULT_SIDE).toBe("right");
  expect(SIDES).toEqual(["right", "left"]);
  expect(isSide("left")).toBe(true);
  expect(isSide("top")).toBe(false);
  expect(isSide(undefined)).toBe(false);
  expect(otherSide("left")).toBe("right");
  expect(otherSide("right")).toBe("left");
});

test("a released drag snaps to the half of the screen the pointer is in", () => {
  expect(nearestSide(10, 400)).toBe("left");
  expect(nearestSide(199, 400)).toBe("left");
  expect(nearestSide(200, 400)).toBe("right");
  expect(nearestSide(390, 400)).toBe("right");
  // Nothing readable keeps the default.
  expect(nearestSide(NaN, 400)).toBe("right");
  expect(nearestSide(10, 0)).toBe("right");
  expect(nearestSide(10, undefined)).toBe("right");
});

test("a press that moves less than the threshold is a tap", () => {
  expect(DRAG_THRESHOLD_PX).toBe(8);
  expect(isDrag(0, 0)).toBe(false);
  expect(isDrag(5, 6)).toBe(false);      // 7.8px
  expect(isDrag(8, 0)).toBe(true);
  expect(isDrag(0, -8)).toBe(true);
  expect(isDrag(NaN, 20)).toBe(false);
});

test("while dragged it stays on the screen and never goes below where it rests", () => {
  const rect = { left: 300, right: 356, top: 600, bottom: 656 };
  const at = (dx, dy) => dragOffset({ dx, dy, rect, viewportWidth: 375 });
  expect(at(-50, -40)).toEqual({ x: -50, y: -40 });
  expect(at(-1000, 0)).toEqual({ x: -292, y: 0 });    // stops 8px from the left edge
  expect(at(1000, 0)).toEqual({ x: 11, y: 0 });       // and 8px from the right
  expect(at(0, 300)).toEqual({ x: 0, y: 0 });         // never down over the bottom bar or the Add button
  expect(at(0, -1000)).toEqual({ x: 0, y: -592 });    // stops 8px from the top
});

test("on a phone it rests above the Add button's top and the bottom bar, whichever is higher", () => {
  const fab = rule(read("index.css"), ".fab");
  expect(fab).toMatch(/@apply fixed bottom-20 right-5 z-30 /);
  expect(fab).toMatch(/height: 60px;/);
  expect(ADD_BUTTON_BOTTOM_PX).toBe(80);              // bottom-20 is 5rem
  expect(ADD_BUTTON_SIZE_PX).toBe(60);

  // The bottom bar: 44px entries, 6px above (pt-1.5), the safe area or 6px below, a 1px border on top.
  const shell = read("components/AppShell.jsx");
  expect(shell).toMatch(/className="flex shrink-0 gap-1 border-t border-equine-hairline bg-equine-elevated px-2 pt-1\.5"/);
  expect(shell).toMatch(/style=\{\{ paddingBottom: "max\(0\.375rem, env\(safe-area-inset-bottom\)\)" \}\}/);
  expect(shell).toMatch(/const shortcutClass = "flex min-h-\[44px\] /);

  const button = rule(read("components/assistant/chat-button.css"), ".chat-button");
  const top = ADD_BUTTON_BOTTOM_PX + ADD_BUTTON_SIZE_PX;
  const gap = 12;
  expect(button).toContain(`bottom: max(${top + gap}px, ${51 + gap}px + max(6px, env(safe-area-inset-bottom, 0px)));`);
  expect(button).toContain("position: fixed;");
  expect(button).toContain("touch-action: none;");
});

test("on a desktop it rests 24px in, and on the left 24px past the menu", () => {
  const css = read("components/assistant/chat-button.css");
  const desktop = css.slice(css.indexOf("@media (min-width: 1024px)"));
  expect(desktop).toContain(".chat-button { bottom: 24px; }");
  expect(desktop).toContain(".chat-button--right { right: 24px; }");
  expect(desktop).toContain(".chat-button--left { left: calc(290px + 24px); }");
  expect(read("components/Sidebar.jsx")).toMatch(/<aside className="h-full w-\[290px\] /);
  expect(read("components/AppShell.jsx")).toMatch(/const DESKTOP_NAVIGATION_QUERY = "\(min-width: 1024px\)";/);
});
