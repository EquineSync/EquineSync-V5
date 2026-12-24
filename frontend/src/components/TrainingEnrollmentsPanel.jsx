// FF-13-R001 (founder items 11a and 11c, D1 and D2): a horse's training programs. The owner side reads the exact terms and
// accepts or declines a proposal; whoever may end one (its current trainer or the owner side, with
// TRAINING_FEATURES=enrollment_handover on) ends it from a date. With hand-overs on, the owner side or the current
// trainer hands running training to another program; the trainer of that program accepts or declines it, and the
// trainer who sent it may withdraw it while it waits. The backend decides everything and says, per
// enrollment, what this viewer may do now (`can`); this panel offers only that. It hides itself while programs are off
// or the viewer may not see the horse's training (the list answers 403 or 404).
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { newRequestId } from "../lib/riderAssessments";
import { StatusPill } from "./Primitives";
import EnrollInProgram from "../features/trainingPrograms/EnrollInProgram";

const STATE = {
  proposed: { label: "waiting for the owner", tone: "warning" },
  accepted: { label: "running", tone: "success" },
  declined: { label: "declined", tone: "neutral" },
  ended: { label: "ended", tone: "neutral" },
};
const DAYS = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
const CADENCE = { after_each_session: "after each session", weekly: "weekly", none: "none" };
const LIVE = ["proposed", "accepted"];

const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

// Today on the viewer's calendar, as YYYY-MM-DD.
const today = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

// The day after a YYYY-MM-DD day, read as a calendar day (no time zone).
const dayAfter = (day) => {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
};

const period = (item) => (item.effective_to ? `${item.effective_from} to ${item.effective_to}` : `from ${item.effective_from}`);

// Whose agreement it waits on: a hand-over needs the owner side and the trainer it moves to, in either order.
const stateOf = (item) => {
  if (item.state === "proposed" && item.handover_from_enrollment_id) {
    if (item.owner_accepted_at && !item.trainer_accepted_at) return { label: "waiting for the trainer", tone: "warning" };
    if (item.trainer_accepted_at && !item.owner_accepted_at) return { label: "waiting for the owner", tone: "warning" };
    return { label: "waiting for the owner and the trainer", tone: "warning" };
  }
  if (item.state === "ended" && !item.decided_at) return { label: "withdrawn", tone: "neutral" };   // ended before it ran
  return STATE[item.state] || { label: item.state, tone: "neutral" };
};

function Terms({ terms }) {
  const commitment = terms?.commitment || {};
  const days = (commitment.days || []).map((d) => DAYS[d] || d).join(", ");
  return (
    <dl className="mt-2 grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-sm" data-testid="training-enrollment-terms">
      {terms?.discipline && <><dt className="text-equine-inkMuted">Discipline</dt><dd>{terms.discipline}</dd></>}
      <dt className="text-equine-inkMuted">Sessions</dt>
      <dd>{commitment.sessions_per_week} a week{days ? ` · ${days}` : ""}</dd>
      <dt className="text-equine-inkMuted">Updates</dt><dd>{CADENCE[terms?.update_cadence] || terms?.update_cadence}</dd>
      <dt className="text-equine-inkMuted">Missed sessions</dt><dd>{terms?.exception_policy}</dd>
    </dl>
  );
}

