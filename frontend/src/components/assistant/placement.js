// Where the in-app AI assistant's chat button rests, and how a drag is told from a tap. Pure: no reads, no storage.
//
// The button rests in a lower corner and moves only between the two sides: a drag carries it while held and, on
// release, it snaps to the side nearer the pointer, at its resting height. So it can never come to rest over the
// phone's bottom bar or the Add button (the .fab class, which only phones show). Its side is kept in memory only: it
// is back at the lower right each time the app opens, and nothing is written to storage.

export const SIDES = Object.freeze(["right", "left"]);
export const DEFAULT_SIDE = "right";

// A press that moves less than this is a tap (it opens the chat); one that moves this far is a drag (it moves the
// button). Measured from where the press began.
export const DRAG_THRESHOLD_PX = 8;

// The Add button on a phone (index.css, .fab): bottom-20 (5rem) and 60px tall. The chat button rests above its top,
// whichever page is open, so the two never meet. index.css's .fab rule is checked against these in the tests.
export const ADD_BUTTON_BOTTOM_PX = 80;
export const ADD_BUTTON_SIZE_PX = 60;

export function isSide(value) {
  return SIDES.includes(value);
}

export function otherSide(side) {
  return side === "left" ? "right" : "left";
}

// The side a released drag snaps to: the half of the screen the pointer is in. A pointer exactly at the middle, or
// a width that cannot be read, keeps the button where it rests by default.
export function nearestSide(clientX, viewportWidth) {
  if (!Number.isFinite(clientX) || !Number.isFinite(viewportWidth) || viewportWidth <= 0) return DEFAULT_SIDE;
  return clientX < viewportWidth / 2 ? "left" : "right";
}

export function isDrag(dx, dy) {
  if (!Number.isFinite(dx) || !Number.isFinite(dy)) return false;
  return Math.hypot(dx, dy) >= DRAG_THRESHOLD_PX;
}

// How far the button may follow the pointer from where it rests, so it stays on the screen and never goes below its
// resting height (the bottom bar and the Add button are below it). ``rect`` is the button's box at rest.
export function dragOffset({ dx, dy, rect, viewportWidth, margin = 8 }) {
  const left = -(rect.left - margin);
  const right = viewportWidth - margin - rect.right;
  const up = -(rect.top - margin);
  return {
    x: Math.min(Math.max(dx, Math.min(left, 0)), Math.max(right, 0)),
    y: Math.min(Math.max(dy, Math.min(up, 0)), 0),
  };
}
