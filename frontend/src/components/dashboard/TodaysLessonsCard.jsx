import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { api } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { barnLocalDate } from "../../hooks/useBarnToday";
import { readFailure } from "../../lib/readFailure";
import { barnTime } from "../../lib/barnTime";
import { Card, StatusPill } from "../Primitives";
import SignInAgain from "../SignInAgain";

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
// Every row of a day read carries start_at, the start as the barn reads it (a naive time with the barn's offset). A row
// without one came from a server with no day filter, so the answer is not "today's".
const dayRow = (row) => isRecord(row) && typeof row.start_at === "string" && row.start_at.length > 0;
const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;
// When it starts, as an instant; a date with no time sorts after the timed lessons.
const startKey = (lesson) => {
  if (DATE_ONLY.test(lesson.start_at.trim())) return Number.POSITIVE_INFINITY;
  const at = Date.parse(lesson.start_at);
  return Number.isNaN(at) ? Number.POSITIVE_INFINITY : at;
};
// The start in words: barn time; a date alone "Time to be confirmed", as the family screens say it (lib/barnTime); a
// start that cannot be read says so, never a guessed time (the lead, 23 Nov 2026).
const startWords = (lesson, zone) => {
  if (!DATE_ONLY.test(lesson.start_at.trim()) && Number.isNaN(Date.parse(lesson.start_at))) return "Start time could not be read";
  return barnTime(lesson.start_at, zone, TIME, "Time to be confirmed");
};
const stateOf = (lesson) => {
  const booking = lesson.outcome?.booking;
  if (STATE[booking]) return booking;
  if (lesson.cancelled || lesson.status === "cancelled") return "cancelled";
  return lesson.completed ? "completed" : "scheduled";
};

export default function TodaysLessonsCard({ today, onRetryDay }) {
  // loading | answered (rows, at) | failed (at, retrying) | refused | signedOut
  const [read, setRead] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const { capture, requestConfig } = useOperationalContext(() => setRead({ status: "loading" }));
  const day = barnLocalDate(today);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  useEffect(() => {
    if (!day) return undefined;
    // Only the newest read of the day counts: one overtaken (the barn's day read again) is dropped when it answers.
    let newest = true;
    const current = capture();
    setRead((previous) => (previous.status === "failed" ? { ...previous, retrying: true } : { status: "loading" }));
    api.get("/lessons", { ...requestConfig, params: { day } })
      .then((response) => {
        if (!newest || !current()) return;
        const rows = response?.data;
        if (!Array.isArray(rows) || !rows.every(dayRow)) {
          setRead({ status: "failed", at: new Date().toISOString() });
          return;
        }
        setRead({ status: "answered", at: new Date().toISOString(), rows: [...rows].sort((a, b) => startKey(a) - startKey(b)) });
      })
      .catch((error) => {
        if (!newest || !current()) return;
        // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 means the sign-in has ended. What the card showed is
        // cleared (no failure line, no "Checked" time, no Try again) and it says to sign in again.
        const kind = readFailure(error);
        if (kind === "signedOut") { setRead({ status: "signedOut" }); return; }
        setRead(kind === "refused" ? { status: "refused" } : { status: "failed", at: new Date().toISOString() });
      });
    return () => { newest = false; };
  }, [capture, requestConfig, attempt, day]);

  // Without the barn's own day there is no honest "today": the day read's state stands for this card too.
  const dayMissing = today.status === "failed" || (today.status === "answered" && !day);
  if (today.status === "refused" || read.status === "refused") return null;
  const failed = dayMissing || (day && read.status === "failed");
  const loading = today.status === "loading" || (day && read.status === "loading");
  // The sign-in has ended (a 401 on the barn's day read, or on this day's lessons read): the card says so in place of
  // its failure line.
  const signedOut = today.status === "signedOut" || (day && read.status === "signedOut");
  const rows = day && read.status === "answered" ? read.rows : null;
  // When it was read, or tried: the barn's day read when that is what failed; a failed read keeps it while retried.
  const checkedAt = dayMissing ? today.at : rows || failed ? read.at : null;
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
      {signedOut && <SignInAgain testid="todays-lessons" />}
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
                    {[startWords(lesson, today.data?.timezone), lesson.trainer_name, lesson.horse_name]
                      .filter(Boolean).join(" · ")}
                  </div>
                  {/* As the Lessons page says them: a completion waiting on review, a substitute ridden. */}
                  {(lesson.completion_review || lesson.substitution_state === "substituted") && (
                    <div className="text-[12px] text-equine-inkMuted">
                      {[lesson.completion_review && "Review needed", lesson.substitution_state === "substituted" && "Substituted"]
                        .filter(Boolean).join(" · ")}
                    </div>
                  )}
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
      {checkedAt && (
        <p className="mt-3 text-[11.5px] text-equine-inkMuted" data-testid="todays-lessons-as-of">
          Checked <time dateTime={checkedAt}>{barnTime(checkedAt, today.data?.timezone, TIME, "")}</time>
        </p>
      )}
    </Card>
  );
}
