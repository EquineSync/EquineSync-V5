// The open chat on a desktop: a side panel beside the page, so the page stays in view and can still be used (it is
// not a dialog). Escape or Close Chat closes it, and with it the conversation. On a phone the chat has its own page
// instead (pages/AskStead.jsx).
//
// The panel sits beside the page, outside the shell's guard around it (PageBoundary.jsx), so it has its own: a chat
// that throws while rendering says so under the header, and the page and Close Chat still work. Try Again starts a
// new chat, since the conversation was only in the one that failed. If the person was in the chat, it takes the focus
// that went with it, so Escape still closes the panel; anywhere else on the page, their place is left alone.
import React, { useEffect, useId, useRef } from "react";
import AssistantChat from "./AssistantChat";
import { useAssistantAvailability } from "./AssistantAvailability";
import ChatHeader from "./ChatHeader";
import { CHAT_PROBLEM, TRY_AGAIN_LABEL } from "./assistantNames";
import WidgetBoundary from "../WidgetBoundary";

function ChatProblem({ onRetry }) {
  const retry = useRef(null);
  // The box or button that had focus is gone, so the browser has put it on the page's body. (A click on plain page text
  // does too, so that person counts as in the chat.)
  useEffect(() => { if (document.activeElement === document.body) retry.current?.focus(); }, []);
  return (
    <div role="alert" className="px-4 py-6 text-equine-clay" data-testid="assistant-problem">
      <p>{CHAT_PROBLEM}</p>
      {/* Not every press of a button focuses it, and the new chat takes the focus from here. */}
      <button type="button" ref={retry} className="btn-secondary mt-4 min-h-[44px] text-sm"
        onClick={() => { retry.current?.focus(); onRetry(); }}>
        {TRY_AGAIN_LABEL}
      </button>
    </div>
  );
}

export default function AssistantPanel({ onClose }) {
  const titleId = useId();
  const { scope } = useAssistantAvailability();
  const onKeyDown = (event) => {
    if (event.key === "Escape") { event.stopPropagation(); onClose(); }
  };
  return (
    <aside aria-labelledby={titleId} onKeyDown={onKeyDown} data-testid="assistant-panel"
      className="flex h-screen w-[400px] max-w-[40vw] shrink-0 flex-col border-l border-equine-graphite/40 bg-equine-surface text-equine-ink">
      <ChatHeader titleId={titleId} onClose={onClose} />
      <WidgetBoundary key={scope} name="The chat" notice={(retry) => <ChatProblem onRetry={retry} />}>
        <AssistantChat onClose={onClose} />
      </WidgetBoundary>
    </aside>
  );
}
