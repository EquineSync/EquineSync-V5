import React, { useId, useLayoutEffect, useRef, useState } from "react";
import { Card, StatusPill } from "./Primitives";
import { words } from "./EventSectionPage";
import { cleanName, distinguishLabels, eventRiders } from "../lib/eventRiderLabels";

const measures = { placing: ["Placing", 1, 10000, "1"], class_size: ["Class size", 1, 10000, "1"],
  score: ["Score", 0, 100000, "any"], time_seconds: ["Time (seconds)", 0, 86400, "any"], faults: ["Faults", 0, 1000, "any"] };
const sources = { show_office_results: "Show office results", official_results_page: "Official results page", trainer_observed: "Trainer observation" };
const outcomes = ["completed", "eliminated", "retired", "did_not_start"];
const text = v => v == null || typeof v === "string";
function allowed(key, outcome) {
  if (key === "placing") return outcome === "completed";
  return key === "class_size" || outcome !== "did_not_start";
}
export function validResults(data, event) {
  return data?.event_id === event.id && text(data.note) && Array.isArray(data.results) && data.results.every(r =>
    typeof r?.entry_id === "string" && [r.rider_name, r.horse_name, r.division, r.review?.feedback, r.review?.next_steps].every(text) &&
    (event.can_manage ? Number.isInteger(r.version) && (!r.published || typeof r.published_is_current === "boolean") : typeof r.published_at === "string" && Boolean(r.published_at.trim())) && r.result && outcomes.includes(r.result.outcome) &&
    [r.result.source?.kind, r.result.source?.reference].every(text) &&
    Object.keys(measures).every(key => r.result[key] == null || Number.isFinite(r.result[key])));
}

function ResultForm({ entry, row, write, close }) {
  const [version] = useState(row?.version || 0);
  const initial = row?.result || {};
  const [outcome, setOutcome] = useState(initial.outcome || "completed");
  const [kind, setKind] = useState(initial.source?.kind || "");
  const [reference, setReference] = useState(initial.source?.reference || "");
  const [values, setValues] = useState(() => Object.fromEntries(Object.keys(measures).map(key => [key, initial[key] ?? ""])));
  async function save(e) {
    e.preventDefault();
    const numbers = Object.fromEntries(Object.entries(values).map(([key, value]) => [key, value === "" || !allowed(key, outcome) ? null : Number(value)]));
    if (await write("put", "/entries/" + encodeURIComponent(entry.id) + "/result", { version, outcome, source: { kind, reference }, ...numbers }, "Result saved.")) close();
  }
  return <form className="space-y-3 mt-4" onSubmit={save}>
    <div className="grid gap-3 sm:grid-cols-2"><label>Result outcome<select value={outcome} onChange={e => setOutcome(e.target.value)}>{outcomes.map(o => <option key={o} value={o}>{words(o)}</option>)}</select></label>
      <label>Result source<select required value={kind} onChange={e => setKind(e.target.value)}><option value="">Choose the recorded source</option>
        {Object.entries(sources).map(([k,v]) => <option key={k} value={k}>{v}</option>)}</select></label></div>
    <label>Source reference<input maxLength={2000} required value={reference} onChange={e => setReference(e.target.value)} /></label>
    <div className="grid gap-3 sm:grid-cols-3">{Object.entries(measures).filter(([k]) => allowed(k,outcome)).map(([key,[label,min,max,step]]) =>
      <label key={key}>{label}<input type="number" min={min} max={max} step={step} value={values[key]} onChange={e => setValues({ ...values, [key]: e.target.value })} /></label>)}</div>
    <button type="submit" className="btn-primary">Save result</button>{" "}<button type="button" onClick={close}>Cancel edit</button>
  </form>;
}

function ReviewForm({ row, write, close }) {
  const [version] = useState(row.version);
  const [feedback, setFeedback] = useState(row.review?.feedback || "");
  const [next, setNext] = useState(row.review?.next_steps || "");
  async function save(e) {
    e.preventDefault();
    if (await write("put", "/entries/" + encodeURIComponent(row.entry_id) + "/review",
      { version, feedback: feedback || null, next_steps: next || null }, "Review saved.")) close();
  }
  return <form onSubmit={save} className="space-y-3">
    <label>Feedback<textarea value={feedback} maxLength={2000} onChange={e => setFeedback(e.target.value)} /></label>
    <label>Next steps<textarea value={next} maxLength={2000} onChange={e => setNext(e.target.value)} /></label>
    <button type="submit" className="btn-primary">Save review</button>{" "}<button type="button" onClick={close}>Cancel edit</button>
  </form>;
}

