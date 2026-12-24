import React, { useCallback, useEffect, useRef, useState } from "react";
import { fmtDateTime } from "../lib/api";
import useCareRead from "../hooks/useCareRead";
import { SHARED_TASK, SHARED_TASK_NOTE } from "../lib/sharedTaskNote";

// Founder, 31 Oct 2026 15:21Z: owners see every care item on their horse. The barn's daily checks and alerts,
// as recorded: what was checked, the status staff recorded, when. A list the server does not offer (403/404) is left
// out. Owner transparency T4 (founder Q1-Q4, 31 Oct 2026 18:21Z): "Show notes" asks for the notes too, where the
// server offers them; an older note the barn is still reviewing says so, and nothing else is shown for it.
const CHECK_LABELS = { feed: "Feed check", hay: "Hay check", hay_net: "Hay net check", water: "Water check",
  bedding: "Bedding check", general: "General observation" };
// An alert is raised from a check, so its type is the check's type (routes/horse_ledger._upsert_alert_from_check).
const ALERT_LABELS = { feed: "Feed", hay: "Hay", hay_net: "Hay net", water: "Water", bedding: "Bedding",
  general: "General" };
const CHECK_STATUS = { ok: "OK", needs_attention: "Needs attention", missed: "Missed", not_applicable: "Not applicable" };
const ALERT_STATUS = { open: "Open", acknowledged: "Acknowledged by the barn", closed: "Closed" };
const SEVERITY = { info: "Information", attention: "Needs attention", urgent: "Urgent" };  // routes/horse_ledger._SEVERITY_RANK
const label = (map, value) => map[value] || String(value || "").replace(/_/g, " ") || "Recorded";
const EMPTY = { rows: null, hidden: false, failed: false, retrying: false, offer: false };
// The free text a check can carry besides its notes (DailyCheckDrawer's payload inputs).
const CHECK_TEXT = [["general", "observation", "Observation"], ["hay_access", "exception", "Exception"],
  ["feed", "missed_reason", "Missed reason"]];
const UNDER_REVIEW = "The barn is reviewing this older note. It will appear here once released.";
// An ISO date-time only: Date.parse alone turns words like "colic 12" into a date.
const ISO = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/;

// A time only when it is one: a value that does not parse is never shown as text.
function When({ value }) {
  if (typeof value !== "string" || !ISO.test(value) || !Number.isFinite(Date.parse(value))) return <span>Time not recorded</span>;
  return <time dateTime={value}>{fmtDateTime(value)}</time>;
}

function useList(read, horseId, path, params) {
  const [state, setState] = useState(EMPTY);
  const epoch = useRef(0);
  const key = JSON.stringify(params);
  const load = useCallback(async () => {
    const attempt = ++epoch.current;
    setState((s) => ({ ...s, retrying: s.failed }));  // a retry keeps the section (and focus) in place
    try {
      const { data } = await read(`/horse-ledger/${encodeURIComponent(horseId)}/${path}`, { params: JSON.parse(key) });
      if (attempt !== epoch.current) return;
      if (!Array.isArray(data?.items)) throw new Error("not a list");
      setState({ rows: data.items, hidden: false, failed: false, retrying: false, offer: data.notes_available === true,
                 more: data.more === true });
    } catch (err) {
      if (attempt !== epoch.current) return;
      const status = err?.response?.status;
      setState({ rows: null, hidden: status === 403 || status === 404, failed: !(status === 403 || status === 404),
                 retrying: false });
    }
  }, [read, horseId, path, key]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load]);
  const clear = useCallback(() => { epoch.current += 1; setState(EMPTY); }, []);
  return [state, load, clear];
}

function Section({ title, testid, state, reload, empty, more, children, level = 2 }) {
  if (state.hidden || (!state.rows && !state.failed)) return null;  // left out, or still loading
  const Heading = level === 4 ? "h4" : "h2";  // nested under a horse's heading on a lessee's home
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2" data-testid={testid}>
      <Heading className={level === 4 ? "font-display text-xl" : "font-display text-2xl"}>{title}</Heading>
      {state.failed && <div className="space-y-2">
        <p className="text-sm" role="status">{title} could not be loaded. They are not shown, not missing.</p>
        <button type="button" className="btn-secondary" onClick={reload} disabled={state.retrying}>
          {state.retrying ? "Loading…" : `Try loading ${title.toLowerCase()} again`}</button>
      </div>}
      {state.rows && state.rows.length === 0 && <p className="text-sm text-equine-inkMuted" role="status">{empty}</p>}
      {state.rows && state.rows.length > 0 && <ul className="text-sm divide-y divide-equine-hairline">{children}</ul>}
      {state.rows && state.more && more && <p className="text-sm text-equine-inkMuted" role="status">{more}</p>}
    </section>
  );
}

