import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { barnTime } from "../lib/barnTime";

// FF-15-R001/R002 screens (b): the trainer's answer to a family's lesson request. Approving books the lesson through the
// same checks as Schedule lesson (the guardian gate, safety stops, the trainer being busy here or at another barn); the
// server refuses in its own words, and nothing is booked until it says so. A trainer sees their own requests, barn
// management sees all, and anyone else sees nothing here.
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `lesson-answer-${Date.now()}-${Math.random().toString(36).slice(2)}`;
export const REQUEST_TIME = { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
// The staff list carries no barn zone, so the time reads on the viewer's clock and names that zone: true, if not the barn's.
const when = (value) => barnTime(value, undefined, REQUEST_TIME);
const FAMILY = "__family__"; // the horse the family chose: sending none books it, as the server rules
const NONE = "__none__"; // no horse: sent as null, which the server asks for when the chosen one is no longer approved
const SUBJECT = { trainer: "the trainer", rider: "the rider", horse: "the horse" };
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return detail?.message || (typeof detail === "string" ? detail : fallback);
};

function allowanceUnits(quarters) {
  const units = quarters / 4;
  return units === 1 ? "1 unit" : `${units} units`;
}

function AllowanceEstimate({ preview }) {
  if (!preview) return null;
  const { status, remaining_quarters, required_quarters } = preview;
  if (status === "unavailable") return <p>Allowance estimate unavailable.</p>;
  if (!["available", "exhausted"].includes(status)) return null;
  if (!Number.isInteger(remaining_quarters) || remaining_quarters < 0 ||
      !Number.isInteger(required_quarters) || required_quarters <= 0) {
    return <p>Allowance estimate unavailable.</p>;
  }
  return <p className="text-sm mt-2">
    <strong>Estimated allowance coverage</strong>{" · "}
    {status === "available" ? "Available" : "Insufficient"} for this request.{" "}
    {allowanceUnits(remaining_quarters)} left. {allowanceUnits(required_quarters)} needed.
  </p>;
}

