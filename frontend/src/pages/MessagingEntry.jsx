import React from "react";
import { useAuth } from "../context/AuthContext";
import { OPERATIONAL_MESSAGING_ROLES, PARTICIPANT_MESSAGING_ROLES } from "../lib/participantInbox";
import Messaging from "./Messaging";
import ParticipantInbox from "./ParticipantInbox";
import Forbidden from "./Forbidden";
import { BroadcastsLink } from "./Broadcasts";

// `view` (FF-28-R001 Unread): "unread" reads the inbox as Unread; undefined is the inbox as before.
function MessagingForRole({ view }) {
  const { user } = useAuth();
  if (PARTICIPANT_MESSAGING_ROLES.includes(user?.role)) return <ParticipantInbox view={view} />;
  if (OPERATIONAL_MESSAGING_ROLES.includes(user?.role)) return <Messaging view={view} />;
  return <Forbidden />;
}

export default function MessagingEntry({ view } = {}) {
  return <><BroadcastsLink /><MessagingForRole view={view} /></>;
}
