import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { api } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { failureKind } from "../../lib/readFailure";
import { barnTime } from "../../lib/barnTime";
import { Card, StatusPill } from "../Primitives";
import { DUE_STATE } from "./SmallCards";

// FF-01-R003 (R003-3), the lead (23 Nov 2026, 06:40Z), SQ1: "Assigned to you" from GET /tasks/today, the viewer's own
// rows with derived status (task_engine._derive_status). The read is the barn's day (FD-27 fenced on the server), so
// the count of the rest comes from the same read. A read that fails, or answers in the wrong shape, says so; it never
// reads as "nothing assigned".
const SHOWN = 5;
const CLOSED = ["completed", "skipped", "cancelled"];
const TIME = { hour: "numeric", minute: "2-digit" };
const rank = (task) => (task.status === "overdue" ? 0 : task.status === "scheduled" ? 2 : 1);
const isRecord = (row) => Boolean(row) && typeof row === "object" && !Array.isArray(row);

export const assignedRows = (data, userId) => {
  if (!isRecord(data) || !isRecord(data.groups)) throw new Error("Today's work unavailable");
  const rows = Object.values(data.groups).flatMap((group) => {
    if (!Array.isArray(group) || !group.every(isRecord)) throw new Error("Today's work unavailable");
    return group;
  });
  return rows
    .filter((task) => Boolean(userId) && task.assignee_user_id === userId && !CLOSED.includes(task.status))
    .sort((a, b) => rank(a) - rank(b) || String(a.scheduled_at || "").localeCompare(String(b.scheduled_at || "")));
};

export default function AssignedToYouCard() {
  // loading | answered (rows, timezone, at) | failed (at, retrying) | refused
  const [read, setRead] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const { user, capture, requestConfig } = useOperationalContext(() => setRead({ status: "loading" }));
  const userId = user?.id;
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  useEffect(() => {
    const current = capture();
    setRead((previous) => (previous.status === "failed" ? { ...previous, retrying: true } : { status: "loading" }));
    api.get("/tasks/today", requestConfig)
      .then((response) => {
        if (!current()) return;
        try {
          setRead({ status: "answered", rows: assignedRows(response?.data, userId), timezone: response.data.timezone,
            at: new Date().toISOString() });
        } catch {
          setRead({ status: "failed", at: new Date().toISOString() });
        }
      })
      .catch((error) => {
        if (!current()) return;
        setRead(failureKind(error) === "refused" ? { status: "refused" } : { status: "failed", at: new Date().toISOString() });
      });
  }, [capture, requestConfig, attempt, userId]);

  if (read.status === "refused") return null;
  const rows = read.status === "answered" ? read.rows : [];
  return (
    <Card hover={false} data-testid="assigned-to-you-card">
      <div className="flex items-center justify-between gap-3 mb-4">
        <div className="label-eyebrow">Assigned to you</div>
        <Link to="/today" className="text-[12px] text-equine-inkMuted hover:text-equine-ivory inline-flex items-center gap-1">
          Open Today <ArrowRight className="w-3 h-3" />
        </Link>
      </div>
      {read.status === "loading" && <p role="status" className="text-[13px] text-equine-inkMuted">Checking your tasks…</p>}
      {read.status === "failed" && (
        <div role="alert" className="text-[13px] text-equine-clay flex items-center gap-3 flex-wrap">
          <span>Your tasks could not be loaded. Check your connection before assuming there are none.</span>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={retry} disabled={read.retrying}>
            {read.retrying ? "Trying again…" : "Try again"}
          </button>
        </div>
      )}
      {read.status === "answered" && rows.length === 0 && (
        <p className="text-[13px] text-equine-inkMuted">Nothing assigned to you today.</p>
      )}
      {rows.length > 0 && (
        <ul className="space-y-2">
          {rows.slice(0, SHOWN).map((task) => {
            const due = DUE_STATE[task.status] || DUE_STATE.open;
            return (
              <li key={task.id} data-testid={`assigned-task-${task.id}`} className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[14px] text-equine-ivory truncate">{task.title || "Task"}</div>
                  <div className="text-[12px] text-equine-inkMuted">{barnTime(task.scheduled_at, read.timezone, TIME, "")}</div>
                </div>
                <StatusPill tone={due.tone}>{due.label}</StatusPill>
              </li>
            );
          })}
        </ul>
      )}
      {rows.length > SHOWN && (
        <p className="mt-2 text-[12.5px] text-equine-inkMuted" data-testid="assigned-more">
          and {rows.length - SHOWN} more assigned to you
        </p>
      )}
      {read.status === "answered" && (
        <p className="mt-3 text-[11.5px] text-equine-inkMuted" data-testid="assigned-as-of">
          Checked <time dateTime={read.at}>{new Date(read.at).toLocaleTimeString()}</time>
        </p>
      )}
    </Card>
  );
}
