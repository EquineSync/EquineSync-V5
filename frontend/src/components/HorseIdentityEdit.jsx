// FF-06-R001, R002 (founder C83, C84): the owner changes any identity item, with no approval. A change to breed, age, sex
// or date of birth needs a note, which stays with the horse's passport. With no owner on file, barn management acts as the
// owner and the history says so. Barn management and a trainer send a change request instead, which the owner accepts or
// declines here. Behind the server's identity_authority switch: while it is off this shows nothing.
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import useCareRead from "../hooks/useCareRead";
import { api, fmtDate } from "../lib/api";
import IdentityRequestReceipt, { NOT_NOTIFIED, NotNotified } from "./IdentityRequestReceipt";

const FIELDS = [["name", "Name"], ["breed", "Breed"], ["color", "Color"], ["age", "Age"], ["height_hands", "Height (hands)"],
  ["sex", "Sex"], ["microchip_number", "Microchip number"], ["tattoo_number", "Tattoo number"], ["registry_numbers", "Registry numbers"]];
const input = "w-full border border-equine-hairline rounded-lg px-3 py-2 min-h-11 bg-transparent";
const text = (value) => (value == null ? "" : Array.isArray(value) ? value.join(", ") : String(value));
const message = (err) => {
  const detail = err?.response?.data?.detail;
  return detail?.message || (typeof detail === "string" ? detail : "The change was not saved. Check the horse, then try again.");
};
const shown = (value) => (value == null || value === "" ? "blank" : text(value));
// FF-06-R007: the operation id a request is sent with. The same id sent again (after a lost answer) is the same request.
const newOperationId = () => globalThis.crypto?.randomUUID?.() || `op-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
const OUTCOME_NOT_TOLD = { delivery_failed: "The notice couldn't be sent.", requester_unreachable: "They couldn't be reached in EquineSync.",
  sending: "Sending the notice didn't finish." };
const LOST_ASK = "The answer didn't arrive, so the request may or may not have been saved. Send it again: it won't be asked twice.";
const LOST_EDIT = "The answer didn't arrive, so the change may or may not have been saved. Send it again: it won't be saved twice.";
// A date of birth as typed, in the words the server's history uses for it (horse_identity_authority.range_text).
const birthText = (birth) => (birth.mode === "range" ? `${birth.low} to ${birth.high} years` : birth.value);
const LABELS = { date_of_birth: "Date of birth" };
const birthForm = (data) => {
  const stated = data.values.date_of_birth || "";
  if (data.date_of_birth_precision === "age_range" && data.age_range) return { mode: "range", value: "", low: text(data.age_range.low), high: text(data.age_range.high) };
  return { mode: /^\d{4}$/.test(stated) ? "year" : "day", value: stated, low: "", high: "" };
};

export default function HorseIdentityEdit({ horseId, onChanged, refresh = 0 }) {
  const { user } = useAuth() || {};
  const [data, setData] = useState(null);
  const [form, setForm] = useState({});
  const [birth, setBirth] = useState({ mode: "day", value: "", low: "", high: "" });
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  // FF-06-R010 (b): a change that met a newer version: the fields changed since, their values now, and what was typed.
  const [conflict, setConflict] = useState(null);
  const [busy, setBusy] = useState(false);
  const editing = useRef(false);   // a save elsewhere re-reads the version without wiping what is being typed here
  // FF-06-R007: the request as it was sent, {id, body}. Sent again after a lost answer it goes exactly as it went, even
  // if the horse is read again meanwhile; dropped once the person changes it.
  const operation = useRef(null);
  const read = useCareRead(() => setData(null), horseId);
  const load = useCallback(() => read(`/horses/${encodeURIComponent(horseId)}/identity/authority`).then((r) => {
    setData(r.data);
    if (editing.current) return;
    setForm(Object.fromEntries(FIELDS.map(([key]) => [key, text(r.data.values[key])])));
    setBirth(birthForm(r.data));
    setNote("");
  }).catch(() => setData(null)), [horseId, read]);
  useEffect(() => { load(); }, [load, refresh]);

  const updates = useMemo(() => {
    if (!data) return {};
    const out = {};
    for (const [key] of FIELDS) if (form[key] !== text(data.values[key])) out[key] = form[key];
    const was = birthForm(data);
    if (birth.mode === "range" && (was.mode !== "range" || birth.low !== was.low || birth.high !== was.high)) out.age_range = { low: birth.low, high: birth.high };
    if (birth.mode !== "range" && (was.mode === "range" || birth.value !== was.value)) out.date_of_birth = birth.value;
    return out;
  }, [data, form, birth]);

  const authorities = Object.values(data?.authority || {});
  const canEdit = authorities.includes("edit"), canAsk = authorities.includes("request");
  // Founder answer 18: with the owner on file unreachable, the profile's manager decides others' requests.
  const decidesFor = (row) => (row.can_decide === undefined ? canEdit : row.can_decide);
  if (!data || !(canEdit || canAsk)) return null;
  const changedBirth = "date_of_birth" in updates || "age_range" in updates;
  const dirtyAny = Object.keys(updates).length > 0;
  const noteNeeded = canAsk ? dirtyAny : changedBirth || data.note_fields.some((field) => field in updates);
  const dirty = dirtyAny;
  const save = async (e) => {
    e.preventDefault(); setBusy(true); setError(""); setConflict(null);
    try {
      let told = true;
      // FF-06-R007, R010 (b): the change or the request goes with the operation id of the one effect intended.
      if (!operation.current) operation.current = { id: newOperationId(), body: canEdit
        ? { version: data.version, updates, note } : { updates, reason: note, base_version: data.version } };
      const { id, body } = operation.current;
      if (canEdit) await api.post(`/horses/${encodeURIComponent(horseId)}/identity/edit`, { ...body, operation_id: id });
      else {
        // Told only when the server says so: a state it never kept is not a notice sent.
        told = (await api.post(`/horses/${encodeURIComponent(horseId)}/identity/requests`,
          { ...body, operation_id: id }))?.data?.notification?.state === "notified";
      }
      operation.current = null;
      editing.current = false; toast.success(canEdit ? "Saved" : told ? "Sent to the owner" : NOT_NOTIFIED); await load(); onChanged?.();
    } catch (err) {
      // A change or request whose answer never arrived may have been saved: sending it again is the same one, never a
      // second. A refusal the server confirmed (a 4xx that isn't "may or may not have been saved") saved nothing, so the
      // next send is a new one, against the horse as read again (a version that changed meanwhile, say).
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      const unknown = detail?.code === (canEdit ? "horse_correction_unknown" : "identity_request_unknown");
      if (status && status < 500 && !unknown) operation.current = null;
      setError(!err?.response ? (canEdit ? LOST_EDIT : LOST_ASK) : unknown && canEdit ? LOST_EDIT : message(err));
      if (canEdit && detail?.code === "horse_changed" && Array.isArray(detail.changed_fields)) {
        // FF-06-R010 (b): the horse is read again, and what this person typed stays over it; every other field shows the
        // horse as it stands, so saving again never puts back a value someone else changed.
        const typed = Object.fromEntries(FIELDS.filter(([key]) => key in updates).map(([key]) => [key, form[key]]));
        const typedBirth = changedBirth ? birth : null;
        setConflict({ fields: detail.changed_fields, current: detail.current || {}, typed: { ...typed, ...(typedBirth ? { date_of_birth: birthText(typedBirth) } : {}) } });
        const typedNote = note;
        editing.current = false;
        await load();
        editing.current = Object.keys(typed).length > 0 || Boolean(typedBirth);
        setForm((now) => ({ ...now, ...typed }));
        if (typedBirth) setBirth(typedBirth);
        setNote(typedNote);   // the reason they gave stays with what they typed
      }
    }
    finally { setBusy(false); }
  };
  // FF-06-R010 (b), as Use Theirs on the profile editor (FF-06-R010 a): for each field changed since, the horse as it stands
  // (read again with the conflict) replaces what was typed. Other typed fields and the note stay, and nothing is sent: Save
  // Changes then sends what is left, as a new change.
  const takeTheirs = () => {
    const named = conflict.fields;
    setForm((now) => ({ ...now, ...Object.fromEntries(FIELDS.filter(([key]) => named.includes(key)).map(([key]) => [key, text(data.values[key])])) }));
    if (named.includes("date_of_birth")) setBirth(birthForm(data));
    editing.current = Object.keys(conflict.typed).some((key) => !named.includes(key));   // anything typed left to keep
    setConflict(null); setError("");
  };
  const retry = async (row) => {
    setBusy(true); setError("");
    try {
      const r = await api.post(`/horses/${encodeURIComponent(horseId)}/identity/requests/${encodeURIComponent(row.id)}/notify`);
      if (r?.data?.notification?.state === "notified") toast.success("Sent to the owner");
      else toast.error(NOT_NOTIFIED);
      await load();
    } catch (err) { setError(message(err)); await load(); }
    finally { setBusy(false); }
  };
  // FF-06-R007: tell the person who asked how their request ended, again, reusing the decision.
  const tellAgain = async (row) => {
    setBusy(true); setError("");
    try {
      const r = await api.post(`/horses/${encodeURIComponent(horseId)}/identity/requests/${encodeURIComponent(row.id)}/outcome-notice`);
      if (r?.data?.outcome_notice?.state === "notified") toast.success("Told them how it ended");
      else toast.error("They still couldn't be told.");
      await load();
    } catch (err) { setError(message(err)); await load(); }
    finally { setBusy(false); }
  };
  // Founder answer 18, part A: the profile's manager reminds an owner who can be reached; they don't decide.
  const remind = async (row) => {
    setBusy(true); setError("");
    try {
      await api.post(`/horses/${encodeURIComponent(horseId)}/identity/requests/${encodeURIComponent(row.id)}/remind`);
      toast.success("Reminder sent to the owner"); await load();
    } catch (err) { setError(message(err)); await load(); }
    finally { setBusy(false); }
  };
  const act = async (row, action) => {
    setBusy(true); setError("");
    try {
      await api.post(`/horses/${encodeURIComponent(horseId)}/identity/requests/${encodeURIComponent(row.id)}/${action}`, action === "withdraw" ? undefined : {});
      toast.success(action === "accept" ? "Changed" : action === "decline" ? "Declined" : "Withdrawn");
      editing.current = false; await load(); onChanged?.();
    } catch (err) { setError(message(err)); await load(); }
    finally { setBusy(false); }
  };
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-4" data-testid="horse-identity-edit">
      <div>
        <h2 className="font-display text-2xl">Horse Details</h2>
        {data.acting === "management_for_no_owner"
          ? <p className="text-sm text-equine-inkMuted" data-testid="identity-acting-note">No owner is on file, so the barn can change these until one is set. The horse's history says so.</p>
          : canEdit ? <p className="text-sm text-equine-inkMuted">Your changes save straight away and stay in the horse's history.</p>
            : <p className="text-sm text-equine-inkMuted" data-testid="identity-ask-note">These belong to the horse's owner. Change what's wrong and say why, and it goes to them to accept.</p>}
        {data.decides_for_owner && <p className="text-sm text-equine-inkMuted" data-testid="identity-decides-for-owner">The owner on file can't be reached in EquineSync, so you decide others' requests about this horse until they can.</p>}
      </div>
      {data.requests?.length > 0 && <div className="space-y-2" data-testid="identity-requests">
        <h3 className="font-medium">{canEdit || data.decides_for_owner ? "Waiting for You" : "Waiting for a Decision"}</h3>
        <ul className="space-y-3 text-sm">
          {data.requests.map((row) => (
            <li key={row.id} className="border border-equine-hairline rounded-lg p-3" data-testid={`identity-request-${row.id}`}>
              <p>{row.requester_name || "The barn"} asks to change {row.fields.map((field) => `${field.replace(/_/g, " ")} from ${shown(row.previous?.[field])} to ${shown(row.updates?.[field])}`).join("; ")}.</p>
              <p className="text-equine-inkMuted">{row.reason}</p>
              {decidesFor(row) && <div className="flex gap-2 mt-2">
                <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => act(row, "accept")} data-testid={`identity-accept-${row.id}`}>Accept</button>
                <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => act(row, "decline")} data-testid={`identity-decline-${row.id}`}>Decline</button>
              </div>}
              {row.last_reminded_at && <p className="text-equine-inkMuted" data-testid={`identity-reminded-${row.id}`}>The owner was reminded {fmtDate(row.last_reminded_at)}.</p>}
              {row.can_remind && <button type="button" className="btn-secondary min-h-11 mt-2" disabled={busy} onClick={() => remind(row)} data-testid={`identity-remind-${row.id}`}>Remind the Owner</button>}
              {row.requester_user_id === user?.id && <NotNotified row={row} onRetry={retry} busy={busy} />}
              {!canEdit && row.requester_user_id === user?.id && <button type="button" className="btn-secondary min-h-11 mt-2" disabled={busy} onClick={() => act(row, "withdraw")} data-testid={`identity-withdraw-${row.id}`}>Withdraw</button>}
            </li>
          ))}
        </ul>
      </div>}
      {(data.closed_requests?.length > 0 || canAsk) && <div className="space-y-2" data-testid="identity-change-requests">
        {/* Q68: not "Change Requests", the title of the horse's other request list (OwnerCareLedger.jsx), so this isn't read as its closed half. */}
        <h3 className="font-medium">Closed Detail Requests</h3>
        {data.closed_requests?.length > 0
          ? <ul className="space-y-3">{data.closed_requests.map((row) => <IdentityRequestReceipt key={row.id} row={row}>
            {/* FF-06-R007: apart from the decision, whether the person who asked was told it, for whoever may try again. */}
            {row.can_retry_outcome_notice && <div className="space-y-1" role="status" data-testid={`identity-outcome-not-told-${row.id}`}>
              <p>{row.requester_name || "The person who asked"} {row.outcome_notice?.state === "sending" ? "may not have been told" : "hasn't been told"} how this ended.{" "}
                {OUTCOME_NOT_TOLD[row.outcome_notice?.state === "sending" ? "sending" : row.outcome_notice?.reason] || OUTCOME_NOT_TOLD.delivery_failed}</p>
              <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => tellAgain(row)}
                data-testid={`identity-outcome-retry-${row.id}`}>Tell Them Again</button>
            </div>}
          </IdentityRequestReceipt>)}</ul>
          : <p className="text-sm text-equine-inkMuted">No closed detail requests yet.</p>}
        {canAsk && <a href="/my-requests" className="text-sm underline" data-testid="identity-my-requests-link">All My Requests</a>}
      </div>}
      <form onSubmit={save} onChange={() => { editing.current = true; operation.current = null; }} className="space-y-3">
        <div className="grid sm:grid-cols-2 gap-3">
          {FIELDS.map(([key, label]) => (
            <label key={key} className="block text-sm"><span>{label}</span>
              <input className={input} value={form[key] ?? ""} onChange={(e) => setForm({ ...form, [key]: e.target.value })} data-testid={`identity-${key}`} />
            </label>
          ))}
        </div>
        <fieldset className="space-y-2 text-sm">
          <legend>Date of birth</legend>
          <div className="flex flex-wrap gap-4">
            {[["day", "Full date"], ["year", "Year only"], ["range", "Age range"]].map(([mode, label]) => (
              <label key={mode} className="flex items-center gap-2 min-h-11">
                <input type="radio" name={`birth-${horseId}`} checked={birth.mode === mode} onChange={() => setBirth({ ...birth, mode, value: "" })} data-testid={`identity-birth-${mode}`} />{label}
              </label>
            ))}
          </div>
          {birth.mode === "day" && <input type="date" aria-label="Full date of birth" className={input} value={birth.value} onChange={(e) => setBirth({ ...birth, value: e.target.value })} data-testid="identity-birth-date" />}
          {birth.mode === "year" && <input inputMode="numeric" aria-label="Year of birth" placeholder="2015" className={input} value={birth.value} onChange={(e) => setBirth({ ...birth, value: e.target.value })} data-testid="identity-birth-year-value" />}
          {birth.mode === "range" && <div className="flex items-center gap-2">
            <input inputMode="numeric" aria-label="Youngest age" placeholder="18" className={input} value={birth.low} onChange={(e) => setBirth({ ...birth, low: e.target.value })} data-testid="identity-birth-low" />
            <span>to</span>
            <input inputMode="numeric" aria-label="Oldest age" placeholder="20" className={input} value={birth.high} onChange={(e) => setBirth({ ...birth, high: e.target.value })} data-testid="identity-birth-high" />
            <span>years</span>
          </div>}
        </fieldset>
        {noteNeeded && <label className="block text-sm"><span>{canEdit ? "Why is this changing? This note is kept with the horse's passport." : "Why should the owner make this change?"}</span>
          <textarea required className={input} rows={3} value={note} onChange={(e) => setNote(e.target.value)} data-testid="identity-note" />
        </label>}
        {error && <p role="alert" className="text-sm" data-testid="identity-error">{error}</p>}
        {conflict?.fields.length > 0 && <div className="space-y-2 text-sm" data-testid="identity-conflict">
          <ul className="space-y-2">
            {conflict.fields.map((key) => (
              <li key={key} data-testid={`identity-conflict-${key}`}>
                <div className="font-medium">{LABELS[key] || FIELDS.find(([field]) => field === key)?.[1] || key.replace(/_/g, " ")}</div>
                <div>Now: {shown(conflict.current[key])}</div>
                {key in conflict.typed && <div>Yours: {shown(conflict.typed[key])}</div>}
              </li>
            ))}
          </ul>
          <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={takeTheirs} data-testid="identity-use-theirs">Use Theirs</button>
        </div>}
        <button type="submit" className="btn-secondary min-h-11" disabled={!dirty || busy} data-testid="identity-save">{busy ? "Saving…" : canEdit ? "Save Changes" : "Send to the Owner"}</button>
      </form>
      {data.acting === "owner" && data.notes?.length > 0 && <div data-testid="identity-notes">
        <h3 className="font-medium">Passport Notes</h3>
        <ul className="space-y-2 text-sm">
          {data.notes.map((row) => <li key={row.id}>{fmtDate(row.created_at)}: {row.note}</li>)}
        </ul>
      </div>}
    </section>
  );
}
