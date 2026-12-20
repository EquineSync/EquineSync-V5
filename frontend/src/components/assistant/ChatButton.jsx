// The in-app AI assistant's chat button: round, in a lower corner of every screen of the app's shell, with Stead's
// face. A tap opens the chat. A drag moves it: it follows the pointer while held and, on release, snaps to the side
// nearer the pointer (placement.js), so it never comes to rest over the bottom bar or the Add button. The arrow keys
// move it too, and the open chat has a control that does (WCAG 2.2, 2.5.7). Its side is never stored.
//
// The button carries the label and the action; Stead's face inside it keeps no name or handler of its own
// (Stead.jsx). Where lib/steadPolicy.js refuses the face, the button shows its label in words instead.
//
// Shown only when the account may ask (``available``, from the server), the chat is not already open, and the
// screen is not one that never shows it (hiddenRoutes.js).
import React, { useRef, useState } from "react";
import Stead from "../stead/Stead";
import { steadAllowed } from "../../lib/steadPolicy";
import useWriteQueueStatus from "../../hooks/useWriteQueueStatus";
import { OPEN_CHAT_LABEL } from "./assistantNames";
import { hidesChatButton } from "./hiddenRoutes";
import { dragOffset, isDrag, nearestSide } from "./placement";
import { useChatButtonPlacement } from "./ChatButtonPlacement";
import "./chat-button.css";

export const CHAT_BUTTON_SURFACE = "chat_button";
const FACE_SIZE = 36;

const BASE_CLASSES = [
  "inline-flex items-center justify-center rounded-full border border-equine-graphite/40 bg-equine-elevated",
  "text-equine-ink shadow-lg",
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-navy",
].join(" ");

export default function ChatButton({ available, open = false, onOpen, route, buttonRef }) {
  const { side, setSide } = useChatButtonPlacement();
  const writes = useWriteQueueStatus();
  // The press under way: where it began, the button's box at rest, and whether it has become a drag.
  const press = useRef(null);
  // A drag ends with the browser's click on the button; that click must not open the chat.
  const swallowClick = useRef(false);
  const [offset, setOffset] = useState(null);

  if (available !== true || open || hidesChatButton(route)) return null;

  const offline = typeof navigator !== "undefined" && navigator.onLine === false;
  const state = {
    loaded: true,
    offline,
    // Offline writes not yet saved, refused, or held for review: the face is not shown beside them.
    unsentWrites: writes.unsent,
    failedWrite: writes.failed,
    heldWrites: writes.held,
  };
  const face = steadAllowed({ surface: CHAT_BUTTON_SURFACE, route, state });

  const endPress = () => {
    press.current = null;
    setOffset(null);
  };
  const onPointerDown = (event) => {
    swallowClick.current = false;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    press.current = {
      id: event.pointerId, x: event.clientX, y: event.clientY,
      rect: event.currentTarget.getBoundingClientRect(), dragging: false,
    };
    try { event.currentTarget.setPointerCapture(event.pointerId); } catch { /* the press still works uncaptured */ }
  };
  const onPointerMove = (event) => {
    const current = press.current;
    if (!current || current.id !== event.pointerId) return;
    const dx = event.clientX - current.x;
    const dy = event.clientY - current.y;
    if (!current.dragging && !isDrag(dx, dy)) return;
    current.dragging = true;
    setOffset(dragOffset({ dx, dy, rect: current.rect, viewportWidth: window.innerWidth }));
  };
  const onPointerUp = (event) => {
    const current = press.current;
    if (!current || current.id !== event.pointerId) return;
    endPress();
    if (!current.dragging) return;           // a tap: the click that follows opens the chat
    swallowClick.current = true;
    setSide(nearestSide(event.clientX, window.innerWidth));
  };
  const onClick = () => {
    if (swallowClick.current) {
      swallowClick.current = false;
      return;
    }
    if (onOpen) onOpen();
  };
  const onKeyDown = (event) => {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      setSide(event.key === "ArrowLeft" ? "left" : "right");
    }
  };

  const classes = [
    "chat-button", `chat-button--${side}`, offset ? "chat-button--dragging" : "", BASE_CLASSES,
    face ? "h-14 w-14" : "min-h-[56px] px-5 font-semibold",
  ].filter(Boolean).join(" ");
  return (
    <button
      type="button"
      ref={buttonRef}
      data-testid="chat-button"
      data-side={side}
      aria-label={face ? OPEN_CHAT_LABEL : undefined}
      aria-keyshortcuts="ArrowLeft ArrowRight"
      className={classes}
      style={offset ? { transform: `translate(${offset.x}px, ${offset.y}px)` } : undefined}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={endPress}
      onLostPointerCapture={endPress}
      // The shell opens its menu on a swipe from the left edge (lib/edgeSwipe.js, on the document). A press on the
      // button is the button's, wherever it rests.
      onTouchStart={(event) => event.stopPropagation()}
      onClick={onClick}
      onKeyDown={onKeyDown}
    >
      {face ? <Stead surface={CHAT_BUTTON_SURFACE} route={route} state={state} size={FACE_SIZE} /> : OPEN_CHAT_LABEL}
    </button>
  );
}
