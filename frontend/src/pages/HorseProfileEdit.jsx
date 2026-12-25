// FF-06-R010 (a): a horse's profile details, edited on their own page. A save sends a request id and, for each field it
// changes, the value this page read (core/horse_profile_writes.guarded_write). So it never overwrites what someone else
// changed meanwhile: the server names those fields instead, and nothing is saved until the person chooses. The same save
// sent again after a lost answer lands once.
import React, { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import BackLink from "../components/BackLink";
import UnavailableState from "../components/UnavailableState";

// Each field is one PATCH /horses/{id} lets this person change (routes/horses.py _HORSE_EDIT_FIELDS, and for barn
// management _HORSE_MANAGER_FIELDS). Identity details change through the identity page, stall and turnout through
// their plan, and the photo through its own control: none of them is here.
export const FIELDS = [
  { key: "discipline", label: "Discipline" },
  { key: "barn_name", label: "Barn name" },
  { key: "allergies", label: "Allergies", list: true },
  { key: "insurance", label: "Insurance" },
  { key: "emergency_notes", label: "Emergency notes", long: true },
  { key: "training_goals", label: "Training goals", long: true },
];
export const MANAGER_FIELDS = [
  { key: "status", label: "Status", options: ["active", "stall_rest", "rehab", "retired"] },
  { key: "wellness_score", label: "Wellness score", whole: true },
];
const EVERY_FIELD = [...FIELDS, ...MANAGER_FIELDS];
// core/barn_scope.BARN_MANAGEMENT_ROLES, matched as written, as horse_profile_writes.edits_as_manager matches it.
const MANAGERS = ["admin", "barn_owner", "barn_manager"];
// Who edits any horse they can read, by role (require_profile_edit); anyone else edits as the horse's owner side.
const BY_ROLE = [...MANAGERS, "trainer"];
export const OWNER_SIDE = ["horse_owner", "parent", "rider"];

export const LOST = "The answer didn't arrive, so the change may or may not have been saved. Send it again: it won't be saved twice.";
const MERGED = "This profile was merged into another horse. Edit that horse instead.";   // refuse_merged_profile's words
const CHANGED = "Someone changed this horse since you opened it. Review their change, then save again.";   // guarded_write's
const STATUS_WORDS = { active: "Active", stall_rest: "Stall rest", rehab: "Rehab", retired: "Retired" };

const text = (value) => (value == null ? "" : Array.isArray(value) ? value.join(", ") : String(value));
const shown = (field, value) => {
  const words = text(value);
  if (words === "") return "blank";
  return field?.options ? STATUS_WORDS[words] || words : words;
};
// What a field's text is sent as: a list split at its commas, a whole number or nothing, else the words as typed.
const sent = (field, value) => {
  if (field.list) return value.split(",").map((part) => part.trim()).filter(Boolean);
  if (field.whole) return value.trim() === "" ? null : Number(value);
  return value.trim();
};
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `req-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
// The horse as this page read it: each field's stored value (the base a save is checked against), and its text.
const valuesOf = (horse) => ({
  read: Object.fromEntries(EVERY_FIELD.map((field) => [field.key, horse[field.key] ?? null])),
  form: Object.fromEntries(EVERY_FIELD.map((field) => [field.key, text(horse[field.key])])),
});
const refusal = (detail) => detail?.message || (typeof detail === "string" ? detail : "The change was not saved.");

/** Whether the horse page offers this person the editor: the server's own answer where the horse carries it (the
 *  photo block's can_edit, horse_profile_writes.may_edit_profile), else the roles that edit any horse by role. Never
 *  for a merged profile, which nothing edits. */
export function offersProfileEdit(user, horse) {
  if (!horse || horse.lifecycle_state === "merged") return false;
  if (typeof horse.photo?.can_edit === "boolean") return horse.photo.can_edit;
  return BY_ROLE.includes(user?.role);
}

export default function HorseProfileEdit() {
  const { id } = useParams();
  const scope = useOperationalContext(() => setHorse(undefined));
  const { user, requestConfig, capture } = scope;
  const fields = MANAGERS.includes(user?.role) ? EVERY_FIELD : FIELDS;
  const [horse, setHorse] = useState(undefined);   // undefined while loading, null when refused (403/404), or "failed"
  const [attempt, setAttempt] = useState(0);
  const [read, setRead] = useState({});
  const [form, setForm] = useState({});
  const [conflict, setConflict] = useState(null);   // the server's 409: the fields someone changed, and their values now
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  // The save as it was sent, {id, body}. Sent again unchanged it keeps its id, so a save whose answer was lost lands
  // once; any other save is a new request.
  const pending = useRef(null);

  useEffect(() => {
    let live = true;
    const current = capture();
    setHorse(undefined);
    api.get(`/horses/${encodeURIComponent(id)}`, requestConfig)
      .then((response) => {
        if (!live || !current()) return;
        const values = valuesOf(response.data);
        setRead(values.read); setForm(values.form); setHorse(response.data);
      })
      .catch((err) => { if (live && current()) setHorse([403, 404].includes(err?.response?.status) ? null : "failed"); });
    return () => { live = false; };
  }, [id, requestConfig, capture, attempt]);

  const changedFrom = (base) => fields.filter((field) => form[field.key] !== text(base[field.key]));
  const send = async (base) => {
    const changed = changedFrom(base);
    const loose = changed.find((field) => field.whole && form[field.key].trim() !== "" && !Number.isInteger(Number(form[field.key])));
    if (loose) { setError(`Enter the ${loose.label.toLowerCase()} as a whole number.`); return; }
    const body = {
      ...Object.fromEntries(changed.map((field) => [field.key, sent(field, form[field.key])])),
      base: Object.fromEntries(changed.map((field) => [field.key, base[field.key]])),
    };
    if (!pending.current || JSON.stringify(pending.current.body) !== JSON.stringify(body)) pending.current = { id: newRequestId(), body };
    const { id: requestId } = pending.current;
    const current = capture();
    setBusy(true); setError(""); setSaved(false); setConflict(null);
    try {
      const response = await api.patch(`/horses/${encodeURIComponent(id)}`, { ...body, request_id: requestId }, requestConfig);
      if (!current()) return;
      pending.current = null;
      const values = valuesOf(response.data);
      setRead(values.read); setForm(values.form); setHorse(response.data); setSaved(true);
    } catch (err) {
      if (!current()) return;
      const detail = err?.response?.data?.detail;
      // No answer, or the server failed while answering: the save may have landed. The same id goes again.
      if (!err?.response || err.response.status >= 500) { setError(LOST); return; }
      // The server couldn't decide just now and recorded nothing: the same id goes again too.
      if (detail?.code === "horse_profile_retry") { setError(refusal(detail)); return; }
      pending.current = null;
      if (detail?.code === "horse_profile_changed" && Array.isArray(detail.changed_fields)) { setConflict(detail); return; }
      setError(refusal(detail));   // a refusal (stall rest, a merged profile, not theirs to edit): nothing was saved
    } finally {
      if (current()) setBusy(false);
    }
  };
  const theirs = () => Object.fromEntries(conflict.changed_fields.map((key) => [key, conflict.current?.[key] ?? null]));
  // Use Theirs: their value replaces what was typed for each field they changed. Nothing is sent.
  const takeTheirs = () => {
    const now = theirs();
    setRead({ ...read, ...now });
    setForm({ ...form, ...Object.fromEntries(Object.entries(now).map(([key, value]) => [key, text(value)])) });
    setConflict(null);
  };
  // Save Mine: what was typed goes again, now checked against their values, as a new request.
  const saveMine = () => {
    const base = { ...read, ...theirs() };
    setRead(base);
    if (changedFrom(base).length) send(base); else setConflict(null);
  };
  const edit = (key, value) => { setForm({ ...form, [key]: value }); setSaved(false); };

  const fallback = OWNER_SIDE.includes(user?.role) ? `/owner/horses/${encodeURIComponent(id)}` : `/horses/${encodeURIComponent(id)}`;
  if (scope.locked) return <div role="status">Sign in again to edit this horse.</div>;
  if (horse === undefined) return <div role="status" className="text-equine-inkMuted" data-testid="horse-profile-edit-loading">Loading…</div>;
  if (horse === null) return <div data-testid="horse-profile-edit"><BackLink fallback={fallback} /><UnavailableState title="This horse isn't available to you." /></div>;
  if (horse === "failed") return (
    <div data-testid="horse-profile-edit"><BackLink fallback={fallback} />
      <p role="status" className="mb-3">This horse couldn't be loaded.</p>
      <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setAttempt((n) => n + 1)} data-testid="horse-profile-edit-retry">Try Again</button>
    </div>);
  const blocked = horse.lifecycle_state === "merged" ? MERGED : horse.photo?.can_edit === false ? "You can't edit this horse's profile." : "";
  const changed = changedFrom(read);
  const input = "w-full border border-equine-hairline rounded-lg px-3 py-2 min-h-11 bg-transparent";
  return (
    <div className="max-w-2xl" data-testid="horse-profile-edit">
      <BackLink fallback={fallback} />
      <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-4">
        <div>
          <h1 className="font-display text-3xl">Edit Profile</h1>
          <p className="text-equine-inkMuted" data-testid="horse-profile-edit-name">{horse.name}</p>
        </div>
        {blocked ? <p role="status" data-testid="horse-profile-edit-blocked">{blocked}</p> : (
          <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); send(read); }}>
            {fields.map((field) => {
              const value = form[field.key] ?? "";
              const name = `horse-profile-${field.key}`;
              return (
                <div key={field.key}>
                  <label className="block text-sm text-equine-inkMuted mb-1" htmlFor={name}>{field.label}</label>
                  {field.options ? (
                    <select id={name} className={input} value={value} onChange={(event) => edit(field.key, event.target.value)}>
                      {text(read[field.key]) === "" && <option value="">Not set</option>}
                      {[...new Set([...field.options, ...(text(read[field.key]) ? [text(read[field.key])] : [])])].map((option) =>
                        <option key={option} value={option}>{STATUS_WORDS[option] || option}</option>)}
                    </select>
                  ) : field.long ? (
                    <textarea id={name} className={input} rows={3} value={value} onChange={(event) => edit(field.key, event.target.value)} />
                  ) : (
                    <input id={name} className={input} type={field.whole ? "number" : "text"} step={field.whole ? 1 : undefined}
                      value={value} onChange={(event) => edit(field.key, event.target.value)} />
                  )}
                  {field.list && <p className="text-sm text-equine-inkMuted mt-1">Separate each one with a comma.</p>}
                </div>
              );
            })}
            {conflict && (
              <div role="alert" className="rounded-lg border border-equine-hairline p-4 space-y-3" data-testid="horse-profile-conflict">
                <p>{conflict.message || CHANGED}</p>
                <ul className="space-y-2">
                  {conflict.changed_fields.map((key) => {
                    const field = EVERY_FIELD.find((candidate) => candidate.key === key);
                    return (
                      <li key={key} data-testid={`horse-profile-conflict-${key}`}>
                        <div className="font-medium">{field?.label || key}</div>
                        <div>Now: {shown(field, conflict.current?.[key])}</div>
                        <div>Yours: {shown(field, form[key])}</div>
                      </li>
                    );
                  })}
                </ul>
                <div className="flex flex-wrap gap-2">
                  <button type="button" className="btn-secondary min-h-[44px]" onClick={takeTheirs} disabled={busy} data-testid="horse-profile-use-theirs">Use Theirs</button>
                  <button type="button" className="btn-primary min-h-[44px]" onClick={saveMine} disabled={busy} data-testid="horse-profile-save-mine">Save Mine</button>
                </div>
              </div>
            )}
            {error && <p role="alert" className="text-equine-clay" data-testid="horse-profile-edit-error">{error}</p>}
            {saved && <p role="status" data-testid="horse-profile-edit-saved">Saved.</p>}
            {!conflict && (
              <button type="submit" className="btn-primary min-h-[44px] disabled:opacity-50" disabled={busy || changed.length === 0}
                data-testid="horse-profile-edit-save">Save</button>
            )}
          </form>
        )}
      </section>
    </div>
  );
}
