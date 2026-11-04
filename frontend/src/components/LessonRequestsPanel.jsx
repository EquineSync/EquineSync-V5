import React, { useCallback, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-15-R001/R002: Find a lesson time and lesson requests, for the family member who may ask for a rider. A request is
// only a request: the trainer confirms by booking the lesson. Times load when the panel opens.
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `lesson-request-${Date.now()}-${Math.random().toString(36).slice(2)}`;
// A lesson's time reads on the barn's clock, wherever the family is.
const when = (value, zone) => {
  const date = new Date(value);
  if (!value || Number.isNaN(date.valueOf())) return "Time to be confirmed";
  const format = { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
  try {
    return date.toLocaleString([], { ...format, timeZone: zone || undefined });
  } catch {
    return date.toLocaleString([], format);
  }
};
const STATUS = { pending: "Waiting for the trainer", approved: "Approved", declined: "Declined", withdrawn: "Withdrawn" };
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return detail?.message || (typeof detail === "string" ? detail : fallback);
};
const key = (time) => `${time.opening_id}:${time.date}`;

export default function LessonRequestsPanel({ riders, onBooked }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState(null);
  const [failed, setFailed] = useState(false);
  const [chosen, setChosen] = useState({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  // One id per attempt, kept until the server answers, so a retry after a lost reply replays it. If the page reloads
  // the id goes, and the server's one-waiting-request rule still stops a second request.
  const attempts = useRef({});
  const loads = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setOpen(false); setView(null); setNotice(null); });
  const riderName = (id) => riders.find((rider) => rider.id === id)?.name || "This rider";

  const load = useCallback(async () => {
    const current = capture();
    const turn = ++loads.current; // only the newest load may fill the panel
    const latest = () => current() && turn === loads.current;
    setFailed(false);
    try {
      const [times, requests] = await Promise.all([
        api.get("/my-lessons/find-a-time", requestConfig), api.get("/my-lessons/booking-requests", requestConfig)]);
      if (!latest()) return;
      if (!Array.isArray(times.data?.times) || !Array.isArray(requests.data?.requests)) throw new Error("Unavailable");
      // A request on the list arrived, so an attempt with a lost reply is over: replaying its id would only return that
      // old row. A row from an earlier request can match too, which costs nothing for the same reason as above.
      requests.data.requests.forEach((row) => { delete attempts.current[`ask:${row.opening_id}:${row.date}:${row.rider_id}`]; });
      setView({ times: times.data.times, zone: times.data.barn_timezone, note: requests.data.note, requests: requests.data.requests });
    } catch {
      if (latest()) { setView(null); setFailed(true); }
    }
  }, [capture, requestConfig]);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next) { setNotice(null); load(); }
  };

  const send = async (attemptKey, post, done) => {
    if (busy) return;
    const current = capture();
    attempts.current[attemptKey] = attempts.current[attemptKey] || newRequestId();
    setBusy(true); setNotice(null);
    try {
      const reply = await post(attempts.current[attemptKey]);
      delete attempts.current[attemptKey];
      if (!current()) return;
      setNotice(typeof done === "function" ? done(reply?.data) : { ok: true, text: done });
      await load();
    } catch (error) {
      if (!current()) return;
      if (error?.response) { // the server answered: this attempt is over, and a new try is a new request
        delete attempts.current[attemptKey];
        setNotice({ ok: false, text: refusal(error, "That could not be done. Refresh and try again.") });
        await load();
      } else {
        setNotice({ ok: false, text: "We could not confirm that. Try again; it will not be sent twice." });
      }
    } finally {
      if (current()) setBusy(false);
    }
  };

  const ask = (time) => {
    const riderId = askable(time).includes(chosen[key(time)]) ? chosen[key(time)] : askable(time)[0];
    return send(`ask:${key(time)}:${riderId}`, (requestId) => api.post("/my-lessons/booking-requests", {
      request_id: requestId, kind: "opening", opening_id: time.opening_id, date: time.date, rider_id: riderId,
    }, requestConfig), (row) => (row?.status && row.status !== "pending"
      ? { ok: false, text: "That request was already answered. Check your requests, then ask again if you still want this time." }
      : { ok: true, text: "Your request is with the trainer. It isn't booked until they confirm it." }));
  };

  const withdraw = (request) => send(`withdraw:${request.id}`, (requestId) => api.post(
    `/my-lessons/booking-requests/${encodeURIComponent(request.id)}/withdraw`,
    { request_id: requestId, version: request.version }, requestConfig), "Request withdrawn.");

  if (locked) return null;
  // A rider already waiting on this time has nothing more to ask.
  const waiting = new Set((view?.requests || []).filter((row) => row.status === "pending" && row.opening_id)
    .map((row) => `${row.opening_id}:${row.date}:${row.rider_id}`));
  const askable = (time) => time.for_rider_ids.filter((id) => !waiting.has(`${key(time)}:${id}`));
  return <section className="bg-white border border-equine-cloud rounded-2xl p-6 mb-6" aria-label="Find a lesson time" data-testid="lesson-requests-panel">
    <button className="btn-secondary" type="button" aria-expanded={open} onClick={toggle}>Find a lesson time</button>
    {open && <div className="mt-4">
      {failed ? <div role="alert">Lesson times could not be loaded. <button className="underline" type="button" onClick={load}>Try again</button></div>
        : !view ? <p role="status">Loading lesson times…</p>
          : <>
            {notice && <p role={notice.ok ? "status" : "alert"} className={notice.ok ? "mb-3 text-equine-ink" : "mb-3 text-equine-amber"}>{notice.text}</p>}
            {view.note && <p className="text-sm text-equine-inkMuted mb-3">{view.note}</p>}
            <h3 className="font-semibold mb-3">Open times</h3>
            {view.times.filter((time) => !time.standing_for_rider_id).length === 0
              ? <p>No open lesson times right now. Your trainer publishes these when they have space.</p>
              : <ul className="space-y-3">
                {view.times.filter((time) => !time.standing_for_rider_id).map((time) => <li key={key(time)} className="border border-equine-cloud rounded-xl p-4">
                  <p className="font-medium">{when(time.start_time, view.zone)}</p>
                  <p>{time.duration_min} minutes{time.trainer_name ? ` with ${time.trainer_name}` : ""}</p>
                  {askable(time).length === 0 ? <p className="text-sm text-equine-inkMuted mt-2">You've asked for this time.</p> : <>
                    {askable(time).length > 1 && <label className="block mt-2">
                      <span className="text-sm text-equine-inkMuted">Rider</span>
                      <select className="block mt-1" value={askable(time).includes(chosen[key(time)]) ? chosen[key(time)] : askable(time)[0]}
                        onChange={(event) => setChosen((rows) => ({ ...rows, [key(time)]: event.target.value }))}>
                        {askable(time).map((id) => <option key={id} value={id}>{riderName(id)}</option>)}
                      </select>
                    </label>}
                    <button className="btn-primary mt-3" type="button" disabled={busy} onClick={() => ask(time)}>
                      {askable(time).length === 1 ? `Ask for this time for ${riderName(askable(time)[0])}` : "Ask for this time"}
                    </button>
                  </>}
                </li>)}
              </ul>}
            {view.times.some((time) => time.standing_for_rider_id) && <>
              <h3 className="font-semibold mt-6 mb-3">Your standing times</h3>
              <ul className="space-y-2">
                {view.times.filter((time) => time.standing_for_rider_id).map((time) => <li key={key(time)}>
                  {when(time.start_time, view.zone)} · {riderName(time.standing_for_rider_id)}{time.trainer_name ? ` with ${time.trainer_name}` : ""}
                </li>)}
              </ul>
            </>}
            <h3 className="font-semibold mt-6 mb-3">Your requests</h3>
            {view.requests.length === 0 ? <p>No lesson requests yet.</p> : <ul className="space-y-3">
              {view.requests.map((request) => <li key={request.id} className="border border-equine-cloud rounded-xl p-4">
                <p className="font-medium">{when(request.start_time, view.zone)}</p>
                <p>{riderName(request.rider_id)}{request.trainer_name ? ` with ${request.trainer_name}` : ""}</p>
                <p>{STATUS[request.status] || request.status}</p>
                {request.outside_limits && request.status === "pending" && <p className="text-sm text-equine-inkMuted">This is outside the trainer's usual booking window, so it's theirs to decide.</p>}
                {request.status === "declined" && request.decision_reason && <p className="text-sm text-equine-inkMuted">{request.decision_reason}</p>}
                {request.status === "approved" && onBooked && <button className="underline text-sm mt-1" type="button" onClick={onBooked}>Show it in my schedule</button>}
                {request.status === "pending" && <button className="btn-secondary mt-3" type="button" disabled={busy} onClick={() => withdraw(request)}>Withdraw request</button>}
              </li>)}
            </ul>}
          </>}
    </div>}
  </section>;
}
