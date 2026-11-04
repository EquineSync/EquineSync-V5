import React from "react";
import { useAuth } from "../context/AuthContext";
import { OPERATIONAL_MESSAGING_ROLES, PARTICIPANT_MESSAGING_ROLES } from "../lib/participantInbox";
import Messaging from "./Messaging";
import ParticipantInbox from "./ParticipantInbox";
import Forbidden from "./Forbidden";
import { BroadcastsLink } from "./Broadcasts";

function MessagingForRole() {
  const { user } = useAuth();
  if (PARTICIPANT_MESSAGING_ROLES.includes(user?.role)) return <ParticipantInbox />;
  if (OPERATIONAL_MESSAGING_ROLES.includes(user?.role)) return <Messaging />;
  return <Forbidden />;
}

export default function MessagingEntry() {
  return <><BroadcastsLink /><MessagingForRole /></>;
}
