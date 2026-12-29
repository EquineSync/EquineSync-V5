import React, { useCallback, useState } from "react";
import { api } from "../lib/api";
import { staffLabel } from "../lib/staffDirectory";
import { useWeekRead, WeekReadState } from "./TrainingWeekRead";

const CATEGORIES = ["ride", "lunge", "groundwork", "hand_walk", "other"];
const KINDS = ["cancelled_by_trainer", "cancelled_by_owner", "horse_unavailable", "weather", "other"];
const MAKEUP = ["per_policy", "offered", "none"];
const TRAINING_PLAN_RESPONSE_LIMIT = 500;
const labels = { performer_user_id: "Actual performer", segments: "Actual segments", notes: "Notes", kind: "Exception type",
  reason: "Exception reason", makeup: "Makeup", actual_segments: "Actual segments", per_policy: "Per accepted policy" };
export const words = value => labels[value] || String(value || "").replace(/_/g, " ");
export const segmentText = segments => (segments || []).map(segment =>
  `${words(segment.category)}${segment.measured_minutes == null ? "" : ` · ${segment.measured_minutes} min`}`).join(", ");

function Select({ name, values, value, onChange }) {
  return <label className="grid gap-1">{name}
    <select className="input" required value={value} onChange={event => onChange(event.target.value)}>
      <option value="">Choose</option>
      {values.map(item => <option value={item} key={item}>{words(item)}</option>)}
    </select>
  </label>;
}

function Segments({ value, set }) {
  const update = (i, key, item) => set(value.map((segment, index) => i === index ? { ...segment, [key]: item } : segment));
  return <fieldset className="space-y-2"><legend>Actual work</legend>
    {value.map((segment, i) => <div key={i} className="flex flex-wrap items-end gap-2">
      <Select name={`Activity ${i + 1}`} values={CATEGORIES} value={segment.category} onChange={v => update(i, "category", v)} />
      <label className="grid gap-1">Measured minutes {i + 1} (optional)
        <input type="number" min="1" max="480" step="1" value={segment.measured_minutes ?? ""}
          onChange={e => update(i, "measured_minutes", e.target.value === "" ? null : Number(e.target.value))} />
      </label>
      <button type="button" className="underline min-h-[44px]" onClick={() => set(value.filter((_, j) => j !== i))}>
        Remove segment {i + 1}</button>
    </div>)}
    <button type="button" className="btn-secondary" disabled={value.length >= 12}
      onClick={() => set([...value, { category: "", measured_minutes: null }])}>Add actual segment</button>
  </fieldset>;
}

export function ExceptionFields({ submit, busy }) {
  const [kind, setKind] = useState("");
  const [reason, setReason] = useState("");
  const [makeup, setMakeup] = useState("per_policy");
  const [segments, setSegments] = useState([]);
  return <form onSubmit={event => {
    event.preventDefault(); submit({ kind, reason: reason.trim(), makeup, actual_segments: segments });
  }}>
    <fieldset disabled={busy} className="grid gap-3">
      <legend className="font-medium">Record exception</legend>
      <Select name="Exception type" value={kind} values={KINDS} onChange={setKind} />
      <label className="grid gap-1">Exception reason
        <textarea required maxLength={1000} value={reason} onChange={e => setReason(e.target.value)} />
      </label>
      <Select name="Makeup" value={makeup} values={MAKEUP} onChange={setMakeup} />
      <Segments value={segments} set={setSegments} />
      <button className="btn-primary justify-self-start" disabled={!reason.trim() || !kind} type="submit">Save exception</button>
    </fieldset>
  </form>;
}

function PerformerChoices({ user, scope, onSignedOut, value, set }) {
  const { requestConfig, capture } = scope;
  const load = useCallback(async () => {
    const path = user.role === "trainer" ? "/trainer/directory" : "/staff-portal/staff-directory";
    const { data } = await api.get(path, requestConfig);
    if (!Array.isArray(data?.items)) throw new Error("Invalid directory");
    return data.items;
  }, [requestConfig, user.role]);
  const read = useWeekRead(load, capture, onSignedOut);
  if (read.state !== "ready") return <WeekReadState {...read} name="people" />;
  return <label className="grid gap-1">Actual performer
    <select required value={value} onChange={e => set(e.target.value)}>
      <option value="">Choose a person</option>
      {read.data.map(person => <option key={person.id} value={person.id}>{staffLabel(person)}</option>)}
    </select>
  </label>;
}

export function CorrectionFields({ row, submit, busy, user, scope, onSignedOut }) {
  const completed = row.state === "completed";
  const fields = completed ? ["performer_user_id", "segments", ...(row.completion.notes_pending ? [] : ["notes"])] :
    ["kind", "reason", "makeup", "actual_segments"];
  const [field, setField] = useState("");
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const choose = next => {
    setField(next);
    const old = (completed ? row.completion : row.exception)[next];
    setValue(next === "performer_user_id" ? "" : old ?? "");
  };
  return <form onSubmit={event => {
    event.preventDefault(); submit({ field, value: typeof value === "string" ? value.trim() : value, reason: reason.trim() });
  }}>
    <fieldset disabled={busy} className="grid gap-3">
      <legend className="font-medium">Correct record</legend>
      <Select name="Field to correct" value={field} values={fields} onChange={choose} />
      {field === "performer_user_id" && <PerformerChoices user={user} scope={scope} onSignedOut={onSignedOut} value={value} set={setValue} />}
      {(field === "segments" || field === "actual_segments") && <Segments value={value || []} set={setValue} />}
      {(field === "kind" || field === "makeup") && <Select name={words(field)} values={field === "kind" ? KINDS : MAKEUP}
        value={value} onChange={setValue} />}
      {(field === "reason" || field === "notes") && <label className="grid gap-1">{field === "notes" ? "Corrected notes" : "Corrected exception reason"}
        <textarea required maxLength={field === "notes" ? 4000 : 1000} value={value} onChange={e => setValue(e.target.value)} />
      </label>}
      <label className="grid gap-1">Reason for correction
        <textarea required maxLength={1000} value={reason} onChange={e => setReason(e.target.value)} />
      </label>
      <button className="btn-primary justify-self-start" disabled={!field || !reason.trim() || (field !== "actual_segments" && !value.length)}
        type="submit">Save correction</button>
    </fieldset>
  </form>;
}

