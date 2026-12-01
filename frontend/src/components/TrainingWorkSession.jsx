import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";
import { isRow } from "../hooks/useWidgetRead";
import { useRequestIds } from "../lib/riderAssessments";
import { workCategories, activityName } from "../lib/trainingWork";
import { StatusPill } from "./Primitives";

const emptySegment = () => ({ category: "", minutes: "" });
const button = "underline min-h-[44px] focus-visible:outline";
const input = "border rounded p-2 min-h-[44px]";

function matchesActualWork(actual, expected) {
  return actual?.performer_user_id === expected.performer_user_id &&
    Array.isArray(actual?.segments) && actual.segments.length === expected.segments.length &&
    expected.segments.every((segment, index) => {
      const recorded = actual.segments[index];
      return recorded?.category === segment.category &&
        (recorded.measured_minutes ?? null) === (segment.measured_minutes ?? null);
    });
}

function CompletionForm({ roster, retryRoster, busy, save }) {
  const [performer, setPerformer] = useState("");
  const [segments, setSegments] = useState([emptySegment()]);
  const [notes, setNotes] = useState("");

  function changeSegment(index, change) {
    setSegments(rows => rows.map((segment, i) => i === index ? { ...segment, ...change } : segment));
  }
  function submit(event) {
    event.preventDefault();
    if (!performer || segments.some(segment => !segment.category)) return;
    save("complete", { performer_user_id: performer, segments: segments.map(({ category, minutes }) => ({
      category, ...(minutes ? { measured_minutes: Number(minutes) } : {}),
    })), ...(notes.trim() ? { notes: notes.trim() } : {}) }, "Completion saved.");
  }
  if (roster.status === "loading") return <p role="status">Loading performers…</p>;
  if (roster.status === "failed") return <p role="alert">Performers could not be loaded.{" "}
    <button className={button} onClick={retryRoster}>Try again</button></p>;
  if (!roster.people.length) return <p>No performers are available to select.</p>;
  return <form onSubmit={submit}>
    <fieldset disabled={busy} className="grid gap-3 mt-3">
      <legend className="font-medium">Actual work</legend>
      <label className="grid gap-1">Actual performer
        <select className={input} required value={performer} onChange={e => setPerformer(e.target.value)}>
          <option value="">Choose who did the work</option>
          {roster.people.map(person => <option key={person.id} value={person.id}>{person.full_name || person.id}</option>)}
        </select>
      </label>
      {segments.map((segment, i) => <div key={i} className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1">Actual activity {i + 1}
          <select className={input} required value={segment.category} onChange={e => changeSegment(i, { category: e.target.value })}>
            <option value="">Choose activity</option>
            {Object.entries(workCategories).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        <label className="grid gap-1">Measured minutes {i + 1} (optional)
          <input className={input} type="number" min="1" max="480" step="1" value={segment.minutes}
            onChange={e => changeSegment(i, { minutes: e.target.value })} />
        </label>
        {segments.length > 1 && <button type="button" className={button}
          onClick={() => setSegments(rows => rows.filter((_, index) => i !== index))}>Remove segment {i + 1}</button>}
      </div>)}
      {segments.length < 12 && <button type="button" className={button} onClick={() => setSegments(rows => [...rows, emptySegment()])}>Add segment</button>}
      <label className="grid gap-1">Session notes (optional)
        <textarea className={input} maxLength={4000} value={notes} onChange={e => setNotes(e.target.value)} />
      </label>
      <button className="btn-primary justify-self-start" disabled={!performer || segments.some(segment => !segment.category)}>Save completion</button>
    </fieldset>
  </form>;
}

function AfterCompletion({ row, busy, save, performerName }) {
  const [notes, setNotes] = useState("");
  const [brief, setBrief] = useState(row.suggested_update || "");
  const actual = row.completion;
  const decision = actual.brief_update;
  return <div className="grid gap-3 mt-3">
    <h4 className="font-medium">Actual work</h4>
    <p>Recorded performer · {performerName}</p>
    <ul>{actual.segments.map((segment, index) => <li key={index}>
      {activityName(segment.category)}{segment.measured_minutes != null && " · " + segment.measured_minutes + " min"}
    </li>)}</ul>
    <StatusPill tone="neutral">{actual.notes_pending ? "Notes pending" : "Notes recorded"}</StatusPill>
    {!actual.notes_pending && actual.notes && <div>
      <h4 className="font-medium">Session notes</h4>
      <p className="whitespace-pre-wrap">{actual.notes}</p>
    </div>}
    {actual.notes_pending && <form onSubmit={event => {
      event.preventDefault();
      if (notes.trim()) save("notes", { notes: notes.trim() }, "Session notes saved.");
    }}>
      <label className="grid gap-1">Session notes
        <textarea className={input} maxLength={4000} required value={notes} disabled={busy} onChange={e => setNotes(e.target.value)} />
      </label>
      <button className={button} disabled={busy || !notes.trim()}>Save notes</button>
    </form>}
    {!decision || decision.stale ? <fieldset disabled={busy} className="grid gap-2">
      <legend className="font-medium">Optional brief update</legend>
      {decision?.stale && <p>The session was corrected. Review the suggested update again.</p>}
      <label className="grid gap-1">Brief update text
        <textarea className={input} maxLength={1000} value={brief} onChange={e => setBrief(e.target.value)} />
      </label>
      <div className="flex gap-4">
        <button type="button" className={button} disabled={!brief.trim()}
          onClick={() => save("brief-update", { decision: "accept", text: brief.trim() }, "Brief update accepted.")}>Accept brief update</button>
        <button type="button" className={button}
          onClick={() => save("brief-update", { decision: "decline" }, "Brief update declined.")}>Decline brief update</button>
      </div>
    </fieldset> : <StatusPill tone="neutral">{decision.state === "accepted" ? "Accepted brief update" : "Declined brief update"}</StatusPill>}
  </div>;
}

export default function TrainingWorkSession({ row, user, requestConfig, horseName, onUpdate, onUnavailable, onClose, onBusyChange }) {
  const [busy, setBusy] = useState(false);
  const [roster, setRoster] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [outcome, setOutcome] = useState(null);
  const [changed, setChanged] = useState(false);
  const { idFor, reset } = useRequestIds();
  const inFlight = useRef(false);
  const mounted = useRef(false);
  const message = useRef(null);
  const heading = useRef(null);
  useEffect(() => {
    mounted.current = true;
    heading.current?.focus();
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => { if (outcome) message.current?.focus(); }, [outcome]);

  useEffect(() => {
    let live = true;
    setRoster({ status: "loading" });
    const endpoint = user.role === "trainer" ? "/trainer/directory" : "/staff-portal/staff-directory";
    api.get(endpoint, requestConfig).then(({ data }) => {
      if (!Array.isArray(data?.items) || !data.items.every(isRow)) throw new Error();
      if (live) setRoster({ status: "ready", people: data.items });
    }).catch(error => {
      if (!live) return;
      const kind = readFailure(error);
      if (kind === "failed") setRoster({ status: kind });
      else onUnavailable(kind);
    });
    return () => { live = false; };
  }, [user.role, requestConfig, attempt, onUnavailable]);

  async function save(action, fields, success) {
    if (inFlight.current || changed) return;
    inFlight.current = true;
    setBusy(true);
    onBusyChange(true);
    setOutcome(null);
    try {
      const method = action === "notes" ? "put" : "post";
      const { data } = await api[method](`/training-work/${encodeURIComponent(row.id)}/${action}`,
        { version: row.version, request_id: idFor([row.id, row.version, action, fields]), ...fields }, requestConfig);
      if (!mounted.current) return;
      if (data?.id !== row.id || data.horse_id !== row.horse_id || data.date !== row.date || data.slot !== row.slot ||
          data.state !== "completed" ||
          !(Number.isInteger(data.version) && data.version > row.version)) throw new Error();
      const actual = data.completion;
      // Notes and brief decisions apply to the actual work already on this session.
      const expected = action === "complete" ? fields : row.completion;
      if (!matchesActualWork(actual, expected)) throw new Error();
      if (action === "notes" && (actual.notes_pending !== false || actual.notes !== fields.notes)) throw new Error();
      if (action === "brief-update" && (actual.brief_update?.state !== (fields.decision === "accept" ? "accepted" : "declined") ||
          actual.brief_update.text !== (fields.text ?? null))) throw new Error();
      if (action === "complete" && (actual.notes_pending !== !fields.notes ||
          (actual.notes ?? null) !== (fields.notes ?? null))) throw new Error();
      reset();
      onUpdate(data);
      if (action === "brief-update" && actual.brief_update.stale === true) {
        setOutcome({ ok: false, text: "The earlier brief decision is out of date." });
      } else {
        setOutcome({ ok: true, text: success });
      }
    } catch (error) {
      if (!mounted.current) return;
      const kind = readFailure(error);
      if (kind !== "failed") { onUnavailable(kind); return; }
      const status = error?.response?.status;
      if (status === 409) setChanged(true);
      setOutcome({ ok: false, text: status === 409 ? "The session changed. Return to the queue to review it again."
        : status === 422 ? "Check the session details and try again." : "The save could not be confirmed. Try again." });
    } finally {
      inFlight.current = false;
      if (mounted.current) { setBusy(false); onBusyChange(false); }
    }
  }

  return <section aria-label="Training session" className="mt-4 border-t border-equine-hairline pt-4 sentry-block" data-sentry-block>
    <div className="flex flex-wrap items-center justify-between">
      <h3 ref={heading} tabIndex={-1} className="font-display text-xl">{horseName}</h3>
      <button type="button" className={button} disabled={busy} onClick={onClose}>Return to queue</button>
    </div>
    <p><time dateTime={row.date}>{row.date}</time> · Slot {row.slot}</p>
    <p>Planned activity · {activityName(row.planned_category)}</p>
    {outcome && <p ref={message} tabIndex={-1} role={outcome.ok ? "status" : "alert"}>{outcome.text}</p>}
    {!changed && (row.state === "open"
      ? <CompletionForm roster={roster} retryRoster={() => setAttempt(n => n + 1)} busy={busy} save={save} />
      : <AfterCompletion row={row} busy={busy} save={save} performerName={
        roster.people?.find(person => person.id === row.completion.performer_user_id)?.full_name || row.completion.performer_user_id} />)}
  </section>;
}
