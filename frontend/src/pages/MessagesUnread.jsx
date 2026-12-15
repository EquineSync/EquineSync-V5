// FF-28-R001 Unread (inside COMMS_FEATURES=messages_navigation, with opened_state on too): /messaging/unread is the
// reader's own inbox, staff or participant, read as Unread (GET /messages?view=unread, GET /messages/inbox?view=unread):
// only what they were sent and haven't opened. Where Unread isn't offered, the address goes to /messaging.
import React from "react";
import { Navigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { activeBarn } from "../lib/api";
import { useMessageViews } from "../lib/messageViews";
import MessagingEntry from "./MessagingEntry";

export default function MessagesUnread() {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const { phase, views, retry } = useMessageViews(user, barn);
  if (phase === "asking") return <p role="status" className="text-[13px] text-equine-inkMuted">Checking…</p>;
  if (phase === "failed") {
    return (
      <div role="alert" className="text-[13px] text-equine-ink">
        Messages couldn't be checked.
        <button type="button" className="ml-2 underline min-h-[44px] min-w-[44px] px-2" onClick={retry}>Retry</button>
      </div>
    );
  }
  if (!views.includes("unread")) return <Navigate to="/messaging" replace />;
  return <MessagingEntry view="unread" />;
}
