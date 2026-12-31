import React from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { barnTaskTime, barnTime, CLOCK_TIME } from "../../lib/barnTime";
import { Card, StatusPill } from "../Primitives";
import SignInAgain from "../SignInAgain";
import { DUE_STATE } from "./SmallCards";
import { assignedOlderLine, olderNotShown } from "../../lib/earlierDaysNotShown";

// FF-01-R003 (R003-3), the lead (23 Nov 2026, 06:40Z), SQ1: "Assigned to you" from GET /tasks/today, the viewer's own
// rows with derived status (task_engine._derive_status). The read is the barn's day (FD-27 fenced on the server; read
// once by hooks/useBarnToday), so the count of the rest comes from the same read. A read that fails, or answers in the
// wrong shape, says so; it never reads as "nothing assigned". A refused read hides the card.
const SHOWN = 5;
const CLOSED = ["completed", "skipped", "cancelled"];
// The watch's rule (core/watch_glance.py, FF-48-R004, #682): an informational task is never overdue, due or next. Today
// files it in its own group; here it says so in words and comes after the work.
const informational = (task) => task.priority === "informational";
const FOR_INFORMATION = { label: "For information", tone: "neutral" };
const rank = (task) => (informational(task) ? 3 : task.status === "overdue" ? 0 : task.status === "scheduled" ? 2 : 1);
const isRecord = (row) => Boolean(row) && typeof row === "object" && !Array.isArray(row);
// A row the card can say: its own id and its derived status. One without them is a read gone wrong, never "nothing".
const isTask = (row) => isRecord(row) && typeof row.id === "string" && row.id.length > 0
  && typeof row.status === "string" && row.status.length > 0;

export const assignedRows = (data, userId) => {
  if (!isRecord(data) || !isRecord(data.groups)) throw new Error("Today's work unavailable");
  const rows = Object.values(data.groups).flatMap((group) => {
    if (!Array.isArray(group) || !group.every(isTask)) throw new Error("Today's work unavailable");
    return group;
  });
  return rows
    .filter((task) => Boolean(userId) && task.assignee_user_id === userId && !CLOSED.includes(task.status))
    .sort((a, b) => rank(a) - rank(b) || String(a.scheduled_at || "").localeCompare(String(b.scheduled_at || "")));
};

export default function AssignedToYouCard({ today, userId, onRetry }) {
  if (today.status === "refused") return null;
  let rows = null;
  if (today.status === "answered") {
    try { rows = assignedRows(today.data, userId); } catch { rows = null; }
  }
  const failed = today.status === "failed" || (today.status === "answered" && rows === null);
  const shown = rows || [];
  return (
    <Card hover={false} data-testid="assigned-to-you-card">
      <div className="flex items-center justify-between gap-3 mb-4">
        <div className="label-eyebrow">Assigned to you</div>
        <Link to="/today" className="text-sm text-equine-inkMuted hover:text-equine-ivory inline-flex items-center gap-1">
          Open Today's Tasks <ArrowRight className="w-3 h-3" />
        </Link>
      </div>
      {today.status === "loading" && <p role="status" className="text-sm text-equine-inkMuted">Checking your tasks…</p>}
      {failed && (
        <div role="alert" className="text-sm text-equine-clay flex items-center gap-3 flex-wrap">
          <span>Your tasks could not be loaded. Check your connection before assuming there are none.</span>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry} disabled={today.retrying}>
            {today.retrying ? "Trying again…" : "Try again"}
          </button>
        </div>
      )}
      {/* FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 on the barn's day read means the sign-in has ended. The
          rows and the "Checked" time are gone with the read, and the card says to sign in again. */}
      {today.status === "signedOut" && <SignInAgain testid="assigned" />}
      {rows && rows.length === 0 && <p className="text-sm text-equine-inkMuted">Nothing assigned to you today.</p>}
      {shown.length > 0 && (
        <ul className="space-y-2">
          {shown.slice(0, SHOWN).map((task) => {
            const due = informational(task) ? FOR_INFORMATION : DUE_STATE[task.status] || DUE_STATE.open;
            return (
              <li key={task.id} data-testid={`assigned-task-${task.id}`} className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[15px] text-equine-ivory break-words">{task.title || "Task"}</div>
                  <div className="text-sm text-equine-inkMuted">
                    {barnTaskTime(task.scheduled_at, today.data.timezone, today.data.local_date)}
                  </div>
                </div>
                <StatusPill tone={due.tone}>{due.label}</StatusPill>
              </li>
            );
          })}
        </ul>
      )}
      {shown.length > SHOWN && (
        <p className="mt-2 text-sm text-equine-inkMuted" data-testid="assigned-more">
          and {shown.length - SHOWN} more assigned to you
        </p>
      )}
      {/* G-062: the rows come from the day's read, which past 500 open tasks from earlier days leaves the oldest out. The
          figure is the barn's: the read doesn't say whose they are. */}
      {rows && olderNotShown(today.data) > 0 && (
        <p className="mt-2 text-sm text-equine-inkMuted" data-testid="assigned-older-not-shown">
          {assignedOlderLine(olderNotShown(today.data))}
        </p>
      )}
      {/* When it was read, or tried: a failed read keeps its time while it is tried again. */}
      {(rows || failed) && today.at && (
        <p className="mt-3 text-sm text-equine-inkMuted" data-testid="assigned-as-of">
          Checked <time dateTime={today.at}>{barnTime(today.at, today.data?.timezone, CLOCK_TIME, "")}</time>
        </p>
      )}
    </Card>
  );
}
