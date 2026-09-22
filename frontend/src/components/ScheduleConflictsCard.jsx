// G1 WS-E (ES-FEAT-TASKS-013): tasks scheduled over a conflict, with the
// reason whoever scheduled them gave. Nothing here is silent.
import React, { useEffect, useState } from "react";
import { CalendarX2 } from "lucide-react";
import { api, fmtDate, fmtTime } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

export default function ScheduleConflictsCard({ className = "" }) {
  const [items, setItems] = useState([]);
  useEffect(() => { api.get("/tasks/conflicts").then((r) => setItems(r.data?.items || [])).catch(() => setItems([])); }, []);
  if (items.length === 0) return null;
  return (
    <Card hover={false} className={className} data-testid="schedule-conflicts-card">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><CalendarX2 className="w-3.5 h-3.5 text-equine-amber" /> Scheduled over a conflict</div>
      {items.map((t) => (
        <div key={t.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`schedule-conflict-${t.id}`}>
          <div className="min-w-0">
            <div className="text-equine-ivory text-[13.5px] truncate">{t.title}</div>
            <div className="text-[12px] text-equine-platinum/60">{fmtDate(t.scheduled_at)} {fmtTime(t.scheduled_at)} · {(t.schedule_conflict_details?.overlaps || []).length} overlapping</div>
            <div className="text-[12px] text-equine-platinum/50">{t.schedule_conflict_override_reason ? `Reason: ${t.schedule_conflict_override_reason}` : "No reason recorded"}{t.schedule_conflict_override_by_name ? ` · ${t.schedule_conflict_override_by_name}` : ""}</div>
          </div>
          <StatusPill tone="warning">{String(t.schedule_conflict_state || "").replace(/_/g, " ")}</StatusPill>
        </div>
      ))}
    </Card>
  );
}
