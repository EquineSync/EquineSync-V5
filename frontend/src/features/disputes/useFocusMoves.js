import { useCallback, useLayoutEffect, useRef } from "react";

// Where focus goes after an action on a case. A control that is pressed often goes away (its form opens, the case
// moves on) or is turned off while its step is out, and the browser then drops focus to the page: someone on a keyboard
// or a screen reader loses their place, and on a phone what came of the step can be off the screen. So whoever handles
// the press says where focus goes once the screen has changed (move). It is moved only if it was dropped, or is still
// where it was at the press (not every browser drops it from a control that is turned off): someone who has gone on to
// another control is left there.
const unmoved = (from) => {
  const active = document.activeElement;
  return !active || active === document.body || active === from || active.matches(":disabled");
};

// The first thing to fill in, or to read ([tabindex="-1"]: words that take its place), or to press.
const FIRST = "input:enabled, select:enabled, textarea:enabled, [tabindex='-1'], button:enabled";
export const into = (place) => (place?.isConnected ? place.querySelector(FIRST) : null);

// out: what may still be on its way, by name. move(find, after, from): `find` is given the element `root` is on, and
// answers the one to focus, at the first drawing in which `after` is not out. `from` is what had focus at the press: a
// move made later than that (an answer) passes null.
// When a read takes away what had focus inside `root` (a notice, a question, a form), with no press, focus goes to the
// start of the form it was in or, if that went too, to what `instead` answers, once "instead" is not out. A move that is
// waiting goes first, unless what went is something its reader had gone on to since the press.
// instead also answers for a move that finds nothing.
export default function useFocusMoves(out = {}, instead = () => null) {
  const root = useRef(null);
  const next = useRef(null);
  const active = document.activeElement;
  const had = root.current?.contains(active) ? active : null;   // before this drawing, as is the form it was in
  const form = had?.closest("form");
  useLayoutEffect(() => {
    const waiting = next.current;
    const left = waiting?.from && waiting.from !== had;
    if (had && !had.isConnected && (!waiting || left)) next.current = { find: () => into(form), after: "instead", from: null };
    const to = next.current;
    if (!to || out[to.after]) return;
    next.current = null;
    if (!unmoved(to.from)) return;
    const place = to.find(root.current) || instead();
    if (place !== document.activeElement) place?.focus();   // focusing it again could scroll the page back to it
  });
  const move = useCallback((find, after, from = document.activeElement) => { next.current = { find, after, from }; }, []);
  return { root, move };
}
