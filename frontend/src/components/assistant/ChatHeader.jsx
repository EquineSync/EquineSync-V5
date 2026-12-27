// The top of the open chat, in the side panel and on the chat's page: its title, the control that moves the chat
// button to the other side without dragging it (WCAG 2.2, 2.5.7; the move is announced by ChatButtonPlacement.jsx),
// and, in the side panel, Close Chat.
import React from "react";
import { X } from "lucide-react";
import { useChatButtonPlacement } from "./ChatButtonPlacement";
import { CHAT_TITLE, CLOSE_CHAT_LABEL, MOVE_TO_LEFT_LABEL, MOVE_TO_RIGHT_LABEL } from "./assistantNames";

const CONTROL = "min-h-[44px] rounded-lg px-3 text-sm text-equine-ink underline focus-visible:outline "
  + "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-navy";

export default function ChatHeader({ titleId, level = "h2", onClose }) {
  const { side, moveToOtherSide } = useChatButtonPlacement();
  const Title = level;
  return (
    <div className="flex shrink-0 items-center justify-between gap-2 border-b border-equine-graphite/40 px-4 py-2">
      <Title id={titleId} className="font-display text-xl text-equine-ink">{CHAT_TITLE}</Title>
      <div className="flex items-center gap-1">
        <button type="button" onClick={moveToOtherSide} className={CONTROL} data-testid="chat-move-button">
          {side === "left" ? MOVE_TO_RIGHT_LABEL : MOVE_TO_LEFT_LABEL}
        </button>
        {onClose && (
          <button type="button" onClick={onClose} aria-label={CLOSE_CHAT_LABEL} data-testid="chat-close"
            className="size-11 flex items-center justify-center rounded-lg text-equine-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-navy">
            <X aria-hidden="true" />
          </button>
        )}
      </div>
    </div>
  );
}
