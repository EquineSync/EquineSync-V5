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
// When what had focus inside `root` goes away with no press (a read that shows the case has moved takes away a notice, a
// question or a form), focus goes to the start of the form it was in, if that is still there. instead: answers where it
// goes if not, or if a move finds nothing. This waits while "instead" is out.
export default function useFocusMoves(out = {}, instead = () => null) {
  const root = useRef(null);
  const next = useRef(null);
  const active = document.activeElement;
  const had = root.current?.contains(active) ? active : null;   // before this drawing, as is the form it was in
  const form = had?.closest("form");
  useLayoutEffect(() => {
    if (had && !had.isConnected && !next.current) next.current = { find: () => into(form), after: "instead", from: null };
    const to = next.current;
    if (!to || out[to.after]) return;
    next.current = null;
    if (unmoved(to.from)) (to.find(root.current) || instead())?.focus();
  });
  const move = useCallback((find, after, from = document.activeElement) => { next.current = { find, after, from }; }, []);
  return { root, move };
}
