import { useEffect, useRef } from "react";

// FF-30-R002 PR B: where focus goes when a person's own answer lands on a card (the acknowledgement pane and the
// offer). A card moves focus only to its own status line, and only if the person hasn't gone elsewhere meanwhile.

// Focus a card placed itself carries this mark until it leaves the element, so a card can tell its own placement from
// the person's: a screen reader's cursor resting on a status line is the person's, and is left there.
const MARK = "data-focus-placed";

export function placeFocus(element) {
  if (!element) return;
  element.setAttribute(MARK, "");
  element.addEventListener("blur", () => element.removeAttribute(MARK), { once: true });
  // No scroll: the line is in the card the person just acted on; scrolling would read as them moving.
  element.focus({ preventScroll: true });
}

// Focus was dropped (its button went, so the page has it) or rests where a card placed it: never where the person
// put it.
export function focusDropped() {
  const here = document.activeElement;
  return !here || here === document.body || Boolean(here.hasAttribute?.(MARK));
}

// A key that only modifies others is no move: a screen reader's Ctrl to stop speech, or Shift held for the next key.
// The modifier keys of the UI Events key values, as browsers name them.
const MODIFIERS = new Set(["Alt", "AltGraph", "CapsLock", "Control", "Fn", "FnLock", "Hyper", "Meta", "NumLock", "OS",
  "ScrollLock", "Shift", "Super", "Symbol", "SymbolLock"]);

// While an answer is out (`busy`), whether the person's last move was outside `container`: pointing, clicking (any
// activation, by mouse, key or assistive technology, dispatches one, so the card activated last keeps them), the wheel,
// a touch that moves (where the finger first landed), or a key (where focus was when it was pressed). While the answer
// is out its button is disabled, and Chromium then gives focus to the page itself, so a key pressed while focus rests
// there lands outside the card: Tab or Page Down goes on elsewhere. A lone modifier moves nowhere: pressed outside it
// changes nothing, and pressed inside it says the person is here. Focus coming into the card (Shift+Tab back into it,
// whose keydown landed on the page) says so too. Focus landing elsewhere is not counted: it can land on the page itself
// with no move of the person's (the disabled button gives it up), and the person's own moves away are counted above.
// Once they have gone on, the answer landing never pulls focus back. Only the person's own input counts: the window's
// scroll event doesn't, since the browser scrolls by itself when the page changes height (an alert added or removed
// while the answer is out).
export function useMovedAway(busy, container) {
  const movedAway = useRef(false);
  useEffect(() => {
    if (!busy) return undefined;
    movedAway.current = false;
    const moved = event => {
      const inside = Boolean(container.current?.contains(event.target));
      if (event.type === "focusin" && !inside) return;
      if (event.type === "keydown" && MODIFIERS.has(event.key) && !inside) return;
      movedAway.current = !inside;
    };
    const events = ["pointerdown", "click", "wheel", "keydown", "touchmove", "focusin"];
    events.forEach(name => document.addEventListener(name, moved, { capture: true, passive: true }));
    return () => events.forEach(name => document.removeEventListener(name, moved, { capture: true }));
  }, [busy, container]);
  return movedAway;
}
