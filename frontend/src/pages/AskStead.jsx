// Ask Stead: the in-app AI assistant's chat as a page of its own (/assistant). A phone opens it from the chat button,
// full screen; on a desktop the button opens the side panel instead (components/assistant/AssistantDock.jsx), and this
// page is there for a direct link. Close Chat goes back to the screen the chat was opened from.
//
// What the page shows is the server's answer to the availability read: the chat when the account may use the
// assistant, the server's own words when it refuses (with the plan page for a person who can choose a plan), and a
// plain sentence when the assistant is not on this account.
import React, { useId } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import AssistantChat from "../components/assistant/AssistantChat";
import { useAssistantAvailability } from "../components/assistant/AssistantAvailability";
import ChatHeader from "../components/assistant/ChatHeader";
import { NOT_AVAILABLE_HERE, PLAN_PATH } from "../components/assistant/assistantApi";
import { CHOOSE_PLAN_LABEL } from "../components/assistant/assistantNames";

export const LOADING = "Checking whether the AI assistant is available…";

function Notice({ refusal }) {
  return (
    <div className="px-4 py-6 text-equine-ink" data-testid="assistant-page-notice">
      <p role={refusal ? "alert" : undefined}>{refusal?.message || NOT_AVAILABLE_HERE}</p>
      {refusal?.choosePlan && (
        <Link to={PLAN_PATH} className="btn-secondary mt-4 inline-flex items-center text-sm" data-testid="assistant-choose-plan">
          {CHOOSE_PLAN_LABEL}
        </Link>
      )}
    </div>
  );
}

export default function AskStead() {
  const availability = useAssistantAvailability();
  const navigate = useNavigate();
  const location = useLocation();
  const titleId = useId();
  // Back to where the chat was opened; a page opened by a link alone goes to the dashboard.
  const close = () => (location.key && location.key !== "default" ? navigate(-1) : navigate("/dashboard"));

  let body;
  if (availability.status === "ready") body = <AssistantChat key={availability.scope} onClose={close} />;
  else if (availability.status === "loading") body = <p className="px-4 py-6 text-equine-inkMuted" role="status">{LOADING}</p>;
  else body = <Notice refusal={availability.status === "refused" ? availability.refusal : null} />;

  return (
    <section aria-labelledby={titleId} data-testid="assistant-page"
      className="mx-auto flex h-full min-h-[24rem] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-equine-graphite/40 bg-equine-elevated">
      <ChatHeader titleId={titleId} level="h1" onClose={close} />
      {body}
    </section>
  );
}