export function GoalFields({ row, submit, busy, user, scope, onSignedOut }) {
  const { requestConfig, capture } = scope;
  const existing = row.goal_links || [];
  const [ids, setIds] = useState(() => existing.map(link => link.goal_id));
  const load = useCallback(async () => {
    const { data } = await api.get("/feature-modules/training-plans", requestConfig);
    if (!Array.isArray(data?.records)) throw new Error("Invalid goals");
    const plans = data.records.filter(plan => !plan.archived_at && (plan.data?.horse_id || plan.horse_id) === row.horse_id &&
      (user.role !== "trainer" || (plan.data?.trainer_user_id || plan.data?.trainer_id) === row.trainer_user_id));
    return { plans, limitReached: data.records.length >= TRAINING_PLAN_RESPONSE_LIMIT };
  }, [requestConfig, user.role, row.horse_id, row.trainer_user_id]);
  const read = useWeekRead(load, capture, onSignedOut);
  if (read.state !== "ready") return <WeekReadState {...read} name="plan goals" />;
  // A current link may be outside the options page. Preserve it until the person explicitly removes it.
  const options = new Map(existing.map(link => [link.goal_id, link.goal || link.goal_id]));
  read.data.plans.forEach(plan => options.set(plan.id, plan.data?.goal || plan.id));
  const changed = ids.length !== existing.length || existing.some(link => !ids.includes(link.goal_id));
  return <form onSubmit={e => { e.preventDefault(); submit({ goal_ids: ids }); }}>
    <fieldset disabled={busy} className="grid gap-2">
      <legend className="font-medium">Training plan goals for this horse</legend>
      {!read.data.plans.length && <p>No current plan goals were returned for this session.</p>}
      {read.data.limitReached && <p>More training plan goals may exist.</p>}
      {Array.from(options, ([id, label]) => <label key={id}>
        <input type="checkbox" checked={ids.includes(id)} disabled={!ids.includes(id) && ids.length >= 20}
          onChange={e => setIds(e.target.checked ? [...ids, id] : ids.filter(item => item !== id))} /> {label}
      </label>)}
      <button type="submit" className="btn-primary justify-self-start" disabled={!changed}>Save goal links</button>
    </fieldset>
  </form>;
}

// FF-13-R009: current items on the practice lists this session's trainer keeps. The session's goal links are sent
// unchanged, so saving here changes only the practice links.
export function PracticeFields({ row, submit, busy, scope, onSignedOut }) {
  const { requestConfig, capture } = scope;
  const existing = row.practice_links || [];
  const [ids, setIds] = useState(() => existing.map(link => link.item_id));
  const load = useCallback(async () => {
    const { data } = await api.get(`/training-work/${encodeURIComponent(row.id)}/practice-options`, requestConfig);
    if (typeof data?.available !== "boolean" || !Array.isArray(data.items)) throw new Error("Invalid practice items");
    return data;
  }, [requestConfig, row.id]);
  const read = useWeekRead(load, capture, onSignedOut);
  if (read.state !== "ready") return <WeekReadState {...read} name="practice items" />;
  // A current link may no longer be offered. Keep it until the person explicitly removes it.
  const options = new Map(existing.map(link => [link.item_id, link.text || link.item_id]));
  read.data.items.forEach(item => options.set(item.id, item.rider_name ? `${item.rider_name}: ${item.text}` : item.text));
  const changed = ids.length !== existing.length || existing.some(link => !ids.includes(link.item_id));
  const goalIds = (row.goal_links || []).map(link => link.goal_id);
  return <form onSubmit={e => { e.preventDefault(); submit({ goal_ids: goalIds, practice_item_ids: ids }); }}>
    <fieldset disabled={busy} className="grid gap-2">
      <legend className="font-medium">Practice items on this trainer's lists</legend>
      {!read.data.available && <p>Practice lists are not turned on.</p>}
      {read.data.available && !read.data.items.length && <p>No current practice items were returned for this session.</p>}
      {read.data.more && <p>More practice items may exist.</p>}
      {Array.from(options, ([id, label]) => <label key={id}>
        <input type="checkbox" checked={ids.includes(id)} disabled={!ids.includes(id) && ids.length >= 20}
          onChange={e => setIds(e.target.checked ? [...ids, id] : ids.filter(item => item !== id))} /> {label}
      </label>)}
      <button type="submit" className="btn-primary justify-self-start" disabled={!changed}>Save Practice Links</button>
    </fieldset>
  </form>;
}
