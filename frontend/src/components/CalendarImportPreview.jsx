import React, { useState } from "react";

const PER_PAGE = 25;
const MAX_CONFIRM = 300;
const KINDS = { lesson: "One-off lesson", past_training: "Past training", future_training: "Planned training", standing_lesson: "Weekly lesson" };
const STATUSES = { ready: "Ready", needs_choice: "Choose a match", held: "On hold", already_here: "Already here", skipped: "Skipped" };

const resultWords = {
  created: "Imported", refused: "Refused", not_found: "Event no longer present", needs_choice: "Needs a match",
  already_here: "Already here", duplicate: "Duplicate", later: "Unsupported event type", held: "On hold", skipped: "Skipped",
};

export function summarizeImport(preview, results) {
  const reviewed = new Map(preview.rows.map(row => [row.key, { title: row.title || "Untitled event", start: row.start }]));
  return {
    created: results.filter(row => row.status === "created").length,
    rows: results.map(row => ({ ...(reviewed.get(row.key) || { title: "Event" }), status: resultWords[row.status] || "Not imported" })),
  };
}

function CalendarTime({ start, zone }) {
  return <time dateTime={start}>{start.replace("T", " ").replace(/([+-]\d\d:\d\d)$/, " UTC$1")}{zone && ` ${zone}`}</time>;
}

export function ImportResults({ outcome }) {
  return <div className="mt-2 text-sm">
    <p role="status">{outcome.created} imported. {outcome.rows.length - outcome.created} not imported.</p>
    <ul aria-label="Import results">{outcome.rows.map((row, i) => <li key={i}>
      {row.title} · {row.status}{row.start && <> · <CalendarTime start={row.start} /></>}
    </li>)}</ul>
  </div>;
}

export function CalendarTrainerSelect({ label, people, value, onChange }) {
  return <Pick caption={label} people={people} value={value} onChange={onChange} placeholder="Choose a trainer" />;
}

const labelKey = label => label.normalize("NFC").toLowerCase();

function pickerOptions(people) {
  const counts = new Map();
  const options = people.map(person => {
    const name = (person.full_name || person.name || "").trim().replace(/\s+/g, " ") || person.id;
    const key = labelKey(name);
    counts.set(key, (counts.get(key) || 0) + 1);
    return { id: person.id, name, label: name };
  });
  const used = new Set();
  const collisions = new Set();
  for (const option of options) {
    if (counts.get(labelKey(option.name)) > 1) option.label = `${option.name} · ${option.id}`;
    const key = labelKey(option.label);
    if (used.has(key)) collisions.add(key);
    used.add(key);
  }
  if (collisions.size) {
    // A literal name can already contain someone else's ID. Reserve the unique labels
    // and resolve the remaining choices by public ID, independently of roster order.
    for (const key of collisions) used.delete(key);
    const ambiguous = options.filter(option => collisions.has(labelKey(option.label)));
    ambiguous.sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
    for (const option of ambiguous) {
      const base = `${option.name} · ${option.id}`;
      option.label = base;
      let suffix = 2;
      while (used.has(labelKey(option.label))) option.label = `${base} (${suffix++})`;
      used.add(labelKey(option.label));
    }
  }
  return options;
}