const Field = ({ name, children }) => <span><span className="sr-only">{name}: </span>{children}</span>;

// Notes as written (founder Q3), the review placeholder, or a task shared with another family's horse (G-067).
// Only strings are shown.
function Notes({ row, texts }) {
  if (row.notes_state === "under_review") return <p className="basis-full text-equine-inkMuted italic" data-testid="owner-note-under-review">{UNDER_REVIEW}</p>;
  if (row.notes_state === SHARED_TASK) return <p className="basis-full text-equine-inkMuted" data-testid="owner-note-shared-task">{SHARED_TASK_NOTE}</p>;
  const shown = texts.filter(([, value]) => typeof value === "string" && value.trim());
  if (!shown.length) return null;
  return <div className="basis-full space-y-0.5" data-testid="owner-note">
    {shown.map(([name, value]) => <p key={name} className="whitespace-pre-wrap"><span className="text-equine-inkMuted">{name}: </span>{value}</p>)}
  </div>;
}
// Founder, 8 Nov 2026 (item 10): the medication given, with who gave it (name and profile type), the medicine or
// supplement, the dose, when, and any notes. Read from the task path (core.care_dose_list); the server leaves the
// list out (404) while its switch is off. An active lessee reads it as the owner does (founder answer 11, 9 Nov).
// Notes are shown with the dose, as the founder asked; the server sends only the text this reader may read, or that
// it is under review.
const DOSE_OUTCOME = { done: "Given", refused: "Refused", skipped: "Not given", partial: "Partly given",
  issue: "Problem recorded" };
// Founder C58: where the server sends the word (CARE_DOSE_OUTCOMES_ENABLED), it is said as the founder put it.
const doseWord = (d) => (typeof d.outcome_word === "string" && d.outcome_word
  ? d.outcome_word.charAt(0).toUpperCase() + d.outcome_word.slice(1) : label(DOSE_OUTCOME, d.outcome));
// A supplement row: the feed's outcome, as the completion records the whole feed and never each supplement.
const FEED_OUTCOME = { done: (f) => `Given with the ${f}`, skipped: (f) => `The ${f} was not given`,
  refused: (f) => `The ${f} was refused`, partial: (f) => `The ${f} was partly given`,
  issue: (f) => `A problem was recorded with the ${f}` };
const feedOutcome = (d) => {
  const feed = `${typeof d.with_feed === "string" && d.with_feed ? `${d.with_feed} ` : ""}feed`;
  return (FEED_OUTCOME[d.outcome] || ((f) => `Recorded with the ${f}`))(feed);
};
function DoseRow({ d }) {
  const amount = [d.dose, d.unit].filter((v) => typeof v === "string" && v).join(" ");
  const who = d.given_by || {};
  return (
    <li className="py-2 flex flex-wrap gap-x-3" data-testid={`owner-dose-${d.id}`}>
      <span className="font-medium">{typeof d.medication === "string" && d.medication ? d.medication : "Medication"}</span>
      {amount && <Field name="Dose">{amount}</Field>}
      {typeof d.route === "string" && d.route && <Field name="Route">{d.route}</Field>}
      <Field name="Outcome">{d.kind === "supplement" ? feedOutcome(d) : doseWord(d)}{d.corrected ? " (corrected)" : ""}</Field>
      <span className="text-equine-inkMuted">
        By {typeof who.name === "string" && who.name ? who.name : "a person whose name is not recorded"}
        {typeof who.profile_type === "string" && who.profile_type ? `, ${who.profile_type}` : ""}
      </span>
      <span className="text-equine-inkMuted">{d.time_known === false ? <span>Time not recorded</span> : <When value={d.given_at} />}</span>
      <Notes row={d} texts={[["Note", d.notes], ["Reason", d.reason]]} />
    </li>
  );
}

const checkTexts = (c) => [["Notes", c.notes], ...CHECK_TEXT.map(([group, key, name]) => [name, c.payload?.[group]?.[key]])];

