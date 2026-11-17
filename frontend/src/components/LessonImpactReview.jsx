/**
 * LessonImpactReview — FF-15-R006 on the Lessons page (lead, 16 Nov 2026; behind TRAINING_FEATURES=lesson_review_screens).
 * When a horse can't work, staff list the lessons and training recorded with it for one day or a period of up to
 * 32 days (GET /horses/{id}/lesson-impact, #600), with the limits the API states. Read only: it changes no booking,
 * and choosing another horse is a person's judgement of suitability.
 */
import React, { useState } from "react";
import { api } from "../lib/api";
import { HORSE_ROLE, lessonTime, refusal } from "../lib/lessonReview";
import { Card } from "./Primitives";

const field = "bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink outline-none text-[13.5px] min-h-[40px]";

export default function LessonImpactReview({ horses = [], isTrainer = false }) {
  const [horseId, setHorseId] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  const show = async () => {
    if (!horseId || !start) return;
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const params = end && end !== start ? { start, end } : { start };
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/lesson-impact`, { params });
      setResult(data);
    } catch (err) {
      setError(refusal(err, "The horse's lessons could not be read. Try again."));
    } finally {
      setLoading(false);
    }
  };

  const period = result?.period || {};
  const when = period.end && period.end !== period.start ? `from ${period.start} to ${period.end}` : `on ${period.start}`;
  const lessons = result?.lessons || [];
  const training = result?.training || [];

  return (
    <Card className="mb-6" data-testid="lesson-impact-review">
      <h2 className="font-display text-2xl mb-1">A horse's lessons</h2>
      <p className="text-[12.5px] text-equine-inkMuted mb-3">When a horse can't work, see the lessons and training recorded with it, for one day or up to 32 days.</p>
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-[12.5px] text-equine-inkMuted">Horse
          <select className={field} value={horseId} onChange={(e) => setHorseId(e.target.value)} data-testid="lesson-impact-horse">
            <option value="">Choose a horse</option>
            {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[12.5px] text-equine-inkMuted">From
          <input type="date" className={field} value={start} onChange={(e) => setStart(e.target.value)} data-testid="lesson-impact-start" />
        </label>
        <label className="flex flex-col gap-1 text-[12.5px] text-equine-inkMuted">To (optional)
          <input type="date" className={field} value={end} onChange={(e) => setEnd(e.target.value)} data-testid="lesson-impact-end" />
        </label>
        <button type="button" onClick={show} disabled={!horseId || !start || loading} className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40"
                data-testid="lesson-impact-show">Show</button>
      </div>
      {error && <p className="mt-2 text-[12.5px] text-equine-clay" role="alert" data-testid="lesson-impact-error">{error}</p>}
      {result && (
        <div className="mt-3 text-[13px]" data-testid="lesson-impact-result">
          {lessons.length === 0 && training.length === 0 ? (
            <p className="text-equine-ink">{isTrainer ? "None of your open lessons or training, or those you cover, are recorded with"
              : "No open lessons or training are recorded with"} {result.horse?.name || "this horse"} {when}.</p>
          ) : (
            <>
              <p className="text-equine-ink mb-1">{result.horse?.name || "This horse"}, {when}:</p>
              <ul className="space-y-1">
                {lessons.map((l) => (
                  <li key={l.id} data-testid={`lesson-impact-lesson-${l.id}`}>
                    Lesson {lessonTime(l.start_time, result.barn_timezone)} · {l.rider_name || "Rider not named"}
                    {l.trainer_name ? ` · ${l.trainer_name}` : ""} · <span className="text-equine-inkMuted">{HORSE_ROLE[l.horse_role] || l.horse_role}</span>
                  </li>
                ))}
                {training.map((t) => (
                  <li key={t.id} data-testid={`lesson-impact-training-${t.id}`}>
                    Training {t.date} · {t.discipline || "Session"}{t.trainer_name ? ` · ${t.trainer_name}` : ""} · <span className="text-equine-inkMuted">{HORSE_ROLE[t.horse_role] || t.horse_role}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
          <div className="mt-2 text-[12.5px] text-equine-inkMuted">
            {/* What GET /horses/{id}/lesson-impact leaves out (review finding, 16 Nov); its own limits follow. */}
            <p>This changes no booking. Completed and cancelled sessions aren't listed.
              {isTrainer ? " Only your own lessons and training, and those you cover, are listed." : ""}</p>
            {(result.limits || []).length > 0 && (
              <ul className="list-disc ml-5 mt-1">{result.limits.map((text) => <li key={text}>{text}</li>)}</ul>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}
