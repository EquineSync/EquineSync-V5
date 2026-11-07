import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { barnTime } from "../lib/barnTime";

// FF-15-R001/R002 screens (b): the trainer's answer to a family's lesson request. Approving books the lesson through the
// same checks as Schedule lesson (the guardian gate, safety stops, the trainer being busy here or at another barn); the
// server refuses in its own words, and nothing is booked until it says so. A trainer sees their own requests, barn
// management sees all, and anyone else sees nothing here.
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `lesson-answer-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const when = (value) => barnTime(value, undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return detail?.message || (typeof detail === "string" ? detail : fallback);
};

export default function LessonRequestQueue({ riders = [], horses = [], onBooked }) {
  const [rows, setRows] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [drafts, setDrafts] = useState({});
  // One id per attempt, kept until the server gives a clear answer, so a retry after a lost reply replays it.
  const attempts = useRef({});
  const loads = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setRows(null); setNotice(null); });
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
      setRows(reply.data.requests);
    } catch (error) {
      if (!latest()) return;
      const status = error?.response?.status;
      if (status === 403 || status === 404) setHidden(true); // not this person's to answer, or lesson requests are off here
      else { setRows(null); setFailed(true); }
    }
  }, [capture, requestConfig]);

  useEffect(() => { if (!locked) load(); }, [load, locked]);

  const send = async (attemptKey, body, row, done) => {
    if (busy) return;
    const current = capture();
    attempts.current[attemptKey] = attempts.current[attemptKey] || newRequestId();
    setBusy(true); setNotice(null);
    try {
      await api.post(`/lesson-booking-requests/${encodeURIComponent(row.id)}/decision`,
        { request_id: attempts.current[attemptKey], version: row.version, ...body }, requestConfig);
      delete attempts.current[attemptKey];
      if (!current()) return;
      setNotice({ ok: true, text: done });
      if (body.decision === "approve" && onBooked) onBooked();
      await load();
    } catch (error) {
      if (!current()) return;
      if (error?.response && error.response.status < 500) { // a refusal: this attempt is over, and a new try is a new request
        delete attempts.current[attemptKey];
        setNotice({ ok: false, text: refusal(error, "That could not be done. Refresh and try again.") });
        await load();
      } else {
        setNotice({ ok: false, text: "We could not confirm that. Try again; it will not be done twice." });
      }
    } finally {
      if (current()) setBusy(false);
    }
  };

  const approve = (row) => {
    const lesson = {};
    if (draft(row.id).horse_id) lesson.horse_id = draft(row.id).horse_id;
    if ((draft(row.id).focus || "").trim()) lesson.focus = draft(row.id).focus.trim();
    return send(`approve:${row.id}`, { decision: "approve", lesson }, row, "Booked. It's on the schedule.");
  };
  const decline = (row) => send(`decline:${row.id}`, { decision: "decline", reason: (draft(row.id).reason || "").trim() }, row, "Declined.");

  if (locked || hidden) return null;
  return <section className="bg-white border border-equine-cloud rounded-2xl p-6 mb-6" aria-label="Lesson requests" data-testid="lesson-request-queue">
    <h2 className="font-display text-2xl mb-2">Lesson requests</h2>
    <p className="text-sm text-equine-inkMuted mb-4">A request isn't booked until you approve it here.</p>
    {notice && <p role={notice.ok ? "status" : "alert"} className={notice.ok ? "mb-3 text-equine-ink" : "mb-3 text-equine-amber"}>{notice.text}</p>}
    {failed ? <div role="alert">Lesson requests could not be loaded. <button className="underline" type="button" onClick={load}>Try again</button></div>
      : !rows ? <p role="status">Loading lesson requests…</p>
        : rows.length === 0 ? <p>No requests are waiting.</p>
          : <ul className="space-y-3">
            {rows.map((row) => <li key={row.id} className="border border-equine-cloud rounded-xl p-4" data-testid={`lesson-request-${row.id}`}>
              <p className="font-medium">{when(row.start_time)}</p>
              <p>{riderName(row.rider_id)} · {row.duration_min} minutes{row.trainer_name ? ` with ${row.trainer_name}` : ""}</p>
              {row.kind === "extra" && <p className="text-sm text-equine-inkMuted">An extra lesson, outside a published time.</p>}
              {row.outside_limits && <p className="text-sm text-equine-inkMuted">This is outside the usual booking window, so it's yours to decide.</p>}
              {row.note && <p className="text-sm mt-1">“{row.note}”</p>}
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                <label className="block">
                  <span className="text-sm text-equine-inkMuted">Horse (optional)</span>
                  <select className="block mt-1 w-full" value={draft(row.id).horse_id || ""} onChange={(event) => edit(row.id, { horse_id: event.target.value })}>
                    <option value="">Choose later</option>
                    {horses.map((horse) => <option key={horse.id} value={horse.id}>{horse.name}</option>)}
                  </select>
                </label>
                <label className="block">
                  <span className="text-sm text-equine-inkMuted">Focus (optional)</span>
                  <input className="block mt-1 w-full" value={draft(row.id).focus || ""} maxLength={500} onChange={(event) => edit(row.id, { focus: event.target.value })} />
                </label>
              </div>
              <button className="btn-primary mt-3" type="button" disabled={busy} onClick={() => approve(row)}>Approve and book</button>
              <label className="block mt-4">
                <span className="text-sm text-equine-inkMuted">Reason, if you decline (the family sees it)</span>
                <textarea className="block mt-1 w-full" rows={2} maxLength={500} value={draft(row.id).reason || ""} onChange={(event) => edit(row.id, { reason: event.target.value })} />
              </label>
              <button className="btn-secondary mt-2" type="button" disabled={busy || !(draft(row.id).reason || "").trim()} onClick={() => decline(row)}>Decline</button>
            </li>)}
          </ul>}
  </section>;
}
