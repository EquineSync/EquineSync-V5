import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api, sessionIdentity, subscribeAuthorityChanges } from "../lib/api";
import { takeGoogleCalendarReturn } from "../lib/googleCalendarReturn";

const UNCONFIRMED = "Calendar setup was not confirmed. Check your connection in Lessons.";
const UNSIGNED = "Return to Lessons in the trainer workspace where you started this connection.";
const DENIED = "Google consent was declined. Return to Lessons to cancel the pending connection.";
const CHECK_CONSENT = "Google consent could not be confirmed. Check your Google Account permissions before a new connection.";
const CHECK_GOOGLE = "Calendar access stopped locally. Google revocation was not confirmed. Check your Google Account permissions.";
const CHECK_RESULT = "Calendar creation could not be recorded. Contact staging support to check this connection.";
const CONFIRMED = "Your EquineSync Google calendar is connected.";

function confirmed(data) {
  return data?.connection?.id && data.connection.status === "connected";
}

function finishReturn(userId, role, barn, config, payload) {
  if (!userId || role !== "trainer" || !barn) return Promise.resolve(UNSIGNED);
  if (!payload || payload.denied) return Promise.resolve(payload?.denied ? DENIED : UNCONFIRMED);
  return api.post("/calendar-sync/google/connect/complete", payload, config).then(
    ({data}) => confirmed(data) ? CONFIRMED : UNCONFIRMED,
    error => {
      const code = error?.response?.data?.detail?.code;
      if (code === "calendar_grant_unconfirmed") return CHECK_CONSENT;
      if (code === "calendar_revocation_unconfirmed") return CHECK_GOOGLE;
      if (code === "calendar_result_unconfirmed") return CHECK_RESULT;
      return UNCONFIRMED;
    });
}

export default function GoogleCalendarReturn() {
  const { user, loading } = useAuth();
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  const scope = JSON.stringify([user?.id, user?.role, barn]);
  // Route lifetime only. The promise resolves to display text; the one-time code is consumed at dispatch.
  const operation = useRef(null);
  useEffect(() => subscribeAuthorityChanges(() => {
    if (operation.current && sessionIdentity.boundUser() !== operation.current.userId) {
      operation.current = null;
    }
  }), []);
  useEffect(() => {
    if (loading && operation.current) operation.current.revalidating = true;
  }, [loading]);
  if (loading) return <main><p role="status">Checking your sign-in…</p></main>;
  return <CompleteReturn key={scope} operation={operation} scope={scope} userId={user?.id} role={user?.role} barn={barn} />;
}

function CompleteReturn({ userId, role, barn, scope, operation }) {
  const [message, setMessage] = useState("Checking Calendar setup…");
  useEffect(() => {
    let here = true;
    const config = { _expectedUser: userId, _expectedBarn: barn };
    if (operation.current?.scope !== scope) {
      const payload = takeGoogleCalendarReturn();
      operation.current = {scope, userId, submitted: Boolean(userId && role === "trainer" && barn && payload?.code),
        promise: finishReturn(userId, role, barn, config, payload)};
    }
    const attempt = operation.current;
    attempt.promise.then(async result => {
      if (!here || operation.current !== attempt) return;
      // The API can discard an in-flight response during an identity recheck. A fresh, scoped
      // status read describes the current connection without replaying an authorization code.
      if (result === UNCONFIRMED && attempt.submitted && attempt.revalidating) {
        try {
          const {data} = await api.get("/calendar-sync/google/connection", config);
          if (confirmed(data)) result = "Your current EquineSync Google calendar is connected.";
        } catch { /* Keep the neutral status when the authorized read is unavailable. */ }
      }
      if (here && operation.current === attempt) setMessage(result);
    });
    return () => { here = false; };
  }, [scope, userId, role, barn, operation]);
  return <main className="p-6"><h1>Google Calendar</h1><p role="status">{message}</p>
    <a href="/lessons">Return to Lessons</a></main>;
}
