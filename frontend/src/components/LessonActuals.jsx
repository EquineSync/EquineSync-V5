/**
 * LessonActuals — FF-15-R005 on the Lessons page (lead, 16 Nov 2026; behind TRAINING_FEATURES=lesson_review_screens).
 * After a lesson starts, staff record the horse actually used and the rider's attendance beside the planned
 * horse (POST /lessons/{id}/actuals, #610). The planned horse is never overwritten. A correction needs a reason,
 * and every earlier record stays in the history. A record belongs to the lesson's start time, so a rescheduled
 * lesson starts a fresh record. Recording never completes the lesson or uses a credit.
 */
import React, { useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { ATTENDANCE, attendanceLabel, newRequestId, refusal } from "../lib/lessonReview";
import { staffNameById } from "../lib/staffDirectory";

const field = "bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink outline-none text-[13.5px] min-h-[40px]";

const ZONED = /(Z|[+-]\d{2}:?\d{2})$/i;
const WIDEST_ZONE_GAP_MS = 14 * 3600 * 1000;

// Whether the lesson may have started. A stored time with no zone is the barn's wall clock (the API reads it so),
// which this browser may not share: allow the widest zone gap and let the API decide (its refusal is shown).
const started = (lesson) => {
  const raw = typeof lesson.start_time === "string" ? lesson.start_time.trim() : "";
  const at = new Date(raw);
  if (!raw || Number.isNaN(at.valueOf())) return false;
  return at.getTime() - (ZONED.test(raw) ? 0 : WIDEST_ZONE_GAP_MS) <= Date.now();
};

// Before its start only a late cancellation, or clearing one to "not recorded", can be recorded, with no horse.
const BEFORE_START = ["late_cancel", "not_recorded"];
const NO_HORSE_WORDS = new Set(["late_cancel", "not_recorded"]);

export default function LessonActuals({ lesson, horses = [], staff = [], onRecorded }) {
  const history = Array.isArray(lesson.actuals_history) ? lesson.actuals_history : [];
  const current = history.filter((h) => h.lesson_start_time === lesson.start_time);
  const recorded = current.length > 0;  // a record for this start time; one from before a reschedule is history only
  const cancelled = lesson.cancelled || lesson.status === "cancelled";
  const plannedId = lesson.substitute_horse_id || lesson.horse_id || "";
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const hasStarted = started(lesson);
  if (!(hasStarted || lesson.cancel_late === true) || (cancelled && !recorded)) return null;

  const choices = hasStarted ? ATTENDANCE : ATTENDANCE.filter(([value]) => BEFORE_START.includes(value));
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
  const noHorse = form?.attendance === "late_cancel" || !hasStarted;
  const needsReason = recorded && !(form?.reason || "").trim();

  const save = async () => {
    if (!form || needsReason) return;
    setSaving(true);
    setError(null);
    try {
      await api.post(`/lessons/${lesson.id}/actuals`, {
        request_id: form.requestId,
        attendance: form.attendance,
        actual_horse_id: noHorse ? null : form.horse || null,
        reason: form.reason.trim() || null,
      });
      toast.success(recorded ? "Correction recorded." : "Recorded.");
      setForm(null);
      onRecorded?.();
    } catch (err) {
      setError(refusal(err, "Nothing was recorded. Try again."));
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
          <button type="button" onClick={open} className="btn-secondary text-[12px] !py-1.5 !px-3" data-testid={`lesson-actuals-open-${lesson.id}`}>
            {recorded ? "Correct" : "Record what happened"}
          </button>
        )}
      </div>
      {form && (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-equine-inkMuted">Attendance
            <select className={field} value={form.attendance} data-testid={`lesson-actuals-attendance-${lesson.id}`}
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
          <button type="button" onClick={() => setForm(null)} className="btn-secondary text-[12px] !py-2 !px-3">Cancel</button>
        </div>
      )}
      {error && <p className="mt-1 text-equine-clay" role="alert" data-testid={`lesson-actuals-error-${lesson.id}`}>{error}</p>}
      <p className="mt-1 text-equine-inkMuted">Recording what happened never completes the lesson or uses a credit.</p>
      {history.length > 0 && (
        <details className="mt-1" data-testid={`lesson-actuals-history-${lesson.id}`}>
          <summary className="cursor-pointer text-equine-inkMuted">History</summary>
          <ul className="mt-1 space-y-0.5">
            {[...history].reverse().map((h, i) => (
              <li key={`${h.at}-${i}`} className="text-equine-inkMuted">
                {new Date(h.at).toLocaleString()} · {staffNameById(staff, h.by_user_id) || "A staff member"}: {describe(h.attendance, h.actual_horse_id)}
                {h.reason ? ` (${h.reason})` : ""}
                {h.lesson_start_time !== lesson.start_time ? ", for an earlier time" : ""}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
