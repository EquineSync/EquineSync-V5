import React, { useCallback, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { barnTime } from "../lib/barnTime";

// FF-15-R001/R002: Find a lesson time and lesson requests, for the family member who may ask for a rider. A request is
// only a request: the trainer confirms by booking the lesson. Times load when the panel opens.
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `lesson-request-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const when = (value, zone) => barnTime(value, zone, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const STATUS = { pending: "Waiting for the trainer", approved: "Approved", declined: "Declined", withdrawn: "Withdrawn" };
const ALLOWANCE_LABELS = new Map([
  ["available", "Estimated allowance available for this request."],
  ["exhausted", "Estimated allowance insufficient for this request."],
  ["unavailable", "Allowance estimate unavailable."],
]);
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return detail?.message || (typeof detail === "string" ? detail : fallback);
};
const key = (time) => `${time.opening_id}:${time.date}`;
const choiceKey = (openingId, riderId) => `${openingId}:${riderId}`;
const TRAINER_CHOOSES = ""; // no horse named: the trainer assigns one, as when the option is off
const HORSE_READ_MS = 10000; // the times wait for these reads, so one that hangs counts as failed and the times show

export default function LessonRequestsPanel({ riders, onBooked, children }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState(null);
  const [failed, setFailed] = useState(false);
  const [chosen, setChosen] = useState({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  // FF-15-R004: each rider's lesson horses with an opening's trainer, read by the opening so no trainer id is needed.
  // Only a reply naming horses offers a choice; the switch off, or anything else, leaves the horse to the trainer.
  const [choices, setChoices] = useState({});
  const [horsePicked, setHorsePicked] = useState({});
  const askHorse = useRef({}); // the horse ({id, name} or null) an open attempt sends, so a retry sends the same body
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
      const pairs = new Map();
      times.data.times.filter((time) => !time.standing_for_rider_id).forEach((time) => (time.for_rider_ids || [])
        .forEach((riderId) => pairs.set(choiceKey(time.opening_id, riderId), { opening_id: time.opening_id, rider_id: riderId })));
      const readOne = ([pair, params]) => api.get("/my-lessons/horse-choices", { ...requestConfig, params, timeout: HORSE_READ_MS })
        .then((reply) => [pair, reply?.data?.enabled === true && Array.isArray(reply.data.horses) ? { horses: reply.data.horses } : null])
        .catch((error) => [pair, error?.response && error.response.status < 500 ? null : { failed: true }, error?.response]);
      // One read first: with the option switched off the server answers 404 "Not found" (an opening it won't show is
      // "Opening not found"), and then no other pair is read.
      const [first, ...rest] = [...pairs.entries()];
      const firstRead = first ? await readOne(first) : null;
      const off = firstRead?.[2]?.status === 404 && firstRead[2].data?.detail === "Not found";
      const read = firstRead ? [firstRead, ...(off ? [] : await Promise.all(rest.map(readOne)))] : [];
      if (!latest()) return;
      // The times and their horses together, so no selector shows a list from an earlier load.
      setChoices(Object.fromEntries(read.filter(([, choice]) => choice).map(([pair, choice]) => [pair, choice])));
      setView({ times: times.data.times, zone: times.data.barn_timezone, note: requests.data.note, requests: requests.data.requests });
    } catch {
      if (latest()) { setView(null); setFailed(true); }
    }
  }, [capture, requestConfig]);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    // Opening reads afresh and shows nothing from before meanwhile, so no time or horse list from an earlier load is offered.
    if (next) { setNotice(null); setView(null); setChoices({}); load(); }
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

  const riderFor = (time) => (askable(time).includes(chosen[key(time)]) ? chosen[key(time)] : askable(time)[0]);
  const horsesFor = (time, riderId) => choices[choiceKey(time.opening_id, riderId)]?.horses || [];
  const attemptOf = (time, riderId) => `ask:${key(time)}:${riderId}`;
  // While an attempt is open, the horse it sends (or null for none); otherwise undefined.
  const heldHorse = (time, riderId) => {
    const attempt = attemptOf(time, riderId);
    return attempts.current[attempt] ? askHorse.current[attempt] ?? null : undefined;
  };
  // What the selector offers: the list, and a held horse that has since left it, so the screen shows what a retry sends.
  const optionsFor = (time, riderId) => {
    const held = heldHorse(time, riderId);
    const listed = horsesFor(time, riderId);
    return held && !listed.some((horse) => horse.id === held.id) ? [...listed, held] : listed;
  };
  // The horse on screen: while an attempt is open, the one it sends (none if the pick had left the list when the family
  // asked); otherwise the family's pick. A pick that left the list matches no option, so the selector reads "Let the
  // trainer choose", and ask() sends no horse for it.
  const horseFor = (time, riderId) => {
    const held = heldHorse(time, riderId);
    if (held !== undefined) return held?.id || TRAINER_CHOOSES;
    return horsePicked[attemptOf(time, riderId)] || TRAINER_CHOOSES;
  };

  const ask = (time) => {
    const riderId = riderFor(time);
    const attempt = attemptOf(time, riderId);
    if (!attempts.current[attempt]) {
      const picked = horseFor(time, riderId);
      askHorse.current[attempt] = horsesFor(time, riderId).find((horse) => horse.id === picked) || null;
    }
    const horseId = askHorse.current[attempt]?.id;
    const sent = (notice) => { setHorsePicked((rows) => Object.fromEntries(Object.entries(rows).filter(([pickKey]) => pickKey !== attempt))); return notice; };
    return send(attempt, (requestId) => api.post("/my-lessons/booking-requests", {
      request_id: requestId, kind: "opening", opening_id: time.opening_id, date: time.date, rider_id: riderId,
      ...(horseId ? { horse_id: horseId } : {}),
    }, requestConfig), (row) => sent(row?.status && row.status !== "pending"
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
  return <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-6 mb-6" aria-label="Find a lesson time" data-testid="lesson-requests-panel">
    <button className="btn-secondary" type="button" aria-expanded={open} onClick={toggle}>Find a lesson time</button>
    {open && <div className="mt-4">
      {children}
      {failed ? <div role="alert">Lesson times could not be loaded. <button className="underline" type="button" onClick={load}>Try Again</button></div>
        : !view ? <p role="status">Loading lesson times…</p>
          : <>
            {notice && <p role={notice.ok ? "status" : "alert"} className={notice.ok ? "mb-3 text-equine-ink" : "mb-3 text-equine-clay"}>{notice.text}</p>}
            {view.note && <p className="text-sm text-equine-inkMuted mb-3">{view.note}</p>}
            <h3 className="font-semibold mb-3">Open Times</h3>
            {view.times.filter((time) => !time.standing_for_rider_id).length === 0
              ? <p>No open lesson times right now. Your trainer publishes these when they have space.</p>
              : <ul className="space-y-3">
                {view.times.filter((time) => !time.standing_for_rider_id).map((time) => <li key={key(time)} className="border border-equine-hairline rounded-xl p-4">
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
                    {optionsFor(time, riderFor(time)).length > 0 && <label className="block mt-2">
                      <span className="text-sm text-equine-inkMuted">Select a lesson horse</span>
                      <select className="block mt-1" value={horseFor(time, riderFor(time))} disabled={busy || Boolean(attempts.current[attemptOf(time, riderFor(time))])}
                        onChange={(event) => { const picked = event.target.value; const attempt = attemptOf(time, riderFor(time)); setHorsePicked((rows) => ({ ...rows, [attempt]: picked })); }}>
                        <option value={TRAINER_CHOOSES}>Let the trainer choose</option>
                        {optionsFor(time, riderFor(time)).map((horse) => <option key={horse.id} value={horse.id}>{horse.name}</option>)}
                      </select>
                      <span className="block text-sm text-equine-inkMuted mt-1">The trainer confirms the horse when they confirm the lesson, and may choose another.</span>
                    </label>}
                    {choices[choiceKey(time.opening_id, riderFor(time))]?.failed && !heldHorse(time, riderFor(time)) && <p className="text-sm text-equine-inkMuted mt-2">Lesson horses couldn't be loaded, so the trainer will choose one.</p>}
                    <button className="btn-primary mt-3" type="button" disabled={busy} onClick={() => ask(time)}>
                      {askable(time).length === 1 ? `Ask for This Time for ${riderName(askable(time)[0])}` : "Ask for This Time"}
                    </button>
                  </>}
                </li>)}
              </ul>}
            {view.times.some((time) => time.standing_for_rider_id) && <>
              <h3 className="font-semibold mt-6 mb-3">Your Standing Times</h3>
              <ul className="space-y-2">
                {view.times.filter((time) => time.standing_for_rider_id).map((time) => <li key={key(time)}>
                  {when(time.start_time, view.zone)} · {riderName(time.standing_for_rider_id)}{time.trainer_name ? ` with ${time.trainer_name}` : ""}
                </li>)}
              </ul>
            </>}
            <h3 className="font-semibold mt-6 mb-3">Your Requests</h3>
            {view.requests.length === 0 ? <p>No lesson requests yet.</p> : <ul className="space-y-3">
              {view.requests.map((request) => <li key={request.id} className="border border-equine-hairline rounded-xl p-4" data-testid={`lesson-request-${request.id}`}>
                {request.kind === "reschedule" && <p>Move your lesson from {when(request.moving_from, view.zone)} to:</p>}
                <p className="font-medium">{when(request.start_time, view.zone)}</p>
                {/* The lesson's state now, so this never says "stays booked" of a lesson that doesn't (lead's reviewer, 17 Nov). */}
                {request.kind === "reschedule" && request.status === "pending" && <p className="text-sm text-equine-inkMuted">
                  {!request.lesson_state || request.lesson_state === "scheduled" ? "It stays booked until your trainer confirms."
                    : request.lesson_state === "cancelled" ? "Your lesson was cancelled, so this move won't go ahead."
                      : request.lesson_state === "moved" ? "Your lesson's time changed since you asked, so this move won't go ahead as it is."
                        : "Your lesson changed since you asked, so this move won't go ahead."}</p>}
                <p>{riderName(request.rider_id)}{request.trainer_name ? ` with ${request.trainer_name}` : ""}</p>
                <p>{STATUS[request.status] || request.status}</p>
                {!busy && request.status === "pending" && (request.kind === "opening" || request.kind === "extra") &&
                  Number.isInteger(request.version) && ALLOWANCE_LABELS.has(request.allowance_status) &&
                  <p className="text-sm text-equine-inkMuted">{ALLOWANCE_LABELS.get(request.allowance_status)}</p>}
                {request.horse_name && <p className="text-sm text-equine-inkMuted">Horse asked for: {request.horse_name}</p>}
                {request.outside_limits && request.status === "pending" && <p className="text-sm text-equine-inkMuted">This is outside the trainer's usual booking window, so it's theirs to decide.</p>}
                {request.status === "declined" && request.decision_reason && <p className="text-sm text-equine-inkMuted">{request.decision_reason}</p>}
                {request.status === "approved" && onBooked && <button className="underline text-sm mt-1" type="button" onClick={onBooked}>Show It in My Schedule</button>}
                {request.status === "pending" && <button className="btn-secondary mt-3" type="button" disabled={busy} onClick={() => withdraw(request)}>Withdraw Request</button>}
              </li>)}
            </ul>}
          </>}
    </div>}
  </section>;
}