// `user`: the signed-in person, given where an enrollment may be proposed (the horse's Training tab); without it the
// panel only reads and answers, as on the owner's care ledger.
export default function TrainingEnrollmentsPanel({ horseId, user = null, className = "" }) {
  const [items, setItems] = useState(null);
  const [note, setNote] = useState("");
  const [hidden, setHidden] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [ending, setEnding] = useState(null);   // the enrollment whose end is being filled in
  const [endForm, setEndForm] = useState({ effective_to: "", reason: "" });
  const [handing, setHanding] = useState(null);   // the running enrollment being handed over (D2)
  const [handForm, setHandForm] = useState({ program_id: "", effective_from: "", effective_to: "", reason: "" });
  const [options, setOptions] = useState(null);   // the programs it could move to: null while loading
  // One attempt per action: a network retry resends the same request (never done twice); a refusal ends it.
  const attempts = useRef({});
  const optionsFor = useRef(0);   // counts each opening of the hand-over form

  const load = useCallback(() => api.get(`/horses/${encodeURIComponent(horseId)}/training-enrollments`)
    .then((r) => { setItems(r.data?.items || []); setNote(r.data?.note || ""); setFailed(false); })
    .catch((error) => {
      const status = error?.response?.status;
      if (status === 403 || status === 404) setHidden(true);   // programs are off, or this isn't the viewer's to see
      else { setFailed(true); setItems((current) => current || []); }
    }), [horseId]);
  useEffect(() => { load(); }, [load]);
  // Once the list stops offering Hand over on the row being handed over, the form is closed for good: a later offer
  // starts a fresh one, and an options answer still on its way is dropped.
  useEffect(() => {
    if (handing && !(items || []).some((item) => item.id === handing && item.can?.handover)) {
      optionsFor.current += 1;
      setHanding(null);
    }
  }, [items, handing]);

  if (hidden || items === null) return null;

  const send = async (key, path, body, row, done) => {
    if (busy) return;
    attempts.current[key] = attempts.current[key] || { request_id: newRequestId(), version: row.version, ...body };
    setBusy(true); setNotice(null);
    try {
      await api.post(`/training-enrollments/${encodeURIComponent(row.id)}/${path}`, attempts.current[key]);
      delete attempts.current[key];
      setNotice({ ok: true, text: done });
      setEnding(null);
      setHanding(null);
      await load();
    } catch (error) {
      const refused = Boolean(error?.response) && error.response.status < 500;
      if (refused) {
        delete attempts.current[key];   // a new try is a new request
        setNotice({ ok: false, text: refusal(error, "That could not be done. Refresh and try again.") });
        await load();
      } else {
        setNotice({ ok: false, text: "We could not confirm that. Try again; it will not be done twice." });
      }
    } finally {
      setBusy(false);
    }
  };

  const decide = (row, decision) => send(`decide-${row.id}-${decision}`, "decision",
    { decision, ...(decision === "accept" ? { terms_version: row.terms_version } : {}) }, row,
    decision === "accept" ? "Accepted." : "Declined.");

  // The last day offered first: today, but never before it starts (a proposal not begun yet ends on its first day) nor
  // after its own end. The viewer's today is only a starting value; the backend checks the dates.
  const startEnding = (row) => {
    let day = today();
    if (day < row.effective_from) day = row.effective_from;
    if (row.effective_to && day > row.effective_to) day = row.effective_to;
    setEnding(row.id);
    setEndForm({ effective_to: day, reason: "" });
  };

  const end = (event, row) => {
    event.preventDefault();
    if (!endForm.reason.trim() || !endForm.effective_to) {
      setNotice({ ok: false, text: "Say why and from which day it ends." });
      return;
    }
    send(`end-${row.id}-${endForm.effective_to}-${endForm.reason.trim()}`, "end",
      { effective_to: endForm.effective_to, reason: endForm.reason.trim() }, row,
      row.state === "proposed" ? "Withdrawn." : "Ended.");
  };

  // D2: the receiving trainer's answer, for their side of a hand-over.
  const trainerDecide = (row, decision) => send(`handover-decide-${row.id}-${decision}`, "handover-decision",
    { decision, ...(decision === "accept" ? { terms_version: row.terms_version } : {}) }, row,
    decision === "accept" ? "Accepted into your program." : "Declined.");

  // D2: hand running training over to another program. The programs offered, with their terms, come from the backend.
  // The first start offered: today, but never before the day after the current training began (the old one ends the
  // day before the new one starts, inside its own dates). Only that day after is a floor: the viewer's today can be a
  // day off the barn's, and the backend checks the dates by the barn's calendar.
  const firstStart = (row) => (today() > row.effective_from ? today() : dayAfter(row.effective_from));
  const closeHanding = () => { optionsFor.current += 1; setHanding(null); };   // an answer still on its way is dropped

  const startHanding = (row) => {
    setEnding(null);
    setHanding(row.id);
    setHandForm({ program_id: "", effective_from: firstStart(row), effective_to: "", reason: "" });
    setOptions(null);
    const asked = (optionsFor.current += 1);   // a slower answer for a form since reopened is dropped
    api.get(`/training-enrollments/${encodeURIComponent(row.id)}/handover-options`)
      .then((r) => { if (optionsFor.current === asked) setOptions(r.data?.items || []); })
      .catch((error) => {
        if (optionsFor.current !== asked) return;
        setOptions([]);
        setNotice({ ok: false, text: refusal(error, "The programs it could move to could not be loaded.") });
      });
  };

  const handOver = (event, row) => {
    event.preventDefault();
    const chosen = (options || []).find((option) => option.id === handForm.program_id);
    if (!chosen || !handForm.effective_from || !handForm.reason.trim()) {
      setNotice({ ok: false, text: "Choose a program, the day it starts and say why." });
      return;
    }
    const body = { program_id: chosen.id, terms_version: chosen.terms_version, effective_from: handForm.effective_from,
                   ...(handForm.effective_to ? { effective_to: handForm.effective_to } : {}), reason: handForm.reason.trim() };
    send(`handover-${row.id}-${JSON.stringify(body)}`, "handover", body, row,
      "Hand-over sent. It moves once the owner side and the trainer of that program have both agreed.");
  };

  const byId = Object.fromEntries(items.map((item) => [item.id, item]));
  const row = (item) => {
    const name = item.terms?.name || "Training program";
    const state = stateOf(item);
    const from = item.handover_from_enrollment_id ? byId[item.handover_from_enrollment_id] : null;
    const can = item.can || {};
    // On a proposal not yet running, whoever may decline it says no with Decline; End, read as Withdraw, is for
    // someone with no Decline there (the trainer who sent a hand-over, or who proposed it).
    const waiting = item.state === "proposed";
    return (
      <li key={item.id} className="rounded border border-equine-hairline p-3 text-sm" data-testid={`training-enrollment-${item.id}`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-medium">{name}{item.trainer_name ? ` · ${item.trainer_name}` : ""}</span>
          <StatusPill tone={state.tone}>{state.label}</StatusPill>
        </div>
        <div className="text-sm text-equine-inkMuted mt-1">{period(item)}</div>
        {item.handover_from_enrollment_id && (
          <div className="text-sm mt-1" data-testid={`training-enrollment-handover-${item.id}`}>
            Hand-over from {from?.terms?.name || "the current training"}.
            {item.handover_reason ? ` Reason: ${item.handover_reason}` : ""}
          </div>
        )}
        {item.state === "ended" && item.end_reason && <div className="text-sm mt-1">Ended: {item.end_reason}</div>}
        {item.state === "proposed" ? <Terms terms={item.terms} /> : (
          <details className="mt-1 text-sm"><summary className="min-h-[44px] py-3 cursor-pointer">Terms</summary>
            <Terms terms={item.terms} /></details>
        )}
        <div className="mt-2 flex flex-wrap gap-4 text-sm">
          {can.accept && (
            <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={() => decide(item, "accept")}
              data-testid={`training-enrollment-accept-${item.id}`} aria-label={`Accept these terms: ${name}`}>Accept these terms</button>
          )}
          {can.decline && (
            <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={() => decide(item, "decline")}
              data-testid={`training-enrollment-decline-${item.id}`} aria-label={`Decline ${name}`}>Decline</button>
          )}
          {can.trainer_accept && (
            <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={() => trainerDecide(item, "accept")}
              data-testid={`training-enrollment-trainer-accept-${item.id}`}
              aria-label={`Accept into my program: ${name}`}>Accept into my program</button>
          )}
          {can.trainer_decline && (
            <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={() => trainerDecide(item, "decline")}
              data-testid={`training-enrollment-trainer-decline-${item.id}`}
              aria-label={`Decline the hand-over to ${name}`}>Decline the hand-over</button>
          )}
          {can.handover && handing !== item.id && (
            <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={() => startHanding(item)}
              data-testid={`training-enrollment-handover-start-${item.id}`} aria-label={`Hand over ${name}`}>Hand over</button>
          )}
          {can.end && ending !== item.id && !(waiting && (can.decline || can.trainer_decline)) && (
            <button type="button" className="underline min-h-[44px]" disabled={busy}
              onClick={() => { closeHanding(); startEnding(item); }}
              data-testid={`training-enrollment-end-${item.id}`}
              aria-label={`${item.state === "proposed" ? "Withdraw" : "End"} ${name}`}>
              {item.state === "proposed" ? "Withdraw" : "End"}</button>
          )}
        </div>
        {handing === item.id && (
          <form onSubmit={(event) => handOver(event, item)} className="mt-2 flex flex-col gap-2 text-sm"
            data-testid={`training-enrollment-handover-form-${item.id}`}>
            {options === null && <p className="text-sm text-equine-inkMuted">Loading the programs it could move to…</p>}
            {options !== null && options.length === 0 && (
              <p className="text-sm text-equine-inkMuted" data-testid="training-enrollment-handover-none">
                There is no other program in this barn it could move to now.</p>
            )}
            {options !== null && options.length > 0 && (
              <fieldset disabled={busy} className="flex flex-col gap-2">
                <legend className="text-sm">Move to</legend>
                {options.map((option) => (
                  <label key={option.id} className="flex items-start gap-2 rounded border border-equine-hairline p-2">
                    <input type="radio" name={`handover-program-${item.id}`} value={option.id}
                      checked={handForm.program_id === option.id} className="mt-1 min-h-[20px] min-w-[20px]"
                      onChange={() => setHandForm((f) => ({ ...f, program_id: option.id }))}
                      data-testid={`training-enrollment-handover-option-${option.id}`} />
                    <span className="flex-1">
                      <span className="font-medium">{option.terms?.name || "Training program"}
                        {option.trainer_name ? ` · ${option.trainer_name}` : ""}</span>
                      <Terms terms={option.terms} />
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
            <div className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col">
                <span className="text-sm">Starts</span>
                <input type="date" value={handForm.effective_from} min={dayAfter(item.effective_from)} disabled={busy}
                  onChange={(e) => setHandForm((f) => ({ ...f, effective_from: e.target.value }))}
                  className="border rounded px-2 py-1 min-h-[44px]" data-testid="training-enrollment-handover-from" />
              </label>
              <label className="flex flex-col">
                <span className="text-sm">Ends (optional)</span>
                <input type="date" value={handForm.effective_to} min={handForm.effective_from || undefined} disabled={busy}
                  onChange={(e) => setHandForm((f) => ({ ...f, effective_to: e.target.value }))}
                  className="border rounded px-2 py-1 min-h-[44px]" data-testid="training-enrollment-handover-to" />
              </label>
              <label className="flex flex-col flex-1 min-w-[180px]">
                <span className="text-sm">Reason</span>
                <input value={handForm.reason} maxLength={500} disabled={busy}
                  onChange={(e) => setHandForm((f) => ({ ...f, reason: e.target.value }))}
                  className="border rounded px-2 py-1 min-h-[44px]" data-testid="training-enrollment-handover-reason" />
              </label>
            </div>
            <div className="flex flex-wrap gap-4">
              <button type="submit" className="underline min-h-[44px]" disabled={busy || !options?.length}
                data-testid="training-enrollment-handover-submit">Send the hand-over</button>
              <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={closeHanding}>Not now</button>
            </div>
          </form>
        )}
        {ending === item.id && (
          <form onSubmit={(event) => end(event, item)} className="mt-2 flex flex-wrap items-end gap-2 text-sm"
            data-testid={`training-enrollment-end-form-${item.id}`}>
            <label className="flex flex-col">
              <span className="text-sm">Last day</span>
              <input type="date" value={endForm.effective_to} min={item.effective_from} max={item.effective_to || undefined}
                disabled={busy} onChange={(e) => setEndForm((f) => ({ ...f, effective_to: e.target.value }))}
                className="border rounded px-2 py-1 min-h-[44px]" data-testid="training-enrollment-end-date" />
            </label>
            <label className="flex flex-col flex-1 min-w-[180px]">
              <span className="text-sm">Reason</span>
              <input value={endForm.reason} maxLength={500} disabled={busy}
                onChange={(e) => setEndForm((f) => ({ ...f, reason: e.target.value }))}
                className="border rounded px-2 py-1 min-h-[44px]" data-testid="training-enrollment-end-reason" />
            </label>
            <button type="submit" className="underline min-h-[44px]" disabled={busy}
              data-testid="training-enrollment-end-submit">{item.state === "proposed" ? "Withdraw it" : "End the training"}</button>
            <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={() => setEnding(null)}>Not now</button>
          </form>
        )}
      </li>
    );
  };

  const live = items.filter((item) => LIVE.includes(item.state));
  const earlier = items.filter((item) => !LIVE.includes(item.state));

  return (
    <div className={className} data-testid="training-enrollments-panel">
      <div className="label-eyebrow mb-2">Training Programs</div>
      {user && <EnrollInProgram horseId={horseId} user={user} defaultStart={today()} onEnrolled={load} />}
      {notice && (
        <p role={notice.ok ? "status" : "alert"} className={`text-sm mb-2 ${notice.ok ? "" : "text-equine-clay"}`}
          data-testid="training-enrollments-notice">{notice.text}</p>
      )}
      {failed && (
        <p role="alert" className="text-sm mb-2">Training programs could not be loaded.{" "}
          <button type="button" className="underline min-h-[44px]" onClick={load}>Try again</button></p>
      )}
      {!failed && items.length === 0 && <p className="text-sm text-equine-inkMuted">No training programs for this horse yet.</p>}
      {live.length > 0 && <ul className="space-y-2" data-testid="training-enrollments-live">{live.map(row)}</ul>}
      {earlier.length > 0 && (
        <details className="mt-3 text-sm">
          <summary className="min-h-[44px] py-3 cursor-pointer">Earlier training ({earlier.length})</summary>
          <ul className="space-y-2 mt-2" data-testid="training-enrollments-earlier">{earlier.map(row)}</ul>
        </details>
      )}
      {note && items.length > 0 && <p className="text-sm text-equine-inkMuted mt-3">{note}</p>}
    </div>
  );
}
