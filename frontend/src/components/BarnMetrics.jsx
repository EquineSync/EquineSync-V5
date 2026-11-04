import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { Card, SectionEyebrow } from "./Primitives";

// FF-37-R005, R007, R012, R013: the measures the backend serves under a contract. Each one is read on its own, so one
// failing doesn't take the others away. A cell with no value means nothing was recorded, which is not the same as zero,
// and the page never shows the one as the other.
const NOT_RECORDED = "Not recorded";

const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const minutes = value => {
  const hours = Math.floor(value / 60), rest = value % 60;
  if (!hours) return `${rest} min`;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
};
const plain = value => String(value);
const shown = (cell, format) => (cell && cell.value !== null && cell.value !== undefined ? format(cell.value) : NOT_RECORDED);
const keyed = cells => Boolean(cells) && !("value" in cells);

function Rows({ testId, ids, label, columns, result }) {
  return (
    <ul className="mt-3 divide-y" data-testid={testId}>
      {ids.map(id => (
        <li key={id} className="py-3 break-words [overflow-wrap:anywhere]">
          <div className="font-semibold">{label(id)}</div>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 mt-1 text-sm">
            {columns.map(([series, title, format]) => (
              <div key={series}>
                <dt className="text-xs">{title}</dt>
                <dd>{shown(result[series]?.[id], format)}</dd>
              </div>
            ))}
          </dl>
        </li>
      ))}
    </ul>
  );
}

const Notes = ({ notes }) => notes.filter(Boolean).length > 0 && (
  <ul className="text-sm mt-3 space-y-1" data-testid="metric-notes">
    {notes.filter(Boolean).map(note => <li key={note}>{note}</li>)}
  </ul>
);

const window30 = result => `Last 30 days, to ${fmtDate(result.as_of)}.`;

function Coaching({ result }) {
  const ids = keyed(result.booked_lesson_minutes) ? Object.keys(result.booked_lesson_minutes) : [];
  const name = id => result.names?.[id] || "Someone no longer listed";
  ids.sort((a, b) => name(a).localeCompare(name(b)));
  return (
    <>
      <p className="text-sm mt-1">{window30(result)} Booked time is what was scheduled, not time worked.</p>
      {!ids.length && <p className="mt-3">Nothing was recorded in this period.</p>}
      {ids.length > 0 && <Rows testId="metric-coaching" ids={ids} label={name} result={result} columns={[
        ["booked_lesson_minutes", "Booked lesson time", minutes],
        ["sessions_with_unknown_hours", "Sessions with no hours", plain],
        ["explicit_actual_minutes", "Actual time", minutes],
      ]} />}
      <Notes notes={[
        result.capped && "Only part of this period could be read, so these totals may be low.",
        result.skipped_records > 0 && `${count(result.skipped_records, "record", "records")} could not be read and ${result.skipped_records === 1 ? "is" : "are"} not counted.`,
        result.unattributed_sessions > 0 && `${count(result.unattributed_sessions, "session names", "sessions name")} no trainer and ${result.unattributed_sessions === 1 ? "is" : "are"} not counted.`,
      ]} />
    </>
  );
}

function Turnout({ result }) {
  const ids = keyed(result.turnout_minutes) ? Object.keys(result.turnout_minutes) : [];
  const name = id => result.names?.[id] || "A horse no longer listed";
  ids.sort((a, b) => name(a).localeCompare(name(b)));
  return (
    <>
      <p className="text-sm mt-1">{window30(result)} Only recorded moves count, never the planned times.</p>
      {!ids.length && <p className="mt-3">Nothing was recorded in this period.</p>}
      {ids.length > 0 && <Rows testId="metric-turnout" ids={ids} label={name} result={result} columns={[
        ["turnout_minutes", "Turnout time", minutes],
        ["ongoing_turnouts", "Out now", plain],
        ["conflicting_intervals", "Conflicting records", plain],
        ["unknown_intervals", "Incomplete records", plain],
      ]} />}
      <Notes notes={[
        result.capped && "Only part of this period could be read, so these totals may be low.",
        result.unidentified_intervals > 0 && `${count(result.unidentified_intervals, "record names", "records name")} no horse and ${result.unidentified_intervals === 1 ? "is" : "are"} not counted.`,
        result.undated_intervals > 0 && `${count(result.undated_intervals, "record has", "records have")} no time that can be read and ${result.undated_intervals === 1 ? "is" : "are"} not counted.`,
      ]} />
    </>
  );
}

