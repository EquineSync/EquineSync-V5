import React, { useCallback, useImperativeHandle, useLayoutEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { barnDate, barnTime, LESSON_TIME } from "../lib/barnTime";
import { readFailure } from "../lib/readFailure";
import { useRequestIds } from "../lib/riderAssessments";
import { StatusPill } from "./Primitives";
import { useWeekRead, WeekReadState } from "./TrainingWeekRead";
import { CorrectionFields, ExceptionFields, GoalFields, PracticeFields, segmentText, words } from "./TrainingWorkRecordForm";

function History({ entries, zone }) {
  if (!entries?.length) return <p>No corrections recorded.</p>;
  const display = value => Array.isArray(value) ? segmentText(value) || "No segments" : String(value ?? "No value recorded");
  return <section aria-label="Correction History">
    <h4 className="font-medium">Correction History</h4>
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

function commandFailure(error) {
  const kind = readFailure(error);
  if (kind !== "failed") return kind;
  switch (error?.response?.status) {
    case 409: return "conflict";
    case 422: return "invalid";
    default: return "unconfirmed";
  }
}

export default function TrainingWorkRecord({ selection, horseId, scope, user, zone, detailRef, pendingKeys = [],
  beginCommand, onSignedOut, onSettlement }) {
  const { requestConfig, capture } = scope;
  const [receipt, setReceipt] = useState(null);
  const load = useCallback(async () => {
    const { data } = await api.get("/training-work/queue", { ...requestConfig, params: { date: selection.date } });
    if (data?.date !== selection.date || ![data.open, data.outside_enrollment, data.settled_for_this_day].every(Array.isArray))
      throw new Error("Invalid queue");
    const rows = [...data.open, ...data.outside_enrollment, ...data.settled_for_this_day];
    return { row: rows.find(row => row.id === selection.id && row.horse_id === horseId && row.date === selection.date &&
      (user.role !== "trainer" || row.trainer_user_id === user.id)), truncated: data.truncated };
  }, [selection.id, selection.date, horseId, user.role, user.id, requestConfig]);
  const read = useWeekRead(load, capture, onSignedOut);
  const { retry, refresh } = read;
  const matched = read.data?.row;
  const row = matched && receipt?.id === matched.id && receipt.version > matched.version ? receipt : matched;
  const version = row?.version;
  const refreshing = read.state === "refreshing";
  const reauthorize = useCallback(() => {
    setReceipt(null);
    retry(); // Only a fresh matching queue row can restore the detail.
  }, [retry]);
  useImperativeHandle(detailRef, () => ({
    id: selection.id,
    refresh,
    reauthorize,
    reconcile(savedVersion) {
      if (version === undefined || version < savedVersion) retry();
      else if (refreshing) refresh(); // Supersede the older read and keep the current-version draft.
    },
  }), [selection.id, version, refreshing, retry, refresh, reauthorize]);
  if (read.state === "refused" || (read.state === "ready" && !matched)) return <>
    {read.state === "refused" ? <WeekReadState state="refused" /> :
      <p>{read.data.truncated ? "The queue was limited. This record could not be loaded." :
        "No work record available for this session."}</p>}
    <button type="button" className="btn-secondary" onClick={reauthorize}>Retry work record</button>
  </>;
  if (read.state !== "ready" && !(refreshing && read.data?.row)) return <WeekReadState {...read} name="the work record" />;
  const key = JSON.stringify([row.id, row.version]);
  const busy = pendingKeys.includes(key);
  return <>
    {refreshing && <WeekReadState {...read} name="the work record" />}
    <fieldset disabled={refreshing || busy}>
      <Record key={key} row={row} scope={scope} user={user} zone={zone} busy={busy} begin={() => beginCommand(key)}
        onSignedOut={onSignedOut} onConfirmed={setReceipt} onSettlement={onSettlement} />
    </fieldset>
  </>;
}

function Record({ row, scope, user, zone, busy, begin, onSignedOut, onConfirmed, onSettlement }) {
  const [form, setForm] = useState("");
  const live = useRef(true);
  const { idFor } = useRequestIds();
  useLayoutEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  const send = async fields => {
    const current = scope.capture();
    const release = begin();
    if (!release) return;
    try {
      const payload = { ...fields, version: row.version };
      const request_id = idFor([row.id, form, payload]);
      // Practice links save through the goal-link route (FF-13-R009).
      const { data } = await api.post(`/training-work/${encodeURIComponent(row.id)}/${form === "practice" ? "goals" : form}`,
        { ...payload, request_id }, scope.requestConfig);
      if (!current()) return;
      if (data?.id !== row.id || data.horse_id !== row.horse_id || data.date !== row.date ||
          !Number.isInteger(data.version) || data.version <= row.version) throw new Error("Unconfirmed work record");
      if (form === "exception" && (data.state !== "exception" || data.trainer_user_id !== row.trainer_user_id ||
          typeof data.exception?.kind !== "string" || !data.exception.kind ||
          typeof data.exception.reason !== "string" || !data.exception.reason.trim())) throw new Error("Unconfirmed exception");
      const originatingEditor = live.current;
      const samePage = onSettlement("saved", form, row, originatingEditor, data.version);
      if (samePage && originatingEditor) onConfirmed(data);
    } catch (error) {
      if (!current()) return;
      onSettlement(commandFailure(error), form, row, live.current);
    } finally {
      release();
    }
  };
  const props = { submit: send, busy, user, scope, row, onSignedOut };
  const actual = row.state === "completed" ? row.completion : null;
  const exception = row.state === "exception" ? row.exception : null;
  const practice = Array.isArray(row.practice_links);  // sent only while practice lists are on
  const policy = exception?.policy;
  const hasPolicy = Number.isInteger(policy?.terms_version) && policy.terms_version > 0 &&
    typeof policy.text === "string" && policy.text.trim().length > 0;
  return <section className="border-t border-equine-hairline pt-4 space-y-3">
    <h3 className="font-display text-lg">Work Record</h3>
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
    {actual && <section><h4 className="font-medium">Linked Training Goals</h4>
      {row.goal_links?.length ? <ul>{row.goal_links.map(link => <li key={link.goal_id}>{link.goal || link.goal_id}</li>)}</ul> :
        <p>No training goals linked to this session.</p>}
    </section>}
    {actual && practice && <section><h4 className="font-medium">Linked Practice Items</h4>
      {row.practice_links.length ? <ul>{row.practice_links.map(link => <li key={link.item_id}>{link.text || link.item_id}</li>)}</ul> :
        <p>No practice items linked to this session.</p>}
    </section>}
    {(actual || exception) && <History entries={row.corrections} zone={zone} />}
    {!form && <div className="flex flex-wrap gap-2">
      {row.state === "open" && <button type="button" className="btn-secondary" onClick={() => setForm("exception")}>Record exception</button>}
      {actual && <button type="button" className="btn-secondary" onClick={() => setForm("goals")}>Edit linked goals</button>}
      {actual && practice && <button type="button" className="btn-secondary" onClick={() => setForm("practice")}>Link Practice Items</button>}
      {(actual || exception) && <button type="button" className="btn-secondary" onClick={() => setForm("correction")}>Correct record</button>}
    </div>}
    {form === "exception" && <ExceptionFields {...props} />}
    {form === "goals" && <GoalFields {...props} />}
    {form === "practice" && <PracticeFields {...props} />}
    {form === "correction" && <CorrectionFields {...props} />}
    {form && <button type="button" className="btn-secondary" disabled={busy} onClick={() => setForm("")}>Cancel edit</button>}
  </section>;
}
