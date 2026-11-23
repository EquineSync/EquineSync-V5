/**
 * LessonActuals — FF-15-R005 on the Lessons page (lead, 16 Nov 2026; behind TRAINING_FEATURES=lesson_review_screens).
 * After a lesson starts, staff record the horse actually used and the rider's attendance beside the planned
 * horse (POST /lessons/{id}/actuals, #610). The planned horse is never overwritten. A correction needs a reason,
 * and every earlier record stays in the history. A record belongs to the lesson's start time, so a rescheduled
 * lesson starts a fresh record. Recording never completes the lesson or uses a credit.
 */
import React, { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { ATTENDANCE, attendanceLabel, eligibleAt, latestStartAt, newRequestId, refusal } from "../lib/lessonReview";
import { staffNameById } from "../lib/staffDirectory";
import { barnTime } from "../lib/barnTime";

const field = "bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink outline-none text-[13.5px] min-h-[40px]";

// Whether the lesson may have started. A stored time with no zone is the barn's wall clock (the API reads it so):
// lib/lessonReview.eligibleAt reads its digits on no viewer's clock and allows the widest zone gap; the API decides
// (its refusal is shown).
const started = (lesson) => {
  const at = eligibleAt(lesson.start_time);
  return at !== null && at <= Date.now();
};
const LONGEST_TIMER_MS = 2147483000;  // setTimeout's limit (about 24.8 days); a longer wait is chained (see below)

// Before its start only a late cancellation, or clearing one to "not recorded", can be recorded, with no horse.
const BEFORE_START = ["late_cancel", "not_recorded"];
const NO_HORSE_WORDS = new Set(["late_cancel", "not_recorded"]);
// A save with no clear answer may have landed; a retry replays the same request, so it never records twice.
const UNCONFIRMED = "We couldn't confirm this was saved. Check the lesson, then try again if needed.";

export default function LessonActuals({ lesson, horses = [], staff = [], onRecorded }) {
  const history = Array.isArray(lesson.actuals_history) ? lesson.actuals_history : [];
  const current = history.filter((h) => h.lesson_start_time === lesson.start_time);
  const recorded = current.length > 0;  // a record for this start time; one from before a reschedule is history only
  const cancelled = lesson.cancelled || lesson.status === "cancelled";
  const plannedId = lesson.substitute_horse_id || lesson.horse_id || "";
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const [tick, setTick] = useState(0);

  // A lesson that starts while the page is open is offered when its time comes (CodeRabbit, 17 Nov). One timer can
  // wait about 24.8 days, so a longer wait is a chain of them: each one re-renders, and this re-checks and sets the next.
  // Two moments change what is offered: when the lesson may have started (the form appears) and when it has surely
  // begun everywhere (Late cancellation appears, CodeRabbit 17 Nov); the next of them still ahead is waited for.
  useEffect(() => {
    const now = Date.now();
    const ahead = [eligibleAt(lesson.start_time), latestStartAt(lesson.start_time)].filter((at) => at !== null && at > now);
    if (ahead.length === 0) return undefined;
    const wait = Math.min(...ahead) - now;
    const timer = setTimeout(() => setTick((n) => n + 1), Math.min(wait + 1000, LONGEST_TIMER_MS));
    return () => clearTimeout(timer);
  }, [lesson.start_time, tick]);

  // A reschedule keeps an open form and what was typed in it (lead's reviewer, 17 Nov), but the record belongs to the
  // time it's saved for (CodeRabbit, 17 Nov): the form says the lesson moved, and only a new Save, a new request with
  // the new time, records anything.
  const shownStart = useRef(lesson.start_time);
  useEffect(() => {
    if (shownStart.current === lesson.start_time) return;
    shownStart.current = lesson.start_time;
    setForm((open) => (open ? { ...open, requestId: newRequestId(), moved: true } : open));
  }, [lesson.start_time]);

  const hasStarted = started(lesson);
  if (!(hasStarted || lesson.cancel_late === true) || (cancelled && !recorded)) return null;

  // The API takes a late cancel before the start, which this screen doesn't record (only a family's, cancel_late, is
  // corrected here): once started by the early allowance, late cancellation waits until the lesson has surely begun
  // everywhere (CodeRabbit, 17 Nov). The API refuses Attended and No-show before the start itself.
  const latest = latestStartAt(lesson.start_time);
  const surelyBegun = latest !== null && latest <= Date.now();
  const choices = !hasStarted ? ATTENDANCE.filter(([value]) => BEFORE_START.includes(value))
    : surelyBegun || lesson.cancel_late === true ? ATTENDANCE
      : ATTENDANCE.filter(([value]) => value !== "late_cancel");
  const horseName = (id) => horses.find((h) => h.id === id)?.name || "a horse no longer listed";
  const describe = (attendance, horseId) => {
    if (horseId) return `${attendanceLabel(attendance)} on ${horseName(horseId)}`;
    return NO_HORSE_WORDS.has(attendance) ? attendanceLabel(attendance) : `${attendanceLabel(attendance)}, horse not known`;
  };
  const open = () => {
    setError(null);
    const wanted = recorded ? lesson.attendance || "attended" : "attended";
    setForm({
      attendance: choices.some(([value]) => value === wanted) ? wanted : choices[0][0],
      horse: !hasStarted ? "" : recorded ? lesson.actual_horse_id || "" : plannedId,
      reason: "",
      requestId: newRequestId(),
    });
  };
  // What a list can't show isn't sent: after a move, a choice no longer offered falls back to the first one offered.
  const attendance = form && (choices.some(([value]) => value === form.attendance) ? form.attendance : choices[0][0]);
  const noHorse = attendance === "late_cancel" || !hasStarted;
  const needsReason = recorded && !(form?.reason || "").trim();

  const save = async () => {
    if (!form || needsReason) return;
    setSaving(true);
    setError(null);
    try {
      await api.post(`/lessons/${lesson.id}/actuals`, {
        request_id: form.requestId,
        attendance,
        actual_horse_id: noHorse ? null : form.horse || null,
        reason: form.reason.trim() || null,
        lesson_start_time: lesson.start_time,  // the time this form shows; the API refuses a lesson moved since
      });
      toast.success(recorded ? "Correction recorded." : "Recorded.");
      setForm(null);
      onRecorded?.();
    } catch (err) {
      const status = err?.response?.status;
      if (status === 409 && err.response.data?.detail?.code === "start_changed") {
        // The lesson moved: read it again, keep what was typed, and ask for a look at the new time (lead's reviewer).
        setForm((open) => (open ? { ...open, moved: true } : open));
        onRecorded?.();
      } else {
        setError(status && status < 500 ? refusal(err, "Nothing was recorded. Try again.") : UNCONFIRMED);
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="basis-full mt-1 rounded-lg border border-equine-hairline px-3 py-2 text-[12.5px]" data-testid={`lesson-actuals-${lesson.id}`}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="text-equine-inkMuted">
          Planned horse: {lesson.horse_id ? horseName(lesson.horse_id) : "none recorded"}
          {lesson.substitute_horse_id ? `, substituted with ${horseName(lesson.substitute_horse_id)}` : ""}
        </span>
        <span className="text-equine-ink">{recorded ? `Recorded: ${describe(lesson.attendance, lesson.actual_horse_id)}` : "Not recorded yet."}</span>
        {!form && (
          // Not while a save is in flight: its end would close a new form (CodeRabbit, 17 Nov).
          <button type="button" onClick={open} disabled={saving} className="btn-secondary text-[12px] !py-1.5 !px-3 disabled:opacity-40"
                  data-testid={`lesson-actuals-open-${lesson.id}`}>
            {recorded ? "Correct" : "Record what happened"}
          </button>
        )}
      </div>
      {form && (
        // While a save is in flight nothing can change or close: the request carries these values (CodeRabbit, 17 Nov).
        <fieldset disabled={saving} className="mt-2 flex flex-wrap items-end gap-2 border-0 p-0 m-0 min-w-0">
          <label className="flex flex-col gap-1 text-equine-inkMuted">Attendance
            <select className={field} value={attendance} data-testid={`lesson-actuals-attendance-${lesson.id}`}
                    onChange={(e) => setForm({ ...form, attendance: e.target.value })}>
              {choices.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-equine-inkMuted">Horse used
            <select className={field} value={noHorse ? "" : form.horse} disabled={noHorse} data-testid={`lesson-actuals-horse-${lesson.id}`}
                    onChange={(e) => setForm({ ...form, horse: e.target.value })}>
              <option value="">Horse not known</option>
              {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-equine-inkMuted grow min-w-[12rem]">{recorded ? "Reason for the correction" : "Note (optional)"}
            <input className={field} value={form.reason} maxLength={500} data-testid={`lesson-actuals-reason-${lesson.id}`}
                   onChange={(e) => setForm({ ...form, reason: e.target.value })} />
          </label>
          <button type="button" onClick={save} disabled={saving || needsReason} className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40"
                  data-testid={`lesson-actuals-save-${lesson.id}`}>Save</button>
          <button type="button" onClick={() => setForm(null)} className="btn-secondary text-[12px] !py-2 !px-3"
                  data-testid={`lesson-actuals-cancel-${lesson.id}`}>Cancel</button>
        </fieldset>
      )}
      {form?.moved && <p className="mt-1 text-equine-ink font-medium" role="status">
        This lesson's time changed since you opened this. Check the new time, then save again.</p>}
      {error && <p className="mt-1 text-equine-clay" role="alert" data-testid={`lesson-actuals-error-${lesson.id}`}>{error}</p>}
      <p className="mt-1 text-equine-inkMuted">Recording what happened never completes the lesson or uses a credit.</p>
      {history.length > 0 && (
        <details className="mt-1" data-testid={`lesson-actuals-history-${lesson.id}`}>
          <summary className="cursor-pointer text-equine-inkMuted">History</summary>
          <ul className="mt-1 space-y-0.5">
            {[...history].reverse().map((h, i) => (
              <li key={`${h.at}-${i}`} className="text-equine-inkMuted">
                {/* Named only from the staff list; a family's late cancel or an unlisted person reads neutrally. The time
                    names its zone (the viewer's: this screen has no barn zone). */}
                {barnTime(h.at)} · {staffNameById(staff, h.by_user_id) || "Someone at the barn"}: {describe(h.attendance, h.actual_horse_id)}
                {h.reason ? ` (${h.reason})` : ""}
                {h.lesson_start_time !== lesson.start_time ? ", for its time before it moved" : ""}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