function Setup({ result }) {
  const confirmed = result.confirmed_completion;
  const ids = Object.keys(result.step_labels || {});
  const steps = result.self_reported_steps || {};
  const counted = status => value => plain(value[status] ?? 0);
  const reported = confirmed && confirmed.value !== null && confirmed.value !== undefined;
  return (
    <>
      <p className="text-sm mt-1">As of {fmtDate(result.as_of)}.</p>
      <p className="mt-3" data-testid="metric-setup-confirmed">
        {reported ? `Confirmed complete: ${confirmed.value} of ${count(confirmed.of, "person", "people")} with setup progress.` : `Confirmed complete: ${NOT_RECORDED.toLowerCase()}.`}
      </p>
      {reported && <>
        <p className="text-sm mt-1">Each step below is what people marked for themselves.</p>
        <Rows testId="metric-setup" ids={ids} label={id => result.step_labels[id]} result={Object.fromEntries(
          ["complete", "in_progress", "skipped", "pending"].map(status => [status, steps]))} columns={[
          ["complete", "Marked done", counted("complete")],
          ["in_progress", "In progress", counted("in_progress")],
          ["skipped", "Skipped", counted("skipped")],
          ["pending", "Not started", counted("pending")],
        ]} />
      </>}
      <Notes notes={[
        result.without_progress_record > 0 && `${count(result.without_progress_record, "person has", "people have")} no setup progress yet.`,
        result.unattributable_multi_barn > 0 && `${count(result.unattributable_multi_barn, "person works", "people work")} at more than one barn, so their progress can't be counted here.`,
      ]} />
    </>
  );
}

const VIEWS = {
  "trainer.coaching_time": { title: "Trainer coaching time", Body: Coaching },
  "facility.turnout_intervals": { title: "Turnout", Body: Turnout },
  "adoption.barn_setup_progress": { title: "Barn setup progress", Body: Setup },
};

function Measure({ metric }) {
  const view = VIEWS[metric.id];
  const [state, setState] = useState({ phase: "loading" });
  const load = useCallback(async live => {
    setState({ phase: "loading" });
    try {
      const { data } = await api.get(`/analytics/metrics/${encodeURIComponent(metric.id)}`);
      if (live()) setState({ phase: "loaded", data });
    } catch {
      if (live()) setState({ phase: "error" });
    }
  }, [metric.id]);
  useEffect(() => {
    let alive = true;
    load(() => alive);
    return () => { alive = false; };
  }, [load]);
  return (
    <Card hover={false} data-testid={`metric-${metric.id}`}>
      <h3 className="font-semibold">{view?.title || metric.title}</h3>
      {!view && <p className="text-sm mt-1">This measure can't be shown here yet.</p>}
      {view && state.phase === "loading" && <p role="status" className="text-sm mt-1">Loading…</p>}
      {view && state.phase === "error" && <>
        <p role="alert" className="text-sm mt-1">This measure could not be loaded.</p>
        <button type="button" className="btn-secondary min-h-11 mt-2" onClick={() => load(() => true)}>Try again</button>
      </>}
      {view && state.phase === "loaded" && <view.Body result={state.data} />}
    </Card>
  );
}

export default function BarnMetrics() {
  const [metrics, setMetrics] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    api.get("/analytics/metrics").then(r => { if (alive) setMetrics(r.data?.metrics || []); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, []);
  if (failed) return <p role="alert" className="mb-8">Barn measures could not be loaded.</p>;
  if (!metrics || !metrics.length) return null;
  return (
    <section className="mb-8" data-testid="barn-metrics">
      <SectionEyebrow>Barn measures</SectionEyebrow>
      <div className="grid gap-5 lg:grid-cols-2 mt-3">
        {metrics.map(metric => <Measure key={metric.id} metric={metric} />)}
      </div>
    </section>
  );
}
