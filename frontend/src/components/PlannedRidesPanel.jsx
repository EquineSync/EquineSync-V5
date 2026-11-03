// FF-07-R002 slice R: a lessee's planned rides on a leased horse (founder, 3 Nov 2026). The lessee plans and cancels
// rides and records whether each one happened; the owner and barn management see every ride. The backend decides
// everything (the lease's rights, the rolling 7-day limit, short notice flagged to the owner, overlaps, Safety
// Stops); this panel only asks and shows. It hides itself while the feature is off or the viewer may not see rides.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { StatusPill } from "./Primitives";

const STATUS_TONE = { planned: "success", ridden: "neutral", not_ridden: "neutral", cancelled: "neutral" };
const STATUS_LABEL = { planned: "planned", ridden: "ridden", not_ridden: "not ridden", cancelled: "cancelled" };
// Why a ride was cancelled, when it was not the rider's own choice: a lease that ended is never a late cancel.
const CANCEL_REASON = { lease_ended: "Cancelled: the lease ended" };

const detailText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;

const fmtWhen = (iso) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
};

export default function PlannedRidesPanel({ horseId, className = "" }) {
  const { user } = useAuth();
  const [rides, setRides] = useState(null);
  const [canPlan, setCanPlan] = useState(false);
  const [manages, setManages] = useState(false);
  const [loadError, setLoadError] = useState(false);
  // The lease's exercise minimum against every session the horse was ridden or worked, by kind (founder: the owner
  // can see it; counts only, never who rode or taught).
  const [exercise, setExercise] = useState([]);
  // One id per booking attempt: a retried submit of the same attempt is safe, and a new attempt is never mistaken
  // for an earlier ride (a new id after each success or edit).
  const attempt = useRef(null);
  const freshAttempt = () => { attempt.current = `pr-${user?.id || "u"}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`; };
  if (attempt.current === null) freshAttempt();
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);
  const [when, setWhen] = useState("");
  const [minutes, setMinutes] = useState(60);
  const [note, setNote] = useState("");

  const load = useCallback(() => api.get(`/horses/${horseId}/planned-rides`)
    .then((r) => { setRides(r.data?.items || []); setCanPlan(r.data?.can_plan === true);
      setManages(r.data?.viewer_manages === true); setLoadError(false); })
    .catch((err) => { if ([403, 404].includes(err?.response?.status)) setHidden(true); else { setLoadError(true); setRides([]); } }), [horseId]);
  useEffect(() => { load(); }, [load]);
  const loadExercise = useCallback(() => api.get(`/horses/${horseId}/planned-rides/exercise`)
    .then((r) => setExercise((r.data?.items || []).filter((ex) => typeof ex?.minimum_per_week === "number")))
    .catch(() => setExercise([])), [horseId]);
  useEffect(() => { loadExercise(); }, [loadExercise, rides]);

  if (hidden || rides === null) return null;
  const now = Date.now();
  const startsAt = (r) => new Date(r.start_time).getTime();
  const upcoming = rides.filter((r) => r.status === "planned" && startsAt(r) > now);
  // Started rides still waiting for "ridden" or "didn't ride" stay in view.
  const awaiting = rides.filter((r) => r.status === "planned" && startsAt(r) <= now);
  const past = rides.filter((r) => r.status !== "planned");
  const mine = (r) => r.rider_user_id === user?.id || r.created_by_user_id === user?.id;

  const book = async (e) => {
    e.preventDefault();
    const start = new Date(when);
    if (!when || Number.isNaN(start.getTime())) { toast.error("Choose a date and time."); return; }
    setBusy(true);
    try {
      const { data } = await api.post(`/horses/${horseId}/planned-rides`, {
        start_time: start.toISOString(), duration_min: Number(minutes) || 60, note: note.trim() || null,
        request_id: attempt.current,
      });
      freshAttempt();
      toast.success(data.ride?.short_notice
        ? "Ride planned. It is less notice than the lease asks for, so the owner is told so."
        : "Ride planned; the owner is told.");
      setWhen(""); setNote("");
      await load();
    } catch (err) {
      toast.error(detailText(err, "Could not plan the ride."));
    } finally {
      setBusy(false);
    }
  };

  const act = async (ride, path, body, done) => {
    setBusy(true);
    try {
      await api.post(`/horses/${horseId}/planned-rides/${ride.id}/${path}`, body);
      toast.success(done);
      await load();
    } catch (err) {
      toast.error(detailText(err, "Could not update the ride."));
    } finally {
      setBusy(false);
    }
  };

  const row = (ride) => {
    const started = startsAt(ride) <= now;
    const label = fmtWhen(ride.start_time);
    const canChange = mine(ride) || manages;
    return (
      <li key={ride.id} className="rounded border border-equine-hairline p-2 text-[13px]" data-testid={`planned-ride-${ride.id}`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>{fmtWhen(ride.start_time)} · {ride.duration_min} min{ride.note ? ` · ${ride.note}` : ""}</span>
          <span className="flex items-center gap-2">
            {ride.short_notice && <StatusPill tone="warning">short notice</StatusPill>}
            <StatusPill tone={STATUS_TONE[ride.status] || "neutral"}>
              {(ride.status === "cancelled" && CANCEL_REASON[ride.cancelled_reason]) || STATUS_LABEL[ride.status] || ride.status}
            </StatusPill>
          </span>
        </div>
        {canChange && ride.status === "planned" && (
          <div className="mt-1 flex gap-3 text-[12px]">
            {!started && <button type="button" className="underline" disabled={busy} data-testid={`planned-ride-cancel-${ride.id}`}
              aria-label={`Cancel the ride on ${label}`}
              onClick={() => (startsAt(ride) <= Date.now()
                ? toast.error("This ride has started; record whether it was ridden instead.")
                : act(ride, "cancel", undefined, "Ride cancelled; the owner is told."))}>Cancel</button>}
            {started && <>
              <button type="button" className="underline" disabled={busy} data-testid={`planned-ride-ridden-${ride.id}`}
                aria-label={`Record the ride on ${label} as ridden`}
                onClick={() => act(ride, "outcome", { ridden: true }, "Recorded as ridden.")}>Ridden</button>
              <button type="button" className="underline" disabled={busy} data-testid={`planned-ride-not-ridden-${ride.id}`}
                aria-label={`Record the ride on ${label} as not ridden`}
                onClick={() => act(ride, "outcome", { ridden: false }, "Recorded as not ridden.")}>Didn't ride</button>
            </>}
          </div>
        )}
      </li>
    );
  };

  return (
    <div className={className} data-testid="planned-rides-panel">
      <div className="label-eyebrow mb-2">Planned rides</div>
      {exercise.map((ex, i) => {
        const done = ex.worked_last_7_days || {};
        const next = ex.upcoming_next_7_days || {};
        const ahead = (next.planned_rides || 0) + (next.lessons || 0);
        return (
          <p key={ex.lease_id || i} className="text-[12px] mb-2" data-testid="planned-rides-exercise">
            {exercise.length > 1 ? `Lease ${i + 1}: ` : ""}Exercise minimum: worked {done.total || 0} of {ex.minimum_per_week} times
            in the last 7 days ({count(done.planned_rides || 0, "ride", "rides")}, {count(done.lessons || 0, "lesson", "lessons")},
            {" "}{count(done.training || 0, "training session", "training sessions")})
            {ahead ? `; ${ahead} booked in the next 7` : ""}.{" "}
            <StatusPill tone={ex.met ? "success" : "warning"}>{ex.met ? "met" : "below the minimum"}</StatusPill>
          </p>
        );
      })}
      {canPlan && <form onSubmit={book} className="flex flex-wrap items-end gap-2 mb-3 text-[13px]" data-testid="planned-ride-form">
        <label className="flex flex-col">
          <span className="text-[12px]">When</span>
          <input type="datetime-local" value={when} disabled={busy} onChange={(e) => { setWhen(e.target.value); freshAttempt(); }}
            className="border rounded px-2 py-1" data-testid="planned-ride-when" />
        </label>
        <label className="flex flex-col">
          <span className="text-[12px]">Minutes</span>
          <input type="number" min={15} max={480} value={minutes} disabled={busy} onChange={(e) => { setMinutes(e.target.value); freshAttempt(); }}
            className="border rounded px-2 py-1 w-24" data-testid="planned-ride-minutes" />
        </label>
        <label className="flex flex-col flex-1 min-w-[160px]">
          <span className="text-[12px]">Note (optional)</span>
          <input value={note} maxLength={500} disabled={busy} onChange={(e) => { setNote(e.target.value); freshAttempt(); }}
            className="border rounded px-2 py-1" data-testid="planned-ride-note" />
        </label>
        <button type="submit" disabled={busy} className="underline" data-testid="planned-ride-submit">Plan a ride</button>
      </form>}
      {loadError && <p role="alert" className="text-[12px]">Planned rides could not be loaded. <button type="button" className="underline" onClick={load}>Try again</button></p>}
      {!loadError && rides.length === 0 && <p className="text-[12px]">No rides planned yet.</p>}
      {awaiting.length > 0 && (
        <div className="mb-2">
          <div className="text-[12px]">Waiting for whether it was ridden</div>
          <ul className="space-y-2" data-testid="planned-rides-awaiting">{awaiting.map(row)}</ul>
        </div>
      )}
      {upcoming.length > 0 && <ul className="space-y-2" data-testid="planned-rides-upcoming">{upcoming.map(row)}</ul>}
      {past.length > 0 && (
        <details className="mt-3 text-[12px]">
          <summary>Earlier and cancelled rides ({past.length})</summary>
          <ul className="space-y-2 mt-2" data-testid="planned-rides-past">{past.map(row)}</ul>
        </details>
      )}
    </div>
  );
}
