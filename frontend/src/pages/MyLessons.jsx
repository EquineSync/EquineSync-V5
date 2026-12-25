import React, { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import LessonPreparation from "../components/LessonPreparation";
import PracticePhotoConsents from "../components/PracticePhotoConsents";
import PracticeList from "../components/PracticeList";
import LessonRequestsPanel from "../components/LessonRequestsPanel";
import FamilyGroupLessons from "../components/FamilyGroupLessons";
import FamilyGroupParticipants from "../components/FamilyGroupParticipants";
import { groupName, isGroupLabel } from "../lib/groupLessonNames";
import LessonCancel from "../components/LessonCancel";
import LessonMove from "../components/LessonMove";
import { riderProfilePath } from "../lib/riderProfiles";
import { barnTime } from "../lib/barnTime";
import { purchaseExpiry } from "../lib/packageExpiry";
import AllowanceUses from "../components/AllowanceUses";

const FAMILY_ROLES = new Set(["parent", "rider", "horse_owner"]);

export default function MyLessons() {
  const { user } = useAuth();
  if (!user || !FAMILY_ROLES.has(user.role)) return <p role="status">Your lesson workspace is unavailable in this context.</p>;
  return <MyLessonsWorkspace key={JSON.stringify([user.id, activeBarn?.get?.() || user.barn_id, user.role, user.minor_status])} />;
}

function MyLessonsWorkspace() {
  const [data, setData] = useState(null);
  const expiry = (row) => purchaseExpiry(row, undefined, data?.barn_timezone); // it is a cutoff against lesson times
  const groupAttempts = useRef(new Map());
  const scheduleHeadings = useRef(new Map());
  const focusAfterRefresh = useRef(null);
  const joinReceipt = useRef(null);
  const [groupNotice, setGroupNotice] = useState(null);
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
      const receipt = joinReceipt.current;
      if (receipt) {
        const currentBooking = result.group_schedule_unavailable !== true && Array.isArray(result.group_bookings)
          && result.group_bookings.some(row => row.lesson_id === receipt.lesson_id && row.opening_id === receipt.opening_id
            && row.date === receipt.date && row.rider_id === receipt.rider_id);
        setGroupNotice(currentBooking ? "Group lesson booked." : "Your earlier booking request was confirmed. Check your current schedule below.");
        joinReceipt.current = null;
      }
    }).catch(() => { if (current()) { setData(null); setError(true); } });
    return () => { mounted = false; };
  }, [attempt, capture, requestConfig, locked]);

  const refresh = () => { joinReceipt.current = null; setGroupNotice(null); setAttempt(value => value + 1); };
  useEffect(() => {
    if (data && focusAfterRefresh.current) {
      scheduleHeadings.current.get(focusAfterRefresh.current)?.focus();
      focusAfterRefresh.current = null;
    }
  }, [data]);
  const offeredGroups = data?.group_lessons_available === true;
  const groupFinder = offeredGroups && <FamilyGroupLessons riders={data.riders} zone={data.barn_timezone} attempts={groupAttempts}
    onSchedule={riderId => { focusAfterRefresh.current = riderId; refresh(); }}
    onBooked={receipt => { focusAfterRefresh.current = receipt.rider_id; joinReceipt.current = receipt; setAttempt(value => value + 1); }} />;
  if (locked) return <p role="status">Your lesson workspace is locked. Reopen after signing in.</p>;
  return <main className="max-w-5xl mx-auto pb-20 lg:pb-8" data-testid="my-lessons-page">
    <header className="mb-7">
      <h1 className="font-display text-4xl text-equine-ink"><Link to="/my-lessons">My Lessons</Link></h1>
      <p className="mt-3 text-equine-inkMuted">Your linked riders, lesson schedule and recorded lesson allowances.</p>
      <button className="btn-secondary mt-4" type="button" onClick={refresh}>Refresh lessons</button>
    </header>
    <PracticePhotoConsents />
    {offeredGroups && data.group_schedule_unavailable === true && <p role="alert" className="mb-4">
      Your booked group lessons could not be loaded. Use Refresh lessons to try again.
    </p>}
    {groupNotice && offeredGroups && <p role="status" className="mb-4">{groupNotice}</p>}
    {data?.lesson_requests_available
      ? <LessonRequestsPanel riders={data.riders} onBooked={refresh}>{groupFinder}</LessonRequestsPanel> : groupFinder}
    {error ? <div role="alert">Your lesson information could not be loaded. Refresh to try again.</div>
      : !data ? <p role="status">Loading your lessons…</p>
        : data.riders.length === 0 ? <p role="status">No rider profile is currently linked to this account. Ask your trainer or barn manager to review the connection.</p>
          : data.riders.map((rider) => {
            const lessons = data.lessons.filter((row) => row.rider_id === rider.id);
            const bookings = (offeredGroups && data.group_schedule_unavailable !== true && Array.isArray(data.group_bookings) ? data.group_bookings : []).filter(booking => booking.rider_id === rider.id);
            const remaining = new Map(bookings.map(booking => [booking.lesson_id, booking]));
            const schedule = lessons.map(lesson => {
              const booking = remaining.get(lesson.id);
              remaining.delete(lesson.id);
              return { lesson, booking };
            });
            for (const booking of remaining.values()) schedule.push({ booking });
            if (bookings.length) schedule.sort((a, b) => Date.parse((a.lesson || a.booking).start_time) - Date.parse((b.lesson || b.booking).start_time));
            const allowances = data.allowances.filter((row) => row.rider_id === rider.id);
            return <section key={rider.id} className="bg-white border border-equine-hairline rounded-2xl p-6 mb-6" aria-label={`${rider.name} lessons`}>
              <h2 className="font-display text-2xl text-equine-ink" tabIndex={-1}
                ref={node => { if (node) scheduleHeadings.current.set(rider.id, node); else scheduleHeadings.current.delete(rider.id); }}>{rider.name}</h2>
              {data.practice_available === true && <Link className="underline" to={riderProfilePath(rider.id)}
                aria-label={`Rider profile for ${rider.name}`}>Rider profile</Link>}
              <h3 className="font-semibold mt-5 mb-3">Schedule</h3>
              {schedule.length === 0 ? <p>No lessons are currently available for this rider.</p> : <ul className="space-y-3">
                {schedule.map(({ lesson, booking }) => {
                  // A substitute's effective booking can appear without an ordinary, cancellable lesson row.
                  const row = lesson || booking;
                  const group = row.group === true || Boolean(booking);
                  const trainer = booking ? (isGroupLabel(booking.trainer_name) ? booking.trainer_name : "Trainer")
                    : group ? groupName(row.trainer_name, "Trainer") : row.trainer_name;
                  return <li key={lesson?.id || booking.lesson_id} className="border border-equine-hairline rounded-xl p-4">
                    {group && <p className="font-semibold">Group lesson</p>}
                    <p className="font-medium">{barnTime(row.start_time, data.barn_timezone)}</p>
                    <p>{row.duration_min ? `${row.duration_min} minutes · ` : ""}{lesson?.status || "scheduled"}</p>
                    {trainer && <p>Trainer: {trainer}</p>}
                    {lesson?.horse_name && <p>Horse: {lesson.horse_name}</p>}
                    {lesson?.location_name && <p>Location: {lesson.location_name}</p>}
                    {booking && <FamilyGroupParticipants key={JSON.stringify([booking.opening_id, booking.date, booking.rider_id])} booking={booking} />}
                    {data.cancellable_rider_ids && lesson?.outcome?.attendance === "late_cancel" && <p>Late cancel</p>}
                    {lesson && data.cancellable_rider_ids?.includes(rider.id) && <LessonCancel lesson={lesson} requestConfig={requestConfig} onChanged={refresh} />}
                    {lesson && data.movable_rider_ids?.includes(rider.id) && <LessonMove lesson={lesson} riderId={rider.id} zone={data.barn_timezone}
                      requestConfig={requestConfig} onChanged={refresh} />}
                    {lesson && <LessonPreparation lessonId={lesson.id} zone={data.barn_timezone} />}
                  </li>;
                })}
              </ul>}
              {data.practice_available && <PracticeList riderId={rider.id} zone={data.barn_timezone} />}
              <h3 className="font-semibold mt-6 mb-3">Lesson Allowances</h3>
              {allowances.length === 0 ? <p>No current allowance information is available here. Your trainer can confirm your lesson arrangement.</p> : <ul className="space-y-3">
                {allowances.map((row) => <li key={row.id} className="border border-equine-hairline rounded-xl p-4">
                  <p className="font-medium">{row.label}</p>
                  {row.kind === "package_credits" ? <><p>Package credits: {row.remaining} remaining of {row.total}.</p>
                    {/* FF-14-R007 (b): the number alone; the reason is on the purchase, for its buyer. */}
                    {Number.isInteger(row.removed_credits) && row.removed_credits > 0 && <p className="text-sm text-equine-inkMuted" data-testid={`my-lessons-removed-${row.id}`}>
                      {`${row.removed_credits} lesson credit${row.removed_credits === 1 ? "" : "s"} removed by your trainer.`}</p>}
                    {expiry(row) && <p className={expiry(row).expired ? "text-sm text-equine-clay" : "text-sm text-equine-inkMuted"} data-testid={`my-lessons-expiry-${row.id}`}>{expiry(row).text}</p>}</>
                    : <><p>Contract allowance: {row.count} {row.unit} {row.period === "weekly" ? "per week" : row.period === "monthly" ? "per month" : "for the contract term"}.</p>
                      {row.current_period ? <>
                        <p>{row.current_period.used_quarters / 4} used · {row.current_period.remaining_quarters / 4} remaining of {row.current_period.total_quarters / 4} {row.unit}</p>
                        <p className="text-sm text-equine-inkMuted">{row.current_period.start} through {row.current_period.end || "open end"} ({row.current_period.zone})</p>
                      </> : <p className="text-sm text-equine-inkMuted">This is the included contract allowance. A remaining balance is not calculated here.</p>}</>}
                  <AllowanceUses row={row} zone={data.barn_timezone} />
                </li>)}
              </ul>}
            </section>;
          })}
  </main>;
}