function Pick({ caption, value, people, onChange, placeholder = "Choose…" }) {
  return <label className="block text-sm">{caption}
    <select className="input mt-1" value={value || ""} onChange={e => onChange(e.target.value)}>
      <option value="">{placeholder}</option>
      {pickerOptions(people).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
    </select>
  </label>;
}

function reviewedMatch(row) {
  const lesson = row.kind === "lesson";
  const lessonHorse = row.horses?.length === 1 ? row.horses[0].id : null;
  return {
    rider_id: lesson ? row.rider_id ?? null : null,
    horse_id: lesson ? lessonHorse : row.horse_id ?? null,
    start: row.start ?? null,
  };
}

function participantIds(options) {
  if (!Array.isArray(options)) return null;
  const ids = new Set();
  for (const option of options) {
    if (typeof option?.id !== "string" || !option.id.trim() ||
        typeof option.name !== "string" || !option.name.trim()) return null;
    ids.add(option.id);
  }
  return ids;
}

export default function CalendarImportPreview({ preview, busy, onConfirm, sourceLabel }) {
  const [choices, setChoices] = useState({});
  const [selected, setSelected] = useState([]);
  const [page, setPage] = useState(0);
  const rows = preview.rows;
  const { riders, horses } = preview.participant_options || {};
  const riderIds = participantIds(riders);
  const horseIds = participantIds(horses);
  const inRoster = ({ rider_id, horse_id }) =>
    (rider_id == null || riderIds.has(rider_id)) && (horse_id == null || horseIds.has(horse_id));
  if (!riderIds || !horseIds || rows.some(row =>
    !inRoster(reviewedMatch(row)) || (choices[row.key] && !inRoster(choices[row.key])))) {
    return <p className="mt-2 text-sm" role="status">Participant choices are unavailable. Preview the calendar again.</p>;
  }
  const update = (row, field, value) => {
    setChoices(old => ({ ...old, [row.key]: { ...old[row.key], [field]: value || null } }));
    if (field === (row.kind === "lesson" ? "rider_id" : "horse_id") &&
        (!value || (row.can_choose_another_participant === true && value === row[field]))) {
      setSelected(old => old.filter(key => key !== row.key));
    }
  };
  const toggle = key => setSelected(old => old.includes(key) ? old.filter(value => value !== key) : [...old, key]);
  const confirm = () => {
    const byKey = new Map(rows.map(row => [row.key, row]));
    onConfirm(selected.map(key => {
      const row = byKey.get(key);
      const reviewed = reviewedMatch(row);
      return {
        key, reviewed_match: reviewed,
        ...(row.kind === "lesson" ? { rider_id: reviewed.rider_id } : {}),
        horse_id: reviewed.horse_id, ...choices[key],
      };
    }));
  };
  const numPages = Math.ceil(rows.length / PER_PAGE);
  return <div className="mt-4 space-y-3">
    <h3 className="font-display text-xl">Review calendar events</h3>
    <p className="text-sm text-equine-inkMuted">Select the one-off lessons and past training sessions to import.</p>
    {(preview.problems || []).map((problem, i) => <p key={i} className="text-sm">{problem}</p>)}
    {rows.length === 0 && <p>No events to review.</p>}
    <ul className="space-y-3">
      {rows.slice(page * PER_PAGE, (page + 1) * PER_PAGE).map((row, i) => {
        const title = row.title || "Untitled event";
        const lesson = row.kind === "lesson";
        const supported = lesson || row.kind === "past_training";
        const occupied = row.status === "already_here" && row.can_choose_another_participant === true;
        const editable = supported && (occupied || ["ready", "needs_choice"].includes(row.status));
        const matchField = lesson ? "rider_id" : "horse_id";
        const picks = choices[row.key] || {};
        const match = matchField in picks ? picks[matchField] : row[matchField];
        const canSelect = match && (!occupied || match !== row[matchField]);
        const isSelected = selected.includes(row.key);
        return <li key={page * PER_PAGE + i} className="rounded-lg border border-equine-cloud p-3 space-y-2">
          <div className="font-medium">{title}</div>
          <div className="text-sm text-equine-inkMuted">{KINDS[row.kind] || "Event"} · {STATUSES[row.status] || "Unavailable"}
            {row.start && <> · <CalendarTime start={row.start} zone={preview.barn_timezone} /></>}
          </div>
          {row.reasons?.map((reason, j) => <p key={j} className="text-sm">{reason}</p>)}
          {editable && <>
            {(occupied || row.status === "needs_choice" || isSelected || !match) && <>
              <Pick caption={`${lesson ? "Rider" : "Horse"} for ${title}`} value={match} people={lesson ? riders : horses}
                onChange={value => update(row, matchField, value)} />
              {lesson && <Pick caption={`Lesson horse for ${title} (optional)`}
                value={"horse_id" in picks ? picks.horse_id : reviewedMatch(row).horse_id}
                people={horses} onChange={value => update(row, "horse_id", value)} />}
            </>}
            <label className="inline-flex items-center gap-2 text-sm">
              <input type="checkbox" checked={isSelected} disabled={!canSelect || (!isSelected && selected.length >= MAX_CONFIRM)}
                onChange={() => toggle(row.key)} />
              Import {title}
            </label>
          </>}
        </li>;
      })}
    </ul>
    {numPages > 1 && <div className="flex flex-wrap items-center gap-2">
      <button type="button" className="btn-secondary" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous events</button>
      <span>Page {page + 1} of {numPages}</span>
      <button type="button" className="btn-secondary" disabled={page + 1 >= numPages} onClick={() => setPage(page + 1)}>Next events</button>
    </div>}
    <div className="flex flex-wrap items-center gap-3">
      <button type="button" className="btn-primary" disabled={!selected.length || busy}
        onClick={confirm}>Confirm import</button>
      <span className="text-sm">{selected.length} selected{sourceLabel && ` from ${sourceLabel}`}</span>
    </div>
  </div>;
}
