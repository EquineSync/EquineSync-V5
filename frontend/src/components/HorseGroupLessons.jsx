import React, { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { barnTime } from "../lib/barnTime";
import { listWords } from "../lib/riderHealthWords";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// Group lessons, part B: the group lessons this horse is in, with the other horses (GET /horses/{id}/group-lessons,
// core/lesson_group_horses.py). The horse's owners can always see which horses were together, so a read that fails is
// said, with Try Again, and never hidden. The server answers 404 where the switch is off or the reader isn't the
// horse's owner side or current lessee, and the section then shows nothing. It shows nothing either for a horse with
// no group lessons. The server never names a rider, only how many are booked. An answer this screen can't read shows
// nothing of it, so a part of a list is never shown as the whole.
const HIDDEN = new Set([403, 404]);
const count = (value) => Number.isSafeInteger(value) && value >= 0;
const names = (value) => Array.isArray(value) && value.every((name) => typeof name === "string" && name.trim());

export function readLessons(data) {
  const ok = data && Array.isArray(data.lessons) && (data.next_before === null || typeof data.next_before === "string")
    && data.lessons.every((l) => l && typeof l.date === "string" && typeof l.past === "boolean"
      && names(l.together) && names(l.planned_with) && count(l.horses_not_chosen) && count(l.riders_booked)
      && l.riders_booked > 0);
  if (!ok) throw new Error("The group lessons couldn't be read");
  return data;
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

export function horsesLine(lesson) {
  const { past, together, planned_with: planned } = lesson;
  if (past && together.length) {
    const rest = planned.length ? ` Also planned: ${listWords(planned)}. The barn hasn’t recorded whether they took part.` : "";
    return `In a group lesson with ${listWords(together)}.${rest}`;
  }
  if (planned.length) {
    return past ? `Planned with ${listWords(planned)}. The barn hasn’t recorded who took part.` : `Planned with ${listWords(planned)}.`;
  }
  return null;
}

function Lesson({ lesson, zone }) {
  const horses = horsesLine(lesson);
  const waiting = lesson.horses_not_chosen;
  return <li className="py-2 space-y-1 text-sm">
    <p className="font-medium">{barnTime(lesson.start_time || lesson.date, zone, undefined, lesson.date)}
      {lesson.trainer_name ? ` · ${lesson.trainer_name}` : ""}</p>
    {horses && <p>{horses}</p>}
    {waiting > 0 && <p>{plural(waiting, "horse", "horses")} not chosen yet.</p>}
    {!horses && !waiting && <p>No other horses in this lesson.</p>}
    <p className="text-equine-inkMuted">{plural(lesson.riders_booked, "rider", "riders")} booked.</p>
  </li>;
}

export default function HorseGroupLessons({ horseId }) {
  const scope = useOperationalContext();
  const [view, setView] = useState({ status: "loading", lessons: [], next: null, zone: null });
  const [older, setOlder] = useState({ busy: false, failed: false });
  const { capture, requestConfig } = scope;

  const read = useCallback(async (before) => {
    const current = capture();
    const params = before ? { before } : undefined;
    const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/group-lessons`, { ...requestConfig, params });
    return current() ? readLessons(data) : null;
  }, [capture, horseId, requestConfig]);

  const load = useCallback(async () => {
    setView((v) => ({ ...v, status: "loading" }));
    setOlder({ busy: false, failed: false });
    try {
      const data = await read();
      if (data) setView({ status: "ready", lessons: data.lessons, next: data.next_before, zone: data.barn_timezone || null });
    } catch (err) {
      setView({ status: HIDDEN.has(err?.response?.status) ? "hidden" : "failed", lessons: [], next: null, zone: null });
    }
  }, [read]);

  useEffect(() => { load(); }, [load]);

  const showOlder = async () => {
    if (older.busy || !view.next) return;
    setOlder({ busy: true, failed: false });
    try {
      const data = await read(view.next);
      if (!data) return;
      setView((v) => ({ ...v, lessons: [...v.lessons, ...data.lessons], next: data.next_before }));
      setOlder({ busy: false, failed: false });
    } catch {
      setOlder({ busy: false, failed: true });
    }
  };

  if (view.status === "hidden" || (view.status === "ready" && !view.lessons.length)) return null;
  return <section className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mt-4" data-testid="horse-group-lessons"
    aria-labelledby={`horse-group-lessons-${horseId}`}>
    <h2 id={`horse-group-lessons-${horseId}`} className="text-base font-semibold">Group Lessons</h2>
    {view.status === "loading" && <p className="text-sm text-equine-inkMuted mt-2">Loading group lessons…</p>}
    {view.status === "failed" && <div className="mt-2 space-y-2">
      <p role="alert" className="text-sm">This horse’s group lessons couldn’t be loaded.</p>
      <button type="button" className="btn-secondary text-sm !py-2 !px-3" onClick={load}>Try Again</button>
    </div>}
    {view.status === "ready" && <>
      <p className="text-sm text-equine-inkMuted mt-1">Newest first. The other horses in each lesson, and how many riders are booked.</p>
      <ul className="divide-y divide-equine-hairline" aria-label="Group lessons for this horse">
        {view.lessons.map((lesson, i) => <Lesson key={`${i}|${lesson.date}|${lesson.start_time}`} lesson={lesson} zone={view.zone} />)}
      </ul>
      {older.failed && <p role="alert" className="text-sm mt-2">Older lessons couldn’t be loaded. The ones above are unchanged.</p>}
      {view.next && <button type="button" className="btn-secondary text-sm !py-2 !px-3 mt-2" disabled={older.busy} onClick={showOlder}>
        {older.failed ? "Try Again" : "Show Older"}</button>}
    </>}
  </section>;
}
