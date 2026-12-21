// The open chat on a desktop: a side panel beside the page, so the page stays in view and can still be used (it is
// not a dialog). Escape or Close Chat closes it, and with it the conversation. On a phone the chat has its own page
// instead (pages/AskStead.jsx).
import React, { useId } from "react";
import AssistantChat from "./AssistantChat";
import { useAssistantAvailability } from "./AssistantAvailability";
import ChatHeader from "./ChatHeader";

export default function AssistantPanel({ onClose }) {
  const titleId = useId();
  const { scope } = useAssistantAvailability();
  const onKeyDown = (event) => {
    if (event.key === "Escape") { event.stopPropagation(); onClose(); }
  };
  return (
    <aside aria-labelledby={titleId} onKeyDown={onKeyDown} data-testid="assistant-panel"
      className="flex h-screen w-[400px] max-w-[40vw] shrink-0 flex-col border-l border-equine-graphite/40 bg-equine-elevated text-equine-ink">
      <ChatHeader titleId={titleId} onClose={onClose} />
      <AssistantChat key={scope} onClose={onClose} />
    </aside>
  );
}