function AlertRow({ a, showNotes }) {
  return (
    <li className="py-2 flex flex-wrap gap-x-3" data-testid={`owner-alert-${a.id}`}>
      <span className="font-medium">{label(ALERT_LABELS, a.alert_type)}</span>
      <Field name="Severity">{label(SEVERITY, a.severity)}</Field>
      <Field name="Status">{label(ALERT_STATUS, a.status)}</Field>
      <span className="text-equine-inkMuted">Opened <When value={a.first_seen_at} />
        {a.closed_at ? <>, closed <When value={a.closed_at} /></> : null}</span>
      {showNotes && <Notes row={a} texts={[["Resolution", a.resolution_note]]} />}
    </li>
  );
}

// The given list alone, for a lessee's home (founder answer 11, 9 Nov 2026: an active lessee sees the medication given
// list; LeasedHorseMedications). The same rows and rules as on the owner's care page; the server decides who reads it.
export function MedicationsGiven({ horseId, title = "Medication and supplements given" }) {
  const clears = useRef([]);
  const read = useCareRead(() => clears.current.forEach((clear) => clear()), horseId);
  const [doses, reloadDoses, clearDoses] = useList(read, horseId, "medications-given", { days: 30, limit: 50 });
  clears.current = [clearDoses];
  if (!horseId) return null;
  return (
    <Section title={title} testid={`lessee-medications-given-${horseId}`} state={doses} reload={reloadDoses} level={4}
      empty="No medication or supplements are recorded for this horse in the last 30 days."
      more="Not every dose from the last 30 days is shown here: these are the latest.">
      {(doses.rows || []).map((d) => <DoseRow key={d.id} d={d} />)}
    </Section>
  );
}

export default function OwnerCareRecords({ horseId }) {
  const clears = useRef([]);
  const read = useCareRead(() => clears.current.forEach((clear) => clear()), horseId);
  const [showNotes, setShowNotes] = useState(false);
  const withNotes = showNotes ? { notes: 1 } : {};
  const [checks, reloadChecks, clearChecks] = useList(read, horseId, "daily-checks", { limit: 20, ...withNotes });
  const [open, reloadOpen, clearOpen] = useList(read, horseId, "alerts", { limit: 20, status: "active", ...withNotes });
  const [closed, reloadClosed, clearClosed] = useList(read, horseId, "alerts", { limit: 10, status: "closed", ...withNotes });
  const [doses, reloadDoses, clearDoses] = useList(read, horseId, "medications-given", { days: 30, limit: 50 });
  clears.current = [clearChecks, clearOpen, clearClosed, clearDoses];
  if (!horseId) return null;
  const offered = checks.offer || open.offer || closed.offer;
  return (
    <>
      {(offered || showNotes) && (
        <div className="flex justify-end">
          <button type="button" className="btn-secondary" aria-pressed={showNotes} onClick={() => setShowNotes((v) => !v)}
                  data-testid="owner-show-notes">{showNotes ? "Hide notes" : "Show notes"}</button>
        </div>
      )}
      <Section title="Medication and supplements given" testid="owner-medications-given" state={doses} reload={reloadDoses}
        empty="No medication or supplements are recorded for this horse in the last 30 days."
        more="Not every dose from the last 30 days is shown here: these are the latest.">
        {(doses.rows || []).map((d) => <DoseRow key={d.id} d={d} />)}
      </Section>
      <Section title="Daily checks" testid="owner-daily-checks" state={checks} reload={reloadChecks}
        empty="No daily checks are recorded for this horse yet.">
        {(checks.rows || []).map((c) => (
          <li key={c.id} className="py-2 flex flex-wrap gap-x-3" data-testid={`owner-daily-check-${c.id}`}>
            <span className="font-medium">{label(CHECK_LABELS, c.check_type)}</span>
            <Field name="Status">{label(CHECK_STATUS, c.status)}</Field>
            <span className="text-equine-inkMuted"><When value={c.checked_at} /></span>
            {showNotes && <Notes row={c} texts={checkTexts(c)} />}
          </li>
        ))}
      </Section>
      <Section title="Open alerts" testid="owner-open-alerts" state={open} reload={reloadOpen}
        empty="No open alerts for this horse.">
        {(open.rows || []).map((a) => <AlertRow key={a.id} a={a} showNotes={showNotes} />)}
      </Section>
      <Section title="Closed alerts" testid="owner-closed-alerts" state={closed} reload={reloadClosed}
        empty="No closed alerts are recorded for this horse.">
        {(closed.rows || []).map((a) => <AlertRow key={a.id} a={a} showNotes={showNotes} />)}
      </Section>
    </>
  );
}