export default function LessonRequestQueue({ riders = [], horses = [], onBooked }) {
  const [queue, setQueue] = useState(null);
  const rows = queue?.requests;
  const [hidden, setHidden] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [drafts, setDrafts] = useState({});
  // One attempt per decision, kept until the server gives a clear answer: a retry after a lost reply resends the same id
  // with the same body, so an edit made meanwhile can't turn it into a different request.
  const attempts = useRef({});
  const loads = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setQueue(null); setNotice(null); });
  const riderName = (id) => riders.find((rider) => rider.id === id)?.full_name || "A rider";
  const draft = (id) => drafts[id] || {};
  const edit = (id, change) => setDrafts((all) => ({ ...all, [id]: { ...(all[id] || {}), ...change } }));

  const load = useCallback(async () => {
    const current = capture();
    const turn = ++loads.current; // only the newest load may fill the queue
    const latest = () => current() && turn === loads.current;
    setFailed(false);
    try {
      const reply = await api.get("/lesson-booking-requests", { ...requestConfig, params: { status: "pending" } });
      if (!latest()) return;
      if (!Array.isArray(reply.data?.requests)) throw new Error("Unavailable");
      setQueue(reply.data);
    } catch (error) {
      if (!latest()) return;
      const status = error?.response?.status;
      if (status === 403 || status === 404) setHidden(true); // not this person's to answer, or lesson requests are off here
      else { setQueue(null); setFailed(true); }
    }
  }, [capture, requestConfig]);

  useEffect(() => { if (!locked) load(); }, [load, locked]);

  const send = async (attemptKey, body, row, done) => {
    if (busy) return;
    const current = capture();
    attempts.current[attemptKey] = attempts.current[attemptKey] || { request_id: newRequestId(), version: row.version, ...body };
    setBusy(true); setNotice(null);
    try {
      const reply = await api.post(`/lesson-booking-requests/${encodeURIComponent(row.id)}/decision`, attempts.current[attemptKey], requestConfig);
      delete attempts.current[attemptKey];
      if (!current()) return;
      // A booking can go through with an "unknown" overlap: say so, as Schedule lesson does.
      const unknown = (reply?.data?.overlaps || []).filter((entry) => entry.state === "unknown").map((entry) => SUBJECT[entry.subject] || entry.subject);
      // A move's own check returns its "couldn't check" warnings as conflict_warnings (lead's reviewer, 17 Nov).
      const unchecked = (reply?.data?.conflict_warnings || []).length > 0;
      setNotice({ ok: true, text: unknown.length ? `${done} Some bookings for ${unknown.join(" and ")} at this time couldn't be checked, so look at the schedule.`
        : unchecked ? `${done} Some bookings at that time couldn't be checked, so look at the schedule.` : done });
      if (body.decision === "approve" && onBooked) onBooked();
      await load();
    } catch (error) {
      const refused = Boolean(error?.response) && error.response.status < 500;
      if (refused) delete attempts.current[attemptKey]; // a refusal ends this attempt, even if the page has moved on
      if (!current()) return;
      if (refused) { // a new try is a new request
        setNotice({ ok: false, text: refusal(error, "That could not be done. Refresh and try again.") });
        await load();
      } else {
        setNotice({ ok: false, text: "We could not confirm that. Try again; it will not be done twice." });
      }
    } finally {
      if (current()) setBusy(false);
    }
  };

  const horseChoice = (row) => draft(row.id).horse_id ?? (row.horse_id ? FAMILY : NONE);
  const approve = (row) => {
    const lesson = {};
    const choice = horseChoice(row);
    if (choice === NONE) { if (row.horse_id) lesson.horse_id = null; } // a request with no horse needs nothing sent
    else if (choice !== FAMILY) lesson.horse_id = choice;
    if ((draft(row.id).focus || "").trim()) lesson.focus = draft(row.id).focus.trim();
    return send(`approve:${row.id}`, { decision: "approve", lesson }, row, "Booked. It's on the schedule.");
  };
  // FF-15-R008 A2a: a family's move moves the same lesson, which keeps its own horse and focus, so nothing more is sent.
  const approveMove = (row) => send(`approve:${row.id}`, { decision: "approve" }, row, "Moved. The lesson is at the new time.");
  const decline = (row) => send(`decline:${row.id}`, { decision: "decline", reason: (draft(row.id).reason || "").trim() }, row, "Declined.");

  if (locked || hidden) return null;
  return <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-6 mb-6" aria-label="Lesson Requests" data-testid="lesson-request-queue">
    <h2 className="font-display text-2xl mb-2">Lesson Requests</h2>
    <p className="text-sm text-equine-inkMuted mb-4">A request isn't booked until you approve it here.</p>
    {notice && <p role={notice.ok ? "status" : "alert"} className={notice.ok ? "mb-3 text-equine-ink" : "mb-3 text-equine-clay font-medium"}>{notice.text}</p>}
    {failed ? <div role="alert">Lesson requests could not be loaded. <button className="underline" type="button" onClick={load}>Try Again</button></div>
      : !rows ? <p role="status">Loading lesson requests…</p>
        : rows.length === 0 ? <p>No requests are waiting.</p>
          : <ul className="space-y-3">
            {rows.map((row) => <li key={row.id} className="border border-equine-hairline rounded-xl p-4" data-testid={`lesson-request-${row.id}`}>
              {row.kind === "reschedule" && <p>Move {riderName(row.rider_id)}'s lesson from {when(row.moving_from)} to:</p>}
              <p className="font-medium">{when(row.start_time)}</p>
              <p>{riderName(row.rider_id)} · {row.duration_min} minutes{row.trainer_name ? ` with ${row.trainer_name}` : ""}</p>
              {row.kind === "extra" && <p className="text-sm text-equine-inkMuted">An extra lesson, outside a published time.</p>}
              {queue.show_allowance_estimates === true && <AllowanceEstimate preview={row.allowance_preview} />}
              {row.outside_limits && <p className="text-sm text-equine-inkMuted">This is outside the usual booking window, so it's yours to decide.</p>}
              {row.note && <p className="text-sm mt-1">“{row.note}”</p>}
              {row.kind === "reschedule" && row.lesson_duration_min && row.duration_min !== row.lesson_duration_min &&
                <p className="text-sm">The lesson becomes {row.duration_min} minutes (it's {row.lesson_duration_min} now).</p>}
              {/* A lesson cancelled or changed since the request can't be moved: say so and offer only the decline. */}
              {row.kind === "reschedule" && row.lesson_state && row.lesson_state !== "scheduled"
                ? <p className="mt-2 font-medium">{row.lesson_state === "cancelled" ? "This lesson was cancelled since the request."
                  : "This lesson changed since the request."} Decline it with a reason.</p>
                : row.kind === "reschedule"
                ? <button className="btn-primary mt-3" type="button" disabled={busy} onClick={() => approveMove(row)}>Approve the Move</button>
                : <>
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                <label className="block">
                  <span className="text-sm text-equine-inkMuted">Horse</span>
                  <select className="block mt-1 w-full" value={horseChoice(row)} onChange={(event) => edit(row.id, { horse_id: event.target.value })}>
                    {row.horse_id && <option value={FAMILY}>The family's choice: {row.horse_name || "their horse"}</option>}
                    <option value={NONE}>{row.horse_id ? "No horse" : "No horse yet"}</option>
                    {horses.filter((horse) => horse.id !== row.horse_id).map((horse) => <option key={horse.id} value={horse.id}>{horse.name}</option>)}
                  </select>
                </label>
                <label className="block">
                  <span className="text-sm text-equine-inkMuted">Focus (optional)</span>
                  <input className="block mt-1 w-full" value={draft(row.id).focus || ""} maxLength={500} onChange={(event) => edit(row.id, { focus: event.target.value })} />
                </label>
              </div>
              <button className="btn-primary mt-3" type="button" disabled={busy} onClick={() => approve(row)}>Approve and Book</button>
              </>}
              <label className="block mt-4">
                <span className="text-sm text-equine-inkMuted">Reason, if you decline (the family sees it)</span>
                <textarea className="block mt-1 w-full" rows={2} maxLength={500} value={draft(row.id).reason || ""} onChange={(event) => edit(row.id, { reason: event.target.value })} />
              </label>
              <button className="btn-secondary mt-2" type="button" disabled={busy || !(draft(row.id).reason || "").trim()} onClick={() => decline(row)}>Decline</button>
            </li>)}
          </ul>}
  </section>;
}
