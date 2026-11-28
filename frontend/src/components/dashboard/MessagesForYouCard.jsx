import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { api } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { readFailure } from "../../lib/readFailure";
import { barnTime } from "../../lib/barnTime";
import { Card } from "../Primitives";
import SignInAgain from "../SignInAgain";

// FF-01-R003 (R003-3), the lead (23 Nov 2026), SQ3: this person's messages in this barn not yet acknowledged (GET
// /messages/unread-summary, one fence with GET /messages; core/message_summary). Acknowledgment is the only read state
// the app has, so the line says exactly what it counts and never "unread". A failed or malformed read says
// "Unavailable" with the time it was tried, never 0.
const isRecord = (row) => Boolean(row) && typeof row === "object" && !Array.isArray(row);
// A count is never shown without when it was read: an as-of that is a time, never a date alone or other text.
const isTime = (value) => typeof value === "string" && value.includes("T") && !Number.isNaN(Date.parse(value));
// A subject is text or absent ("Message" stands in); anything else is a read gone wrong, never a card that breaks.
const isLatest = (row) => isRecord(row) && (row.subject == null || typeof row.subject === "string");
const valid = (data) => isRecord(data) && Number.isInteger(data.count) && data.count >= 0 && Array.isArray(data.latest)
  && data.latest.every(isLatest) && isTime(data.as_of);
const TIME = { hour: "numeric", minute: "2-digit" };

// timezone: the barn's, when the screen has read it (the barn's day read), so the as-of is said in barn time.
export default function MessagesForYouCard({ timezone }) {
  // loading | answered (data) | failed (at, retrying) | refused | signedOut
  const [read, setRead] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const { capture, requestConfig } = useOperationalContext(() => setRead({ status: "loading" }));
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  useEffect(() => {
    const current = capture();
    setRead((previous) => (previous.status === "failed" ? { ...previous, retrying: true } : { status: "loading" }));
    api.get("/messages/unread-summary", requestConfig)
      .then((response) => {
        if (!current()) return;
        setRead(valid(response?.data) ? { status: "answered", data: response.data } : { status: "failed", at: new Date().toISOString() });
      })
      .catch((error) => {
        if (!current()) return;
        // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 means the sign-in has ended. What the card showed is
        // cleared (no count line, no "Checked" time, no Try again) and it says to sign in again.
        const kind = readFailure(error);
        if (kind === "signedOut") { setRead({ status: "signedOut" }); return; }
        setRead(kind === "refused" ? { status: "refused" } : { status: "failed", at: new Date().toISOString() });
      });
  }, [capture, requestConfig, attempt]);

  if (read.status === "refused") return null;
  const answered = read.status === "answered" ? read.data : null;
  const asOf = answered ? answered.as_of : read.status === "failed" ? read.at : null;
  return (
    <Card hover={false} data-testid="messages-for-you-card">
      <div className="flex items-center justify-between gap-3 mb-4">
        <div className="label-eyebrow">Messages</div>
        <Link to="/messaging" className="text-[12px] text-equine-inkMuted hover:text-equine-ivory inline-flex items-center gap-1">
          Open Messages <ArrowRight className="w-3 h-3" />
        </Link>
      </div>
      {read.status === "loading" && <p role="status" className="text-[13px] text-equine-inkMuted">Checking your messages…</p>}
      {read.status === "signedOut" && <SignInAgain testid="messages-for-you" />}
      {read.status !== "loading" && read.status !== "signedOut" && (
        <p className="text-[14px] text-equine-ivory" data-testid="messages-for-you-count">
          Messages to you not yet acknowledged: {answered ? answered.count : "Unavailable"}
        </p>
      )}
      {read.status === "failed" && (
        <button type="button" className="btn-secondary min-h-[44px] mt-2" onClick={retry} disabled={read.retrying}>
          {read.retrying ? "Trying again…" : "Try again"}
        </button>
      )}
      {answered && answered.latest.length > 0 && (
        <ul className="mt-2 space-y-1">
          {answered.latest.map((row) => (
            <li key={row.id} className="text-[12.5px] text-equine-inkMuted truncate" data-testid={`messages-for-you-subject-${row.id}`}>
              {row.subject || "Message"}
            </li>
          ))}
        </ul>
      )}
      {asOf && (
        <p className="mt-3 text-[11.5px] text-equine-inkMuted" data-testid="messages-for-you-as-of">
          {answered ? "As of" : "Checked"} <time dateTime={asOf}>{barnTime(asOf, timezone, TIME, "")}</time>
        </p>
      )}
    </Card>
  );
}