function publicDetails(record) {
  const result = record?.result;
  return JSON.stringify([result?.outcome, result?.source?.kind, result?.source?.reference,
    ...Object.keys(measures).map(key => result?.[key]), record?.review?.feedback, record?.review?.next_steps]);
}

function completeReview(review) {
  return review != null && ["feedback", "next_steps"].every(key =>
    Object.prototype.hasOwnProperty.call(review, key) && (review[key] === null || typeof review[key] === "string"));
}

function verifyPublication(row) {
  const submitted = publicDetails(row);
  return {
    uncertain: "Publication is unconfirmed. The rider and authorized family may already be able to see this version.",
    changed: "This result changed. Publication of the version you submitted could not be verified. Review the current result.",
    retryLabel: "Retry this publication",
    verify(data) {
      const current = data.results.find(candidate => candidate.entry_id === row.entry_id);
      if (!current) return "changed";
      const receipt = current.published;
      if (current.version < row.version || (receipt && (!Number.isInteger(receipt.record_version) ||
        typeof receipt.at !== "string" || !receipt.at.trim() || !receipt.public?.result || !completeReview(receipt.public.review)))) return "reread";
      if (receipt?.record_version === row.version) return publicDetails(receipt.public) === submitted ? "confirmed" : "changed";
      return current.version === row.version ? "unconfirmed" : "changed";
    },
  };
}

function publicationContents(review) {
  if (review?.feedback && review?.next_steps) return "result, feedback and next steps";
  if (review?.feedback) return "result and feedback";
  if (review?.next_steps) return "result and next steps";
  return "result";
}

const resultName = (row, riderName = cleanName(row.rider_name) || "Rider") =>
  [riderName, cleanName(row.horse_name), cleanName(row.division)].filter(Boolean).join(" · ");

function staffResultLabels(event, results) {
  const entries = event.entries || [];
  const riders = eventRiders(entries);
  const divisions = new Map((Array.isArray(event.divisions) ? event.divisions : []).map(d => [d?.id, d?.name]));
  // Keep the event roster order even as entries gain a recorded result.
  const subjects = new Map(entries.map(entry => [entry.id, { ...entry, division: divisions.get(entry.division_id) }]));
  for (const row of results) subjects.set(row.entry_id, row);
  const nameCounts = new Map();
  const choices = Array.from(subjects, ([id, subject]) => {
    const base = resultName(subject).toLowerCase();
    nameCounts.set(base, (nameCounts.get(base) || 0) + 1);
    const person = riders.get(subject.rider_id);
    const ownName = cleanName(subject.rider_name);
    // An ordinal can distinguish two placeholders; a roster name cannot fill a redacted result.
    const label = person && ownName.toLowerCase() === person.name.toLowerCase()
      ? resultName(subject, person.label) : resultName(subject);
    return { id, base, label };
  });
  return new Map(distinguishLabels(choices, "entry").map(({ id, base, label }) =>
    [id, { name: label, duplicateName: nameCounts.get(base) > 1 }]));
}

