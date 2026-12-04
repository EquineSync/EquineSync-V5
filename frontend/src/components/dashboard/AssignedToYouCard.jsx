import React from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { barnDate, barnTime } from "../../lib/barnTime";
import { Card, StatusPill } from "../Primitives";
import SignInAgain from "../SignInAgain";
import { DUE_STATE } from "./SmallCards";

// FF-01-R003 (R003-3), the lead (23 Nov 2026, 06:40Z), SQ1: "Assigned to you" from GET /tasks/today, the viewer's own
// rows with derived status (task_engine._derive_status). The read is the barn's day (FD-27 fenced on the server; read
// once by hooks/useBarnToday), so the count of the rest comes from the same read. A read that fails, or answers in the
// wrong shape, says so; it never reads as "nothing assigned". A refused read hides the card.
const SHOWN = 5;
const CLOSED = ["completed", "skipped", "cancelled"];
const TIME = { hour: "numeric", minute: "2-digit" };
// A task overdue from an earlier day names its date, so it never reads as today's.
const DAY_AND_TIME = { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
const rank = (task) => (task.status === "overdue" ? 0 : task.status === "scheduled" ? 2 : 1);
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
        <Link to="/today" className="text-[12px] text-equine-inkMuted hover:text-equine-ivory inline-flex items-center gap-1">
          Open Today <ArrowRight className="w-3 h-3" />
        </Link>
      </div>
      {today.status === "loading" && <p role="status" className="text-[13px] text-equine-inkMuted">Checking your tasks…</p>}
      {failed && (
        <div role="alert" className="text-[13px] text-equine-clay flex items-center gap-3 flex-wrap">
          <span>Your tasks could not be loaded. Check your connection before assuming there are none.</span>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry} disabled={today.retrying}>
            {today.retrying ? "Trying again…" : "Try again"}
          </button>
        </div>
      )}
      {/* FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 on the barn's day read means the sign-in has ended. The
          rows and the "Checked" time are gone with the read, and the card says to sign in again. */}
      {today.status === "signedOut" && <SignInAgain testid="assigned" />}
      {rows && rows.length === 0 && <p className="text-[13px] text-equine-inkMuted">Nothing assigned to you today.</p>}
      {shown.length > 0 && (
        <ul className="space-y-2">
          {shown.slice(0, SHOWN).map((task) => {
            const due = DUE_STATE[task.status] || DUE_STATE.open;
            return (
              <li key={task.id} data-testid={`assigned-task-${task.id}`} className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[14px] text-equine-ivory truncate">{task.title || "Task"}</div>
                  <div className="text-[12px] text-equine-inkMuted">{barnTime(task.scheduled_at, today.data.timezone,
                    barnDate(task.scheduled_at, today.data.timezone) === today.data.local_date ? TIME : DAY_AND_TIME, "")}</div>
                </div>
                <StatusPill tone={due.tone}>{due.label}</StatusPill>
              </li>
            );
          })}
        </ul>
      )}
      {shown.length > SHOWN && (
        <p className="mt-2 text-[12.5px] text-equine-inkMuted" data-testid="assigned-more">
          and {shown.length - SHOWN} more assigned to you
        </p>
      )}
      {/* When it was read, or tried: a failed read keeps its time while it is tried again. */}
      {(rows || failed) && today.at && (
        <p className="mt-3 text-[11.5px] text-equine-inkMuted" data-testid="assigned-as-of">
          Checked <time dateTime={today.at}>{barnTime(today.at, today.data?.timezone, TIME, "")}</time>
        </p>
      )}
    </Card>
  );
}
