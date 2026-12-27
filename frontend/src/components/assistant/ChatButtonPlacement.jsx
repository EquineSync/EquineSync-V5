// The chat button's side, shared by the button (a drag, or the arrow keys) and the open chat (its move control, so
// the button can be moved without dragging: WCAG 2.2, 2.5.7). Held in memory by the app's shell: nothing is stored,
// so the button is back at the lower right each time the app opens.
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { DEFAULT_SIDE, isSide, otherSide } from "./placement";
import { MOVED_TO_LEFT, MOVED_TO_RIGHT } from "./assistantNames";

const Placement = createContext(null);

export function ChatButtonPlacementProvider({ children }) {
  const [side, setSideState] = useState(DEFAULT_SIDE);
  // Said after each move by the live region below; empty until the button first moves. Compared with the
  // side last announced, so a render that changes nothing says nothing.
  const [announcement, setAnnouncement] = useState("");
  const announced = useRef(DEFAULT_SIDE);
  useEffect(() => {
    if (announced.current === side) return;
    announced.current = side;
    setAnnouncement(side === "left" ? MOVED_TO_LEFT : MOVED_TO_RIGHT);
  }, [side]);
  const setSide = useCallback((next) => { if (isSide(next)) setSideState(next); }, []);
  const moveToOtherSide = useCallback(() => setSideState(otherSide), []);
  const value = useMemo(() => ({ side, setSide, moveToOtherSide }), [side, setSide, moveToOtherSide]);
  // The region is here, not in the button, so it is in the page before a move and stays while the chat is open,
  // which hides the button: a move from the chat's own control is heard too.
  return (
    <Placement.Provider value={value}>
      {children}
      <p role="status" aria-live="polite" className="sr-only" data-testid="chat-button-moved">{announcement}</p>
    </Placement.Provider>
  );
}

// Outside the provider the button still works, at its default side, and moving it does nothing.
const FIXED = Object.freeze({ side: DEFAULT_SIDE, setSide: () => {}, moveToOtherSide: () => {} });

export function useChatButtonPlacement() {
  return useContext(Placement) || FIXED;
}
