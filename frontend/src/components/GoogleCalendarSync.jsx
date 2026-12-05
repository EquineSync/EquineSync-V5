import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { STAGING_ORIGIN } from "../lib/googleCalendarReturn";
import { Card } from "./Primitives";

const CONNECTION = "/calendar-sync/google/connection";
const CONNECTION_MESSAGES = {
  connected: "Connected to your dedicated EquineSync calendar. Lesson syncing is not active in this pilot.",
  pending: "Google consent is still pending. Cancel setup if you want to start again.",
  disconnecting: "Calendar sync stopped. You can retry disconnect to check Google’s revocation.",
  needs_disconnect: "Setup could not be confirmed. Disconnect before trying again.",
  cleanup_unconfirmed: "Calendar sync stopped. Retry disconnect to ask Google to revoke the stored grant.",
};

function googleConsentUrl(value) {
  const url = new URL(value);
  if (url.origin !== "https://accounts.google.com" || url.username || url.password ||
      url.pathname !== "/o/oauth2/v2/auth") {
    throw new Error("Unexpected Google consent address");
  }
  return url.href;
}

export default function GoogleCalendarSync({ scope, cleanupOnly = false, openConsent = url => window.location.assign(url) }) {
  const [status, setStatus] = useState(null);
  const hadStatus = useRef(false);
  const [busy, setBusy] = useState(false);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const [message, setMessage] = useState("");
  const [readVersion, setReadVersion] = useState(0);
  const [mustCheck, setMustCheck] = useState(false);
  const pending = useRef(false);
  const { capture, requestConfig } = scope;

  useEffect(() => {
    const current = capture();
    let mounted = true;
    api.get(CONNECTION, requestConfig).then(({ data }) => {
      if (mounted && current()) {
        hadStatus.current = data?.available === true || Boolean(data?.connection);
        setStatus(data);
        setMustCheck(false);
      }
    }).catch(error => {
      if (!mounted || !current()) return;
      const refused = [401, 403, 404].includes(error?.response?.status);
      const retry = !refused && (hadStatus.current || window.location.origin === STAGING_ORIGIN);
      setMustCheck(retry);
      if (!retry) { hadStatus.current = false; setStatus(null); setMessage(""); }
      else setStatus(previous => previous || {});
    });
    return () => { mounted = false; };
  }, [capture, requestConfig, readVersion]);

  const act = async (operation) => {
    if (pending.current || scope.locked || mustCheck) return;
    const current = capture();
    pending.current = true;
    setBusy(true);
    setMessage("");
    try {
      if (operation === "connect") {
        const { data } = await api.post("/calendar-sync/google/connect/start", {}, requestConfig);
        if (current()) openConsent(googleConsentUrl(data?.authorize_url));
      } else {
        const headers = { ...requestConfig.headers, "If-Match": status.connection.id };
        if (operation === "acknowledge") headers["X-Calendar-Acknowledgement"] = status.connection.acknowledgement_id;
        const { data } = await api.delete(CONNECTION, { ...requestConfig, headers });
        if (!current()) return;
        if (data?.disconnected !== true) throw new Error("Disconnect was not confirmed");
        setConfirmDisconnect(false);
        setMustCheck(true);
        setReadVersion(version => version + 1);
        if (operation === "acknowledge") setMessage("Calendar result acknowledged.");
        else if (data.cancelled_before_exchange === true) setMessage("Google Calendar setup canceled before connection.");
        else if (data.revocation_confirmed) setMessage("Google Calendar disconnected.");
        else setMessage("Calendar sync stopped. Google’s revocation could not be confirmed. Check the app in your Google Account permissions.");
      }
    } catch (error) {
      if (!current()) return;
      if ([401, 403, 404].includes(error?.response?.status)) setStatus(null);
      else {
        if (operation === "acknowledge") setMessage("Could not confirm the acknowledgment. Check the calendar result again.");
        else setMessage(operation === "connect" ? "Could not start Google Calendar consent. Try again." :
          "Could not confirm the disconnect. Check the connection and try again.");
        setConfirmDisconnect(false);
        setMustCheck(true);
        setReadVersion(version => version + 1);
      }
    } finally {
      pending.current = false;
      if (current()) setBusy(false);
    }
  };

  if (!status || scope.locked || (!mustCheck && !status.connection && !message && (cleanupOnly || !status.available))) return null;
  const pendingConsent = status.connection?.status === "pending";
  return (
    <Card className="mb-6">
      <section aria-label="Google Calendar sync" className="space-y-2">
        <h2 className="font-semibold">Google Calendar sync</h2>
        {status.connection?.calendar_may_exist && (
          <p>Google may have created a calendar. Check your Google calendars before clearing this setup.</p>
        )}
        {mustCheck || status.connection?.status === "awaiting_calendar" || (status.connection?.status === "cleanup_unconfirmed" && !status.connection.can_retry_disconnect) ||
          (status.connection?.status === "disconnecting" && !status.connection.can_retry_disconnect) ? (
          <>
            <p>{status.connection?.status === "cleanup_unconfirmed"
              ? "Calendar sync stopped. Google’s revocation could not be confirmed. Check the app in your Google Account permissions."
              : status.connection?.status === "awaiting_calendar"
                ? "Calendar access has stopped. The creation result is pending. If it stays pending, contact staging support."
                : "Check the current Google Calendar connection before continuing."}</p>
            <button type="button" className="btn-secondary" onClick={() => setReadVersion(version => version + 1)}>
              Check connection
            </button>
          </>
        ) : status.connection ? (
          <>
            {!status.connection.acknowledgement_id && (
              <p>{CONNECTION_MESSAGES[status.connection.status] || CONNECTION_MESSAGES.needs_disconnect}</p>
            )}
            {status.connection.acknowledgement_id ? (
              <button type="button" className="btn-secondary" disabled={busy} onClick={() => act("acknowledge")}>
                Acknowledge calendar result
              </button>
            ) : confirmDisconnect ? (
              <>
                <p>{pendingConsent ? "Cancel this Google Calendar setup?" :
                  "Disconnect to remove EquineSync’s access. Your Google calendar and its events will stay."}</p>
                <button type="button" className="btn-secondary" disabled={busy} onClick={() => act("disconnect")}>
                  {pendingConsent ? "Confirm cancellation" : "Confirm disconnect"}
                </button>
                <button type="button" className="btn-secondary" disabled={busy} onClick={() => setConfirmDisconnect(false)}>
                  {pendingConsent ? "Keep setup" : "Keep connection"}
                </button>
              </>
            ) : (
                <button type="button" className="btn-secondary" onClick={() => setConfirmDisconnect(true)}>
                  {pendingConsent ? "Cancel Google Calendar setup" : "Disconnect Google Calendar"}
                </button>
            )}
          </>
        ) : status.available && !cleanupOnly && (
          <>
            <p>Connect a dedicated Google calendar for your EquineSync lessons.</p>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => act("connect")}>
              Connect Google Calendar
            </button>
          </>
        )}
        {message && <p role="status">{message}</p>}
      </section>
    </Card>
  );
}
