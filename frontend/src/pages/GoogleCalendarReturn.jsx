import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { takeGoogleCalendarReturn } from "../lib/googleCalendarReturn";

const UNCONFIRMED = "Calendar setup was not confirmed. Check your connection in Lessons.";
const UNSIGNED = "Return to Lessons in the trainer workspace where you started this connection.";
const DENIED = "Google consent was declined. Return to Lessons to cancel the pending connection.";
const CHECK_CONSENT = "Google consent could not be confirmed. Check your Google Account permissions before a new connection.";
const CHECK_GOOGLE = "Calendar access stopped locally. Google revocation was not confirmed. Check your Google Account permissions.";
const CONFIRMED = "Your EquineSync Google calendar is connected.";

export default function GoogleCalendarReturn() {
  const { user, loading } = useAuth();
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  if (loading) return <main><p role="status">Checking your sign-in…</p></main>;
  return <CompleteReturn key={JSON.stringify([user?.id, user?.role, barn])} user={user} barn={barn} />;
}

function CompleteReturn({ user, barn }) {
  const operation = useRef(null);
  const [message, setMessage] = useState("Checking Calendar setup…");
  useEffect(() => {
    let here = true;
    if (!operation.current) {
      const payload = takeGoogleCalendarReturn();
      if (!user?.id || user.role !== "trainer" || !barn) {
        operation.current = Promise.resolve(UNSIGNED);
      } else if (!payload || payload.denied) {
        operation.current = Promise.resolve(payload?.denied ? DENIED : UNCONFIRMED);
      } else {
        operation.current = api.post("/calendar-sync/google/connect/complete", payload,
          { _expectedUser: user.id, _expectedBarn: barn }).then(({ data }) =>
          data?.connection?.id && data.connection.status === "connected" ? CONFIRMED : UNCONFIRMED,
          error => {
            const code = error?.response?.data?.detail?.code;
            if (code === "calendar_grant_unconfirmed") return CHECK_CONSENT;
            return code === "calendar_revocation_unconfirmed" ? CHECK_GOOGLE : UNCONFIRMED;
          });
      }
    }
    operation.current.then(result => { if (here) setMessage(result); });
    return () => { here = false; };
  }, [user?.id, user?.role, barn]);
  return <main className="p-6"><h1>Google Calendar</h1><p role="status">{message}</p>
    <a href="/lessons">Return to Lessons</a></main>;
}
