// FF-07-R002 slice R: a lessee's planned rides on a leased horse (founder, 3 Nov 2026). The lessee plans and cancels
// rides and records whether each one happened; the owner and barn management see every ride. The backend decides
// everything (the lease's rights, the rolling 7-day limit, short notice flagged to the owner, overlaps, Safety
// Stops); this panel only asks and shows. It hides itself while the feature is off or the viewer may not see rides.
import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { StatusPill } from "./Primitives";

const STATUS_TONE = { planned: "success", ridden: "neutral", not_ridden: "neutral", cancelled: "neutral" };
const STATUS_LABEL = { planned: "planned", ridden: "ridden", not_ridden: "not ridden", cancelled: "cancelled" };

const detailText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

const fmtWhen = (iso) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
};

export default function PlannedRidesPanel({ horseId, className = "" }) {
  const { user } = useAuth();
  const [rides, setRides] = useState(null);
  const [canPlan, setCanPlan] = useState(false);
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);
  const [when, setWhen] = useState("");
  const [minutes, setMinutes] = useState(60);
  const [note, setNote] = useState("");

  const load = useCallback(() => api.get(`/horses/${horseId}/planned-rides`)
    .then((r) => { setRides(r.data?.items || []); setCanPlan(r.data?.can_plan === true); })
    .catch((err) => { if ([403, 404].includes(err?.response?.status)) setHidden(true); else setRides([]); }), [horseId]);
  useEffect(() => { load(); }, [load]);

  if (hidden || rides === null) return null;
  const now = Date.now();
  const upcoming = rides.filter((r) => r.status === "planned" && new Date(r.start_time).getTime() > now);
  const past = rides.filter((r) => !upcoming.includes(r));
  const mine = (r) => r.rider_user_id === user?.id || r.created_by_user_id === user?.id;
  const manages = ["admin", "barn_manager"].includes(String(user?.role || "").toLowerCase());

  const book = async (e) => {
    e.preventDefault();
    const start = new Date(when);
    if (!when || Number.isNaN(start.getTime())) { toast.error("Choose a date and time."); return; }
    setBusy(true);
    try {
      const { data } = await api.post(`/horses/${horseId}/planned-rides`, {
        start_time: start.toISOString(), duration_min: Number(minutes) || 60, note: note.trim() || null,
        request_id: `pr-${user?.id || "u"}-${start.getTime()}`,
      });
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

  const Row = ({ ride }) => {
    const started = new Date(ride.start_time).getTime() <= now;
    const canChange = mine(ride) || manages;
    return (
      <li className="rounded border border-equine-hairline p-2 text-[13px]" data-testid={`planned-ride-${ride.id}`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>{fmtWhen(ride.start_time)} · {ride.duration_min} min{ride.note ? ` · ${ride.note}` : ""}</span>
          <span className="flex items-center gap-2">
            {ride.short_notice && <StatusPill tone="warning">short notice</StatusPill>}
            <StatusPill tone={STATUS_TONE[ride.status] || "neutral"}>{STATUS_LABEL[ride.status] || ride.status}</StatusPill>
          </span>
        </div>
        {canChange && ride.status === "planned" && (
          <div className="mt-1 flex gap-3 text-[12px]">
            {!started && <button type="button" className="underline" disabled={busy} data-testid={`planned-ride-cancel-${ride.id}`}
              onClick={() => act(ride, "cancel", undefined, "Ride cancelled; the owner is told.")}>Cancel</button>}
            {started && <>
              <button type="button" className="underline" disabled={busy} data-testid={`planned-ride-ridden-${ride.id}`}
                onClick={() => act(ride, "outcome", { ridden: true }, "Recorded as ridden.")}>Ridden</button>
              <button type="button" className="underline" disabled={busy} data-testid={`planned-ride-not-ridden-${ride.id}`}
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
      {canPlan && <form onSubmit={book} className="flex flex-wrap items-end gap-2 mb-3 text-[13px]" data-testid="planned-ride-form">
        <label className="flex flex-col">
          <span className="text-[12px]">When</span>
          <input type="datetime-local" value={when} disabled={busy} onChange={(e) => setWhen(e.target.value)}
            className="border rounded px-2 py-1" data-testid="planned-ride-when" />
        </label>
        <label className="flex flex-col">
          <span className="text-[12px]">Minutes</span>
          <input type="number" min={15} max={480} value={minutes} disabled={busy} onChange={(e) => setMinutes(e.target.value)}
            className="border rounded px-2 py-1 w-24" data-testid="planned-ride-minutes" />
        </label>
        <label className="flex flex-col flex-1 min-w-[160px]">
          <span className="text-[12px]">Note (optional)</span>
          <input value={note} maxLength={500} disabled={busy} onChange={(e) => setNote(e.target.value)}
            className="border rounded px-2 py-1" data-testid="planned-ride-note" />
        </label>
        <button type="submit" disabled={busy} className="underline" data-testid="planned-ride-submit">Plan a ride</button>
      </form>}
      {upcoming.length === 0 && past.length === 0 && <p className="text-[12px]">No rides planned yet.</p>}
      {upcoming.length > 0 && <ul className="space-y-2" data-testid="planned-rides-upcoming">{upcoming.map((r) => <Row key={r.id} ride={r} />)}</ul>}
      {past.length > 0 && (
        <details className="mt-3 text-[12px]">
          <summary>Earlier and cancelled rides ({past.length})</summary>
          <ul className="space-y-2 mt-2" data-testid="planned-rides-past">{past.map((r) => <Row key={r.id} ride={r} />)}</ul>
        </details>
      )}
    </div>
  );
}
