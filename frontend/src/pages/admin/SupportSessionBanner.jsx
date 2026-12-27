import React, { createContext, useContext, useLayoutEffect } from "react";

/**
 * FF-42-R004 (bounded support mode): a session bar on every admin page that says when this privileged session
 * ends and how to end it now. Only the Assist pages call themselves support access: they are read-only and every
 * read there needs a reason and an audit row. The other admin pages change things (billing resync and payout
 * holds, suspend and reactivate, facility edits, editor commands), so they carry no label that claims otherwise.
 *
 * - The end time is the server's: /admin/portal/health reports `session.expires_at` from the privileged-session
 *   row (the earlier of 30 minutes after the last privileged action and 12 hours after sign-in). The browser
 *   never computes it; it is shown in the operator's local time with its zone. When that time comes the shell
 *   asks the server again rather than leaving a past time up.
 * - A session lasts at most 12 hours, so it ends today or the next day. When it does not end today the weekday
 *   is named ("Session ends Saturday at 1:15 AM CST"), so a time after midnight is not read as tonight's.
 * - Once the server refuses the poll, the time is replaced by "Session ended: sign in again" and a way to do it.
 * - End Session is the ordinary sign-out (AuthContext.logout), which revokes the refresh token and the
 *   privileged-session row on the server.
 * - A person opened in Assist is named with the reason (and case reference) sent with that read.
 */
export const SupportSubjectContext = createContext(null);

// A page opened for one person names them here; `subject` null clears it. The page's own reason for the read
// is passed in, as it was sent, so a later edit to the reason box does not change what the banner says. A layout
// effect, so the banner changes in the same paint as the page: no frame shows one record under another's name.
export function useSupportSubject(subject) {
  const setSubject = useContext(SupportSubjectContext);
  const key = subject ? `${subject.name}\u0000${subject.reason}\u0000${subject.caseRef || ""}` : "";
  useLayoutEffect(() => {
    if (!setSubject) return undefined;
    setSubject(subject || null);
    return () => setSubject(null);
    // `key` holds every field the banner shows.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setSubject, key]);
}

export const ASSIST_PATH = "/admin/portal/assist";
export const isAssistPath = (pathname) => pathname === ASSIST_PATH || Boolean(pathname?.startsWith(`${ASSIST_PATH}/`));

export const localTimeWithZone = (iso, timeZone) =>
  new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZoneName: "short", timeZone });

// Both days are the operator's local days, in the zone the time is shown in. On screen `timeZone` is unset (the
// browser's zone); a test passes one so the comparison is checked in a zone other than the test runner's. The
// sentence is English, so the weekday is English too, whatever language the browser is set to.
const localDay = (date, timeZone) => date.toLocaleDateString([], { year: "numeric", month: "numeric", day: "numeric", timeZone });
export const sessionEndsText = (iso, now = new Date(), timeZone = undefined) => {
  const end = new Date(iso);
  const day = localDay(end, timeZone) === localDay(now, timeZone) ? "" : `${end.toLocaleDateString("en-US", { weekday: "long", timeZone })} `;
  return `Session ends ${day}at ${localTimeWithZone(iso, timeZone)}`;
};

function EndsAt({ session, checking, readFailedAt }) {
  if (checking) {
    return <span data-testid="admin-support-ends-checking">Session time is up: checking with the server.</span>;
  }
  if (!session?.expires_at) {
    return (
      <span data-testid="admin-support-ends-unknown">
        {readFailedAt ? "Session end time unknown: the server could not be read." : "Session end time not read yet."}
      </span>
    );
  }
  const why = session.ends_by === "absolute" ? "12 hours after sign-in" : "30 minutes after your last action";
  return (
    <span data-testid="admin-support-ends" data-expires-at={session.expires_at}>
      {sessionEndsText(session.expires_at)} ({why}).
    </span>
  );
}

export default function SupportSessionBanner({ pathname, session, checking, ended, readFailedAt, subject, onEndSession, busy, error }) {
  const assist = isAssistPath(pathname);
  const button = (label, testId) => (
    <button type="button" onClick={onEndSession} disabled={busy} data-testid={testId}
            className="ml-auto rounded-full border border-equinesync-graphite/30 px-3 py-1 text-[14px] text-equinesync-graphite disabled:opacity-60">
      {label}
    </button>
  );
  return (
    <div role="region" aria-label="Admin session" data-testid="admin-support-banner"
         className="border-b border-equinesync-graphite/15 bg-equinesync-frost px-6 py-2 text-[14px] text-equinesync-graphite">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {assist && <span className="font-medium" data-testid="admin-support-read-only">Support access: read-only. Every read is audited.</span>}
        {ended ? (
          <>
            <span className="font-medium" data-testid="admin-support-ended">Session ended: sign in again</span>
            {button(busy ? "Ending This Sign-In…" : "Sign In Again", "admin-support-sign-in-again")}
          </>
        ) : (
          <>
            <EndsAt session={session} checking={checking} readFailedAt={readFailedAt} />
            {button(busy ? "Ending Session…" : "End Session", "admin-support-end-session")}
          </>
        )}
      </div>
      {assist && subject && !ended && (
        <div className="mt-1" data-testid="admin-support-subject">
          Viewing <span className="font-medium">{subject.name}</span>. Reason given: {subject.reason}
          {subject.caseRef ? ` (case ${subject.caseRef})` : ""}.
        </div>
      )}
      {error && <div role="alert" data-testid="admin-support-end-session-error" className="mt-1 font-medium">{error}</div>}
    </div>
  );
}
