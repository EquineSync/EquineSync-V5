import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { Card } from "./Primitives";

// FF-37-R005, R007, R012, R013: the measures the backend serves under a contract. Each one is read on its own, so one
// failing doesn't take the others away. A cell with no value means nothing was recorded, which is not the same as zero,
// and the page never shows the one as the other.
const NOT_RECORDED = "Not recorded";
const SHOWN_AT_FIRST = 8;

const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;

// The horses the Capacity card shows anywhere (in, held, or in restricted places): a note about telling horses apart
// applies only when there is one.
const horsesShown = (result) => ["occupied", "held", "in_restricted_places"].reduce(
  (n, name) => n + Object.values(result[name] || {}).reduce((m, cell) => m + (Number(cell && cell.value) || 0), 0), 0);
const minutes = value => {
  const hours = Math.floor(value / 60), rest = value % 60;
  if (!hours) return `${rest} min`;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
};
const plain = value => String(value);
const shown = (cell, format) => (cell && cell.value !== null && cell.value !== undefined ? format(cell.value) : NOT_RECORDED);
const keyed = cells => Boolean(cells) && !("value" in cells);

function Rows({ testId, ids, label, columns, result }) {
  const [all, setAll] = useState(false);
  const visible = all ? ids : ids.slice(0, SHOWN_AT_FIRST);
  return (
    <>
      <ul className="mt-3 divide-y" data-testid={testId}>
        {visible.map(id => (
          <li key={id} className="py-3 break-words [overflow-wrap:anywhere]">
            <div className="font-semibold">{label(id)}</div>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 mt-1 text-sm">
              {columns.map(([series, title, format, read]) => (
                <div key={series}>
                  <dt className="text-sm">{title}</dt>
                  <dd>{read ? read(id) : shown(result[series]?.[id], format)}</dd>
                </div>
              ))}
            </dl>
          </li>
        ))}
      </ul>
      {ids.length > SHOWN_AT_FIRST && <button type="button" className="underline min-h-11" onClick={() => setAll(value => !value)}>{all ? "Show Fewer" : `Show All ${ids.length}`}</button>}
    </>
  );
}

const Notes = ({ notes }) => notes.filter(Boolean).length > 0 && (
  <ul className="text-sm mt-3 space-y-1" data-testid="metric-notes">
    {notes.filter(Boolean).map(note => <li key={note}>{note}</li>)}
  </ul>
);

