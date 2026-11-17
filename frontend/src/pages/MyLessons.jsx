import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import LessonPreparation from "../components/LessonPreparation";
import PracticeList from "../components/PracticeList";
import LessonRequestsPanel from "../components/LessonRequestsPanel";
import LessonCancel from "../components/LessonCancel";
import LessonMove from "../components/LessonMove";
import { barnTime } from "../lib/barnTime";
import { purchaseExpiry } from "../lib/packageExpiry";

const FAMILY_ROLES = new Set(["parent", "rider", "horse_owner"]);

export default function MyLessons() {
  const { user } = useAuth();
  if (!user || !FAMILY_ROLES.has(user.role)) return <p role="status">Your lesson workspace is unavailable in this context.</p>;
  return <MyLessonsWorkspace key={JSON.stringify([user.id, activeBarn?.get?.() || user.barn_id, user.role, user.minor_status])} />;
}

function MyLessonsWorkspace() {
  const [data, setData] = useState(null);
  const expiry = (row) => purchaseExpiry(row, undefined, data?.barn_timezone); // it is a cutoff against lesson times
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => setData(null));
  useEffect(() => {
    let mounted = true;
    const context = capture();
    const current = () => mounted && context();
    if (locked || !current()) return undefined;
    setData(null); setError(false);
    api.get("/my-lessons", requestConfig).then(({ data: result }) => {
      if (!current()) return;
      if (!Array.isArray(result?.riders) || !Array.isArray(result?.lessons) || !Array.isArray(result?.allowances)) throw new Error("Unavailable");
      setData(result);
    }).catch(() => { if (current()) { setData(null); setError(true); } });
    return () => { mounted = false; };
  }, [attempt, capture, requestConfig, locked]);

  if (locked) return <p role="status">Your lesson workspace is locked. Reopen after signing in.</p>;
  return <main className="max-w-5xl mx-auto pb-20 lg:pb-8" data-testid="my-lessons-page">
    <header className="mb-7">
      <h1 className="font-display text-4xl text-equine-ink"><Link to="/my-lessons">My lessons</Link></h1>
      <p className="mt-3 text-equine-inkMuted">Your linked riders, lesson schedule and recorded lesson allowances.</p>
      <button className="btn-secondary mt-4" type="button" onClick={() => setAttempt((value) => value + 1)}>Refresh lessons</button>
    </header>
    {data?.lesson_requests_available && <LessonRequestsPanel riders={data.riders} onBooked={() => setAttempt((value) => value + 1)} />}
    {error ? <div role="alert">Your lesson information could not be loaded. Refresh to try again.</div>
      : !data ? <p role="status">Loading your lessons…</p>
        : data.riders.length === 0 ? <p role="status">No rider profile is currently linked to this account. Ask your trainer or barn manager to review the connection.</p>
          : data.riders.map((rider) => {
            const lessons = data.lessons.filter((row) => row.rider_id === rider.id);
            const allowances = data.allowances.filter((row) => row.rider_id === rider.id);
            return <section key={rider.id} className="bg-white border border-equine-hairline rounded-2xl p-6 mb-6" aria-label={`${rider.name} lessons`}>
              <h2 className="font-display text-2xl text-equine-ink">{rider.name}</h2>
              <h3 className="font-semibold mt-5 mb-3">Schedule</h3>
              {lessons.length === 0 ? <p>No lessons are currently available for this rider.</p> : <ul className="space-y-3">
                {lessons.map((lesson) => <li key={lesson.id} className="border border-equine-hairline rounded-xl p-4">
                  <p className="font-medium">{barnTime(lesson.start_time, data.barn_timezone)}</p>
                  <p>{lesson.duration_min ? `${lesson.duration_min} minutes · ` : ""}{lesson.status}</p>
                  {lesson.trainer_name && <p>Trainer: {lesson.trainer_name}</p>}
                  {lesson.horse_name && <p>Horse: {lesson.horse_name}</p>}
                  {lesson.location_name && <p>Location: {lesson.location_name}</p>}
                  {data.cancellable_rider_ids && lesson.outcome?.attendance === "late_cancel" && <p>Late cancel</p>}
                  {data.cancellable_rider_ids?.includes(rider.id) && <LessonCancel lesson={lesson} requestConfig={requestConfig} onChanged={() => setAttempt((value) => value + 1)} />}
                  {data.movable_rider_ids?.includes(rider.id) && <LessonMove lesson={lesson} riderId={rider.id} zone={data.barn_timezone}
                    requestConfig={requestConfig} onChanged={() => setAttempt((value) => value + 1)} />}
                  <LessonPreparation lessonId={lesson.id} zone={data.barn_timezone} />
                </li>)}
              </ul>}
              {data.practice_available && <PracticeList riderId={rider.id} zone={data.barn_timezone} />}
              <h3 className="font-semibold mt-6 mb-3">Lesson allowances</h3>
              {allowances.length === 0 ? <p>No current allowance information is available here. Your trainer can confirm your lesson arrangement.</p> : <ul className="space-y-3">
                {allowances.map((row) => <li key={row.id} className="border border-equine-hairline rounded-xl p-4">
                  <p className="font-medium">{row.label}</p>
                  {row.kind === "package_credits" ? <><p>Package credits: {row.remaining} remaining of {row.total}.</p>
                    {expiry(row) && <p className={expiry(row).expired ? "text-sm text-equine-clay" : "text-sm text-equine-inkMuted"} data-testid={`my-lessons-expiry-${row.id}`}>{expiry(row).text}</p>}</>
                    : <><p>Contract allowance: {row.count} {row.unit} {row.period === "weekly" ? "per week" : row.period === "monthly" ? "per month" : "for the contract term"}.</p>
                      <p className="text-sm text-equine-inkMuted">This is the included contract allowance. A remaining balance is not calculated here.</p></>}
                </li>)}
              </ul>}
            </section>;
          })}
  </main>;
}
