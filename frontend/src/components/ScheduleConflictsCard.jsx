// G1 WS-E (ES-FEAT-TASKS-013): tasks scheduled over a conflict, with the
// reason whoever scheduled them gave. Nothing here is silent.
// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a failed read says so with Try again, never "no conflicts"; a refused
// one shows nothing; each read says when it was made, on the barn's clock (`timezone`, from Today's own read).
import React from "react";
import { CalendarX2 } from "lucide-react";
import { fmtDate, fmtTime } from "../lib/api";
import useWidgetRead, { isRecord, isText, listWhere } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";
import WidgetReadNote from "./WidgetReadNote";
import { Card, StatusPill } from "./Primitives";

// Its rows, each a record with its own id, or a failed read (never a row the card cannot show).
const pick = listWhere((t) => isText(t.title) && isText(t.scheduled_at) && isText(t.schedule_conflict_override_reason)
  && isText(t.schedule_conflict_override_by_name) && isText(t.schedule_conflict_state)
  && (t.schedule_conflict_details == null || (isRecord(t.schedule_conflict_details)
    && (t.schedule_conflict_details.overlaps == null || Array.isArray(t.schedule_conflict_details.overlaps)))));

export default function ScheduleConflictsCard({ className = "", timezone }) {
  const [read, reload] = useWidgetRead("/tasks/conflicts", pick);
  const items = read.rows || [];
  if (read.status === "loading" || read.status === "refused" || (read.status === "answered" && items.length === 0)) return null;
  return (
    <Card hover={false} className={className} data-testid="schedule-conflicts-card">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><CalendarX2 className="w-3.5 h-3.5 text-equine-clay" /> Scheduled over a conflict</div>
      {read.status === "failed" && !read.rows && (
        <ReadProblem kind="failed" what="Schedule conflicts" testid="schedule-conflicts" onRetry={reload} retrying={read.retrying} />
      )}
      {read.status === "signedOut" && <SignInAgain testid="schedule-conflicts" />}
      {items.map((t) => (
        <div key={t.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`schedule-conflict-${t.id}`}>
          <div className="min-w-0">
            <div className="text-equine-ivory text-[13.5px] truncate">{t.title}</div>
            <div className="text-[12px] text-equine-inkMuted">{fmtDate(t.scheduled_at)} {fmtTime(t.scheduled_at)} · {(t.schedule_conflict_details?.overlaps || []).length} overlapping</div>
            <div className="text-[12px] text-equine-inkMuted">{t.schedule_conflict_override_reason ? `Reason: ${t.schedule_conflict_override_reason}` : "No reason recorded"}{t.schedule_conflict_override_by_name ? ` · ${t.schedule_conflict_override_by_name}` : ""}</div>
          </div>
          <StatusPill tone="warning">{String(t.schedule_conflict_state || "").replace(/_/g, " ")}</StatusPill>
        </div>
      ))}
      <WidgetReadNote read={read} timezone={timezone} testid="schedule-conflicts" onRetry={reload} />
    </Card>
  );
}
