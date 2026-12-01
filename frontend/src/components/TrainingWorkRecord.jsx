import React, { useCallback, useLayoutEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { barnDate, barnTime, LESSON_TIME } from "../lib/barnTime";
import { readFailure } from "../lib/readFailure";
import { useRequestIds } from "../lib/riderAssessments";
import { StatusPill } from "./Primitives";
import { useWeekRead, WeekReadState } from "./TrainingWeekRead";
import { CorrectionFields, ExceptionFields, GoalFields, segmentText, words } from "./TrainingWorkRecordForm";

function History({ entries, zone }) {
  if (!entries?.length) return <p>No corrections recorded.</p>;
  const display = value => Array.isArray(value) ? segmentText(value) || "No segments" : String(value ?? "No value recorded");
  return <section aria-label="Correction history">
    <h4 className="font-medium">Correction history</h4>
    <ol className="space-y-3">{entries.map((entry, index) => <li className="rounded border border-equine-hairline p-2" key={index}>
      <p>{words(entry.record)} · {words(entry.field)}</p>
      <dl className="grid grid-cols-[auto,1fr] gap-x-3">
        <dt>Previous value</dt><dd>{display(entry.old)}</dd>
        <dt>Corrected value</dt><dd>{display(entry.new)}</dd>
        <dt>Recorded by</dt><dd>{entry.by_user_id}</dd>
        <dt>Recorded at</dt><dd><time dateTime={entry.at}>{barnDate(entry.at, zone) ? barnTime(entry.at, zone, LESSON_TIME) : "Time unavailable"}</time></dd>
        <dt>Reason</dt><dd>{entry.reason}</dd>
      </dl>
    </li>)}</ol>
  </section>;
}

const savedText = { exception: "Exception recorded.", correction: "Correction saved.", goals: "Goal links saved." };
export default function TrainingWorkRecord({ selection, horseId, scope, user, zone, onSignedOut, onRefused, onSaved }) {
  const { requestConfig, capture } = scope;
  const load = useCallback(async () => {
    const { data } = await api.get("/training-work/queue", { ...requestConfig, params: { date: selection.date } });
    if (data?.date !== selection.date || ![data.open, data.outside_enrollment, data.settled_for_this_day].every(Array.isArray))
      throw new Error("Invalid queue");
    const rows = [...data.open, ...data.outside_enrollment, ...data.settled_for_this_day];
    return { row: rows.find(row => row.id === selection.id && row.horse_id === horseId && row.date === selection.date &&
      (user.role !== "trainer" || row.trainer_user_id === user.id)), truncated: data.truncated };
  }, [selection.id, selection.date, horseId, user.role, user.id, requestConfig]);
  const read = useWeekRead(load, capture, onSignedOut);
  if (read.state !== "ready") return <WeekReadState {...read} name="the work record" />;
  if (!read.data.row) return <p>{read.data.truncated ? "The queue was limited. This record could not be loaded." :
    "No work record available for this session."}</p>;
  return <Record key={JSON.stringify([read.data.row.id, read.data.row.version])} initialRow={read.data.row} scope={scope} user={user} zone={zone}
    onSignedOut={onSignedOut} onRefused={onRefused} onSaved={onSaved} reload={read.retry} />;
}

function Record({ initialRow, scope, user, zone, onSignedOut, onRefused, onSaved, reload }) {
  const [row, setRow] = useState(initialRow);
  const [form, setForm] = useState("");
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const sending = useRef(false);
  const { idFor, reset } = useRequestIds();
  useLayoutEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  const send = async fields => {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    const current = scope.capture();
    const payload = { ...fields, version: row.version };
    const request_id = idFor([row.id, form, payload]);
    try {
      const { data } = await api.post(`/training-work/${encodeURIComponent(row.id)}/${form}`,
        { ...payload, request_id }, scope.requestConfig);
      if (!current() || (!live.current && form !== "exception")) return;
      if (data?.id !== row.id || data.horse_id !== row.horse_id || data.date !== row.date ||
          !Number.isInteger(data.version) || data.version <= row.version) throw new Error("Unconfirmed work record");
      if (form === "exception" && (data.state !== "exception" || data.trainer_user_id !== row.trainer_user_id ||
          typeof data.exception?.kind !== "string" || !data.exception.kind ||
          typeof data.exception.reason !== "string" || !data.exception.reason.trim())) throw new Error("Unconfirmed exception");
      if (live.current) {
        setRow(data); setForm(""); reset();
      }
      onSaved(form, savedText[form], row.id);
    } catch (error) {
      if (!live.current || !current()) return;
      const kind = readFailure(error);
      if (kind === "signedOut") onSignedOut();
      else if (kind === "refused") onRefused();
      else if (error?.response?.status === 409) {
        onSaved(null, "The record needs another review. Loading the current version.");
        reload();
      } else if (error?.response?.status === 422) {
        onSaved(null, "Check the choices and try again.");
      } else onSaved(null, "Could not confirm the change. Try again.");
    } finally {
      sending.current = false;
      if (live.current && current()) setBusy(false);
    }
  };
  const props = { submit: send, busy, user, scope, row, onSignedOut };
  const actual = row.state === "completed" ? row.completion : null;
  const exception = row.state === "exception" ? row.exception : null;
  const policy = exception?.policy;
  const hasPolicy = Number.isInteger(policy?.terms_version) && policy.terms_version > 0 &&
    typeof policy.text === "string" && policy.text.trim().length > 0;
  return <section className="border-t border-equine-hairline pt-4 space-y-3">
    <h3 className="font-display text-lg">Work record</h3>
    <p>{row.date} · slot {row.slot} · Planned {words(row.planned_category)}{" "}
      <StatusPill tone="neutral">{row.state}</StatusPill></p>
    {actual && <div><p>Actual work · {segmentText(actual.segments)}</p><p>Performed by {actual.performer_user_id}</p>
      {actual.notes_pending ? <p>Notes pending</p> : <p>{actual.notes}</p>}</div>}
    {exception && <div className="space-y-1"><p>Exception · {words(exception.kind)}</p>
      <p>{exception.reason}</p>
      <p>{exception.actual_segments?.length ? `Actual work · ${segmentText(exception.actual_segments)}` : "No actual work recorded."}</p>
      <p>{words(exception.makeup)}</p>
      {hasPolicy ? <><p>Accepted terms version {policy.terms_version}</p><p>{policy.text}</p></> :
        <p>Accepted policy unavailable.</p>}
      {exception.fees_changed === false && <p>Fees unchanged by this exception.</p>}
      {exception.commitment_changed === false && <p>Weekly commitment unchanged by this exception.</p>}
    </div>}
    {actual && <section><h4 className="font-medium">Linked training goals</h4>
      {row.goal_links?.length ? <ul>{row.goal_links.map(link => <li key={link.goal_id}>{link.goal || link.goal_id}</li>)}</ul> :
        <p>No training goals linked to this session.</p>}
    </section>}
    {(actual || exception) && <History entries={row.corrections} zone={zone} />}
    {!form && <div className="flex flex-wrap gap-2">
      {row.state === "open" && <button type="button" className="btn-secondary" onClick={() => setForm("exception")}>Record exception</button>}
      {actual && <button type="button" className="btn-secondary" onClick={() => setForm("goals")}>Edit linked goals</button>}
      {(actual || exception) && <button type="button" className="btn-secondary" onClick={() => setForm("correction")}>Correct record</button>}
    </div>}
    {form === "exception" && <ExceptionFields {...props} />}
    {form === "goals" && <GoalFields {...props} />}
    {form === "correction" && <CorrectionFields {...props} />}
    {form && <button type="button" className="btn-secondary" disabled={busy} onClick={() => setForm("")}>Cancel edit</button>}
  </section>;
}