function Record({ row, entry, name, manage, write, duplicateName, anyEdit, previewEntry, setOpenPanels }) {
  const headingId = useId();
  const namedRider = row?.rider_name?.trim();
  const identifiable = namedRider && namedRider.toLowerCase() !== "rider" &&
    (!duplicateName || (typeof row.rider_id === "string" && row.rider_id.trim() && row.entry_id.trim()));
  const [editing, setEditing] = useState("");
  const [publicationVersion, setPublicationVersion] = useState(null);
  const startButton = useRef(null);
  const previewHeading = useRef(null);
  const staleNotice = useRef(null);
  const returnFocus = useRef(false);
  const confirming = Boolean(identifiable && manage && entry && row && !row.published_is_current && publicationVersion === row.version);
  const entryId = entry?.id;
  const activePanel = confirming ? "publish" : (entryId && manage && editing ? "edit" : null);
  useLayoutEffect(() => {
    if (!activePanel) return;
    setOpenPanels(panels => [...panels, { entryId, kind: activePanel }]);
    return () => setOpenPanels(panels => panels.filter(panel => panel.entryId !== entryId));
  }, [activePanel, entryId, setOpenPanels]);
  const changedPreview = Boolean(manage && entry && row && !row.published_is_current &&
    publicationVersion !== null && publicationVersion !== row.version);
  useLayoutEffect(() => {
    if (changedPreview) staleNotice.current?.focus();
    else if (confirming) previewHeading.current?.focus();
    else if (returnFocus.current) {
      returnFocus.current = false;
      startButton.current?.focus();
    }
  }, [confirming, changedPreview]);
  const result = row?.result;
  const status = !manage ? "Published" : row?.published ? (row.published_is_current ? "Published" : "Changes since publication") : row?.review ? "Reviewed" : "Recorded";
  const close = () => setEditing("");
  const edit = kind => { setPublicationVersion(null); setEditing(kind); };
  const contents = publicationContents(row?.review);
  const savedContent = result && <>
      <p>{words(result.outcome)}</p>
      {result.source?.kind && result.source?.reference ? <><p>{sources[result.source.kind] || words(result.source.kind)}</p><p>{result.source.reference}</p></> : <p>{manage ? "Source not recorded" : "Source unavailable in this view"}</p>}
      <dl className="flex flex-wrap gap-4">{Object.entries(measures).filter(([key]) => result[key] != null).map(([key,[label]]) =>
        <div key={key}><dt>{label}</dt><dd>{result[key]}</dd></div>)}</dl>
      {row.review?.feedback && <div><h3 className="font-semibold">Feedback</h3><p>{row.review.feedback}</p></div>}
      {row.review?.next_steps && <div><h3 className="font-semibold">Next steps</h3><p>{row.review.next_steps}</p></div>}
    </>;
  async function publish() {
    if (await write("post", "/entries/" + encodeURIComponent(row.entry_id) + "/publish-result",
      { version: publicationVersion }, "Published. The rider and authorized family can see the " + contents + ".", true, verifyPublication(row))) setPublicationVersion(null);
  }
  return <Card role="region" aria-label={name}>
    <h2 className="font-display text-xl" id={headingId}>{name}</h2>
    {result && <StatusPill>{status}</StatusPill>}
    {changedPreview && <p role="status" tabIndex={-1} ref={staleNotice}>The saved result changed. Review the current version before publishing.</p>}
    {confirming ? <section aria-label="Publication preview" className="space-y-3">
      <h3 className="font-semibold" tabIndex={-1} ref={previewHeading}>Review what the rider and authorized family can see</h3>
      <p>The rider and authorized family can see the saved {contents} for {name}.</p>
      {savedContent}
      <p>Published information cannot be unpublished.</p>
      <div className="flex flex-wrap gap-3">
        <button className="btn-primary" type="button" onClick={publish}>Confirm publishing {contents} to rider and authorized family</button>
        <button type="button" onClick={() => { returnFocus.current = true; setPublicationVersion(null); }}>Cancel publication</button>
      </div>
    </section> : savedContent}
    {manage && entry && !confirming && (!editing ? <div className="flex flex-wrap gap-3 mt-3">
      <button type="button" className="btn-secondary" disabled={previewEntry != null} onClick={() => edit("result")}>{row ? "Edit result" : "Record result"} for {name}</button>
      {row && <button type="button" className="btn-secondary" disabled={previewEntry != null} onClick={() => edit("review")}>{row.review ? "Edit review" : "Add review"} for {name}</button>}
      {row && !row.published_is_current && !identifiable && <p>Publication is unavailable because the recipient cannot be identified from this result.</p>}
      {row && !row.published_is_current && identifiable && <button className="btn-primary" type="button" ref={startButton} aria-describedby={headingId}
        disabled={anyEdit || (previewEntry != null && previewEntry !== entryId)} onClick={() => setPublicationVersion(row.version)}>Publish {contents} to rider and authorized family…</button>}
    </div> : editing === "result" ? <ResultForm {...{ entry, row, write, close }} /> : <ReviewForm {...{ row, write, close }} />)}
  </Card>;
}
export default function EventResults({ event, data, write }) {
  const [openPanels, setOpenPanels] = useState([]);
  const anyEdit = openPanels.some(panel => panel.kind === "edit");
  const previewEntry = openPanels.find(panel => panel.kind === "publish")?.entryId;
  const panelControls = { anyEdit, previewEntry, setOpenPanels };
  const labels = event.can_manage ? staffResultLabels(event, data.results) : null;
  const entries = event.can_manage && event.status !== "cancelled" ? (event.entries || []).filter(e => e.state === "entered") : [];
  return <>
    {event.discipline && <p>Discipline · {event.discipline}</p>}
    {data.note && <p>{data.note}</p>}
    {anyEdit && <p>Save or cancel the open edits before publishing a result.</p>}
    {previewEntry != null && <p>Confirm or cancel the open publication before editing another result.</p>}
    {data.results.length === 0 && <p>{event.can_manage ? "No actual results recorded." : "No published results are available."}</p>}
    {data.results.map(row => <Record key={row.entry_id} row={row} {...panelControls}
      {...(labels ? labels.get(row.entry_id) : { name: resultName(row) })}
      entry={entries.find(e => e.id === row.entry_id)} manage={event.can_manage} write={write} />)}
    {entries.filter(e => !data.results.some(r => r.entry_id === e.id)).map(entry => <Record key={entry.id} entry={entry} {...panelControls}
      {...labels.get(entry.id)} manage write={write} />)}
  </>;
}
