import { attachEdgeSwipe } from "./edgeSwipe";

const touch = (type, x, y) => {
  const e = new Event(type, { bubbles: true });
  e.touches = [{ clientX: x, clientY: y }];
  return e;
};

const harness = (open = false) => {
  const el = document.createElement("div");
  const state = { open, opened: 0, closed: 0 };
  const detach = attachEdgeSwipe(el, {
    isOpen: () => state.open,
    onOpen: () => { state.open = true; state.opened += 1; },
    onClose: () => { state.open = false; state.closed += 1; },
  });
  return { el, state, detach };
};

test("a rightward swipe that starts at the left edge opens the drawer", () => {
  const { el, state } = harness();
  el.dispatchEvent(touch("touchstart", 10, 300));
  el.dispatchEvent(touch("touchmove", 40, 305));
  expect(state.opened).toBe(0);
  el.dispatchEvent(touch("touchmove", 90, 310));
  expect(state.opened).toBe(1);
  expect(state.open).toBe(true);
});

test("a swipe that starts away from the edge does nothing", () => {
  const { el, state } = harness();
  el.dispatchEvent(touch("touchstart", 120, 300));
  el.dispatchEvent(touch("touchmove", 260, 300));
  expect(state.opened).toBe(0);
});

test("a mostly vertical gesture never opens the drawer", () => {
  const { el, state } = harness();
  el.dispatchEvent(touch("touchstart", 8, 300));
  el.dispatchEvent(touch("touchmove", 50, 380));
  el.dispatchEvent(touch("touchmove", 120, 390));
  expect(state.opened).toBe(0);
});

test("a leftward swipe closes an open drawer from anywhere", () => {
  const { el, state } = harness(true);
  el.dispatchEvent(touch("touchstart", 250, 400));
  el.dispatchEvent(touch("touchmove", 150, 404));
  expect(state.closed).toBe(1);
  expect(state.open).toBe(false);
});

test("detaching stops the listeners", () => {
  const { el, state, detach } = harness();
  detach();
  el.dispatchEvent(touch("touchstart", 10, 300));
  el.dispatchEvent(touch("touchmove", 200, 300));
  expect(state.opened).toBe(0);
});