function Coaching({ result }) {
  const ids = keyed(result.booked_lesson_minutes) ? Object.keys(result.booked_lesson_minutes) : [];
  const name = id => result.names?.[id] || "Someone no longer listed";
  ids.sort((a, b) => name(a).localeCompare(name(b)));
  return (
    <>
      <p className="text-sm mt-1">Last 30 days. Booked time covers lessons marked complete, and is not time worked.</p>
      {!ids.length && !result.capped && !result.skipped_records && !result.unattributed_sessions && <p className="mt-3">Nothing was recorded in this period.</p>}
      {ids.length > 0 && <Rows testId="metric-coaching" ids={ids} label={name} result={result} columns={[
        ["booked_lesson_minutes", "Booked lesson time", minutes],
        ["sessions_with_unknown_hours", "Sessions with no actual hours", plain],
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
  const unresolved = result.unresolved_now || {};
  const outNow = id => (unresolved[id] > 0 ? "Unclear" : shown(result.ongoing_turnouts?.[id], plain));
  const leftOut = ids.some(id => result.conflicting_intervals?.[id]?.value > 0 || result.unknown_intervals?.[id]?.value > 0);
  return (
    <>
      <p className="text-sm mt-1">Last 30 days of recorded moves, never the planned times. Out now and incomplete records can be older.</p>
      {!ids.length && !result.capped && !result.unidentified_intervals && !result.undated_intervals && <p className="mt-3">Nothing was recorded in this period.</p>}
      {ids.length > 0 && <Rows testId="metric-turnout" ids={ids} label={name} result={result} columns={[
        ["turnout_minutes", "Turnout time", minutes],
        ["ongoing_turnouts", "Out now", plain, outNow],
        ["conflicting_intervals", "Conflicting records", plain],
        ["unknown_intervals", "Incomplete records", plain],
      ]} />}
      <Notes notes={[
        leftOut && "Turnout time leaves out conflicting and incomplete records, so a horse's total may be low.",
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
  const counted = status => value => (value[status] === undefined ? NOT_RECORDED : plain(value[status]));
  const others = ids.reduce((total, id) => total + (steps[id]?.value?.other || 0), 0);
  const reported = confirmed && confirmed.value !== null && confirmed.value !== undefined;
  return (
    <>
      <p className="text-sm mt-1">As of {fmtDate(result.as_of)}.</p>
      <p className="mt-3" data-testid="metric-setup-confirmed">
        {reported ? `Confirmed complete: ${confirmed.value} of ${count(confirmed.of, "person", "people")} with setup progress.` : `Confirmed complete: ${NOT_RECORDED.toLowerCase()}.`}
      </p>
      <p className="text-sm mt-1">Only a barn owner or admin can confirm setup, so a manager can't complete this count.</p>
      {reported && <>
        <p className="text-sm mt-1">Each step below is what people marked for themselves.</p>
        <Rows testId="metric-setup" ids={ids} label={id => result.step_labels[id]} result={Object.fromEntries(
          ["complete", "in_progress", "skipped", "pending"].map(status => [status, steps]))} columns={[
          ["complete", "Marked done", counted("complete")],
          ["in_progress", "In progress", counted("in_progress")],
          ["skipped", "Skipped", counted("skipped")],
          ["pending", "Not marked", counted("pending")],
        ]} />
      </>}
      <Notes notes={[
        result.without_progress_record > 0 && `${count(result.without_progress_record, "person has", "people have")} no setup progress yet.`,
        others > 0 && `${count(others, "mark", "marks")} could not be read and ${others === 1 ? "is" : "are"} not shown.`,
        result.unattributable_multi_barn > 0 && `${count(result.unattributable_multi_barn, "person has", "people have")} a place at another barn, now or in the past, so their progress can't be counted here.`,
      ]} />
    </>
  );
}

// FF-37-R003. Kinds as core/facility_locations.KINDS names them.
const KIND_LABELS = { barn: "Barns", wing: "Wings", stall: "Stalls", paddock: "Paddocks", pasture: "Pastures", drylot: "Dry lots", arena: "Arenas",
  wash_rack: "Wash racks", area: "Other areas" };
// Rounded down, so a place still free never reads as 100% (each place counts up to its capacity, never more).
const percent = value => `${Math.floor(value * 100 + 1e-9)}%`;
// The barn's calendar date for a moment, in the barn's zone (the viewer's own clock may be a day apart).
const barnDay = (value, zone) => {
  if (!value || !zone) return fmtDate(value);
  try {
    return new Intl.DateTimeFormat("en-US", { timeZone: zone, month: "short", day: "numeric", year: "numeric" })
      .format(new Date(value));
  } catch {
    return fmtDate(value);
  }
};

function Capacity({ result }) {
  const ids = keyed(result.usable_capacity) ? Object.keys(result.usable_capacity) : [];
  const label = id => KIND_LABELS[id] || id;
  ids.sort((a, b) => label(a).localeCompare(label(b)));
  const missing = id => result.places_without_capacity?.[id]?.value || 0;
  // A total or rate left out says why: some places have no capacity set, or none of this kind is in use.
  const usable = id => (result.usable_capacity?.[id]?.value !== null && result.usable_capacity?.[id]?.value !== undefined
    ? plain(result.usable_capacity[id].value)
    : missing(id) ? `Unknown: ${count(missing(id), "place has", "places have")} no capacity set` : "No usable places");
  const rate = id => (result.occupancy_rate?.[id]?.value !== null && result.occupancy_rate?.[id]?.value !== undefined
    ? percent(result.occupancy_rate[id].value) : missing(id) ? "Not shown: capacity unknown" : "No usable places");
  const over = ids.reduce((n, id) => n + (result.over_capacity?.[id]?.value || 0), 0);
  return (
    <>
      <p className="text-sm mt-1">
        Now{result.as_of ? `, as of ${barnDay(result.as_of, result.time_zone)}` : ""}{result.time_zone ? ` (${result.time_zone})` : ""}. Where horses live, not turnout. A hold counts as taken; planned placements don't.
      </p>
      {!ids.length && <p className="mt-3">No places are set up yet. Add them on Stalls &amp; Locations.</p>}
      {ids.length > 0 && <Rows testId="metric-capacity" ids={ids} label={label} result={result} columns={[
        ["usable_capacity", "Usable capacity", plain, usable],
        ["occupancy_rate", "Taken", plain, rate],
        ["occupied", "Horses in", plain],
        ["held", "Held", plain],
        ["restricted_capacity", "Restricted or quarantined capacity", plain],
        ["in_restricted_places", "Horses in or held in restricted or quarantined places", plain],
      ]} />}
      <Notes notes={[
        // The stays' notes never count places: two stays may be on one place.
        result.unplaced_assignments > 0 && (result.unplaced_assignments === 1
          ? "1 stay isn't counted: it names a place that isn't set up."
          : `${result.unplaced_assignments} stays aren't counted: each names a place that isn't set up.`),
        result.unidentified_assignments > 0 && `${count(result.unidentified_assignments, "stay names", "stays name")} no horse, so ${result.unidentified_assignments === 1 ? "it is" : "each is"} counted as one horse.`,
        result.assignments_on_unavailable_places > 0 && (result.assignments_on_unavailable_places === 1
          ? "1 stay isn't counted: it's on a place marked unavailable."
          : `${result.assignments_on_unavailable_places} stays aren't counted: each is on a place marked unavailable.`),
        result.unavailable_places > 0 && `${count(result.unavailable_places, "place is", "places are")} unavailable and not counted as capacity.`,
        // Only the total is known, not how many places hold them, so the words never count places; and a kind's
        // Taken may itself be "Not shown", so the note doesn't point at it.
        over > 0 && `${count(over, "horse is", "horses are")} over capacity. A place counts as full, never more.`,
        result.horse_index_unreadable === true && horsesShown(result) > 0 && "Some horse records can't be read, so a horse may be counted twice.",
      ]} />
    </>
  );
}

const VIEWS = {
  "trainer.coaching_time": { title: "Trainer Coaching Time", Body: Coaching },
  "facility.turnout_intervals": { title: "Turnout", Body: Turnout },
  "facility.capacity_snapshot": { title: "Capacity", Body: Capacity },
  "adoption.barn_setup_progress": { title: "Barn Setup Progress", Body: Setup },
};

function Measure({ metric }) {
  const view = VIEWS[metric.id];
  const [state, setState] = useState({ phase: "loading" });
  const load = useCallback(async live => {
    setState({ phase: "loading" });
    try {
      const { data } = await api.get(`/analytics/metrics/${encodeURIComponent(metric.id)}`);
      if (live()) setState({ phase: "loaded", data });
    } catch (e) {
      // Switched off since the list was read: there's nothing to retry.
      if (live()) setState({ phase: e?.response?.status === 404 ? "gone" : "error" });
    }
  }, [metric.id]);
  useEffect(() => {
    if (!view) return undefined;
    let alive = true;
    load(() => alive);
    return () => { alive = false; };
  }, [load, view]);
  if (state.phase === "gone") return null;
  return (
    <Card hover={false} data-testid={`metric-${metric.id}`}>
      <h3 className="font-semibold">{view?.title || metric.title}</h3>
      {!view && <p className="text-sm mt-1">This measure can't be shown here yet.</p>}
      {view && state.phase === "loading" && <p role="status" className="text-sm mt-1">Loading…</p>}
      {view && state.phase === "error" && <>
        <p role="alert" className="text-sm mt-1">This measure could not be loaded.</p>
        <button type="button" className="btn-secondary min-h-11 mt-2" onClick={() => load(() => true)}>Try Again</button>
      </>}
      {view && state.phase === "loaded" && <view.Body result={state.data} />}
    </Card>
  );
}

// `refresh` re-reads everything: a new value from the page's Refresh button.
export default function BarnMetrics({ refresh = 0 }) {
  const [metrics, setMetrics] = useState(null);
  const [failed, setFailed] = useState(false);
  const [reads, setReads] = useState(0);
  useEffect(() => {
    let alive = true;
    setFailed(false);
    api.get("/analytics/metrics").then(r => { if (alive) setMetrics(r.data?.metrics || []); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [refresh, reads]);
  if (failed) return (
    <div className="mt-8">
      <p role="alert">Barn measures could not be loaded.</p>
      <button type="button" className="btn-secondary min-h-11 mt-2" onClick={() => setReads(n => n + 1)}>Try Again</button>
    </div>
  );
  if (!metrics || !metrics.length) return null;
  return (
    <section className="mt-8" aria-labelledby="barn-metrics-heading" data-testid="barn-metrics">
      <h2 id="barn-metrics-heading" className="font-display text-2xl">Barn Measures</h2>
      <div className="grid gap-5 lg:grid-cols-2 mt-3">
        {metrics.map(metric => <Measure key={`${metric.id}:${refresh}:${reads}`} metric={metric} />)}
      </div>
    </section>
  );
}
