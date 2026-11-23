import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { api } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { barnLocalDate } from "../../hooks/useBarnToday";
import { failureKind } from "../../lib/readFailure";
import { barnTime } from "../../lib/barnTime";
import { Card, StatusPill } from "../Primitives";

// FF-01-R003 (R003-3), the lead (23 Nov 2026), SQ2: today's lessons as entries with time and status. The staff GET
// /lessons is FD-27 fenced and takes the barn's local day; the day comes from the server's own barn-local date (the
// barn's day read, hooks/useBarnToday), never the browser's clock. Each entry's state is the lesson's own
// (core/lesson_outcome: scheduled, completed, cancelled or stopped).
const SHOWN = 5;
const TIME = { hour: "numeric", minute: "2-digit" };
const STATE = {
  scheduled: { label: "Scheduled", tone: "info" },
  completed: { label: "Completed", tone: "neutral" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  stopped: { label: "Stopped", tone: "warning" },
};
const isRecord = (row) => Boolean(row) && typeof row === "object" && !Array.isArray(row);
const stateOf = (lesson) => {
  const booking = lesson.outcome?.booking;
  if (STATE[booking]) return booking;
  if (lesson.cancelled || lesson.status === "cancelled") return "cancelled";
  return lesson.completed ? "completed" : "scheduled";
};

export default function TodaysLessonsCard({ today, onRetryDay }) {
  // loading | answered (rows, at) | failed (at, retrying) | refused
  const [read, setRead] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const { capture, requestConfig } = useOperationalContext(() => setRead({ status: "loading" }));
  const day = barnLocalDate(today);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  useEffect(() => {
    if (!day) return;
    const current = capture();
    setRead((previous) => (previous.status === "failed" ? { ...previous, retrying: true } : { status: "loading" }));
    api.get("/lessons", { ...requestConfig, params: { day } })
      .then((response) => {
        if (!current()) return;
        const rows = response?.data;
        if (!Array.isArray(rows) || !rows.every(isRecord)) {
          setRead({ status: "failed", at: new Date().toISOString() });
          return;
        }
        setRead({ status: "answered", at: new Date().toISOString(),
          rows: [...rows].sort((a, b) => String(a.start_time || "").localeCompare(String(b.start_time || ""))) });
      })
      .catch((error) => {
        if (!current()) return;
        setRead(failureKind(error) === "refused" ? { status: "refused" } : { status: "failed", at: new Date().toISOString() });
      });
  }, [capture, requestConfig, attempt, day]);

  // Without the barn's own day there is no honest "today": the day read's state stands for this card too.
  const dayMissing = today.status === "failed" || (today.status === "answered" && !day);
  if (today.status === "refused" || read.status === "refused") return null;
  const failed = dayMissing || (day && read.status === "failed");
  const loading = today.status === "loading" || (day && read.status === "loading");
  const rows = day && read.status === "answered" ? read.rows : null;
  return (
    <Card hover={false} data-testid="todays-lessons-card">
      <div className="flex items-center justify-between gap-3 mb-4">
        <div className="label-eyebrow">Today's lessons</div>
        <Link to="/lessons" className="text-[12px] text-equine-inkMuted hover:text-equine-ivory inline-flex items-center gap-1">
          Open Lessons <ArrowRight className="w-3 h-3" />
        </Link>
      </div>
      {loading && !failed && <p role="status" className="text-[13px] text-equine-inkMuted">Checking today's lessons…</p>}
      {failed && (
        <div role="alert" className="text-[13px] text-equine-clay flex items-center gap-3 flex-wrap">
          <span>Today's lessons could not be loaded. Check your connection before assuming there are none.</span>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={dayMissing ? onRetryDay : retry}
            disabled={dayMissing ? today.retrying : read.retrying}>
            {(dayMissing ? today.retrying : read.retrying) ? "Trying again…" : "Try again"}
          </button>
        </div>
      )}
      {rows && rows.length === 0 && <p className="text-[13px] text-equine-inkMuted">No lessons today.</p>}
      {rows && rows.length > 0 && (
        <ul className="space-y-2">
          {rows.slice(0, SHOWN).map((lesson) => {
            const state = STATE[stateOf(lesson)];
            return (
              <li key={lesson.id} data-testid={`todays-lesson-${lesson.id}`} className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[14px] text-equine-ivory truncate">{lesson.rider_name || "Lesson"}</div>
                  <div className="text-[12px] text-equine-inkMuted truncate">
                    {[barnTime(lesson.start_time, today.data?.timezone, TIME, ""), lesson.trainer_name, lesson.horse_name]
                      .filter(Boolean).join(" · ")}
                  </div>
                </div>
                <StatusPill tone={state.tone}>{state.label}</StatusPill>
              </li>
            );
          })}
        </ul>
      )}
      {rows && rows.length > SHOWN && (
        <p className="mt-2 text-[12.5px] text-equine-inkMuted" data-testid="todays-lessons-more">
          and {rows.length - SHOWN} more lessons today
        </p>
      )}
      {rows && (
        <p className="mt-3 text-[11.5px] text-equine-inkMuted" data-testid="todays-lessons-as-of">
          Checked <time dateTime={read.at}>{new Date(read.at).toLocaleTimeString()}</time>
        </p>
      )}
    </Card>
  );
}
