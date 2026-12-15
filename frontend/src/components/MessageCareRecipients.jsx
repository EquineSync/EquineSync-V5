import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../lib/api";

const label = value => String(value || "").replace(/_/g, " ");
// `root` is where the horses and contacts are read from: an owner has their own routes. `horseRequired` drops the
// general message, for a sender who can only write about a horse.
export default function MessageCareRecipients({ form, onChange, requestContext, disabled, onReady, enabled = true, refreshKey = 0, root = "/messages", horseRequired = false }) {
  const [horses, setHorses] = useState([]), [scope, setScope] = useState(null);
  const [horseQuery, setHorseQuery] = useState(""), [truncated, setTruncated] = useState(false);
  const [query, setQuery] = useState(""), [error, setError] = useState("");
  const [loading, setLoading] = useState(false), [retry, setRetry] = useState(0);
  const generation = useRef(0);
  useEffect(() => {
    let live = true;
    if (!enabled) { setHorses([]); setHorseQuery(""); setScope(null); setError(""); return () => { live = false; }; }
    api.get(root === "/messages" ? "/messages/recipient-contexts" : `${root}/horses`, horseQuery ? { ...requestContext, params: { q: horseQuery } } : requestContext).then(({ data }) => {
      if (live) { setHorses(data.horses || []); setTruncated(Boolean(data.truncated)); }
    }).catch(() => { if (live) setError("Care contacts could not be loaded. Your message text remains held."); });
    return () => { live = false; };
  }, [requestContext, retry, horseQuery, enabled, refreshKey, root]);
  useEffect(() => {
    const current = ++generation.current;
    setScope(null); setError("");
    if (!enabled || !form.horse_id) { setLoading(false); return; }
    setLoading(true);
    api.get(`${root}/recipients`, { ...requestContext, params: { horse_id: form.horse_id } }).then(({ data }) => {
      if (current === generation.current) setScope(data);
    }).catch(() => { if (current === generation.current) setError("These care contacts are unavailable. Keep your draft and review the current horse context."); })
      .finally(() => { if (current === generation.current) setLoading(false); });
    return () => { generation.current += 1; };
  }, [form.horse_id, requestContext, retry, enabled, refreshKey, root]);
  const selected = form.selected_recipient_ids || [];
  const contacts = useMemo(() => scope?.contacts || [], [scope]);
  const stale = Boolean(selected.length && scope && form.recipient_context_version !== scope.context_version);
  const missing = selected.filter(id => !contacts.some(contact => contact.user_id === id));
  const ready = !enabled ? false : !form.horse_id ? !selected.length && !horseRequired : Boolean(scope && selected.length && !stale && !missing.length && !loading && !error);
  useEffect(() => { onReady(ready); }, [onReady, ready]);
  const filtered = useMemo(() => contacts.filter(contact => [contact.name, contact.role, contact.relation, scope?.horse?.name].join(" ").toLowerCase().includes(query.trim().toLowerCase())), [contacts, query, scope]);
  // FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): "ask each person to acknowledge" is for the people chosen,
  // offered only when the server says this reader may ask. A tick never outlives them, or a capability that has gone.
  const mayAsk = scope?.can_require_acknowledgment === true;
  const asking = form.acknowledgment_required === true;
  // Cleared by leaving the field out (undefined, which no draft or send carries), never by writing false: a backend below
  // d163aa29 refuses a draft carrying the field at all, and the send waits on that draft (the lead, #1701 comment
  // 7667143793). So the form carries it only while the box, offered, is ticked. Any other value is removed, a false a
  // draft saved before this change holds included (#1992 comment 7697677758): false says nothing an absent field
  // doesn't, a tick needs a horse, and once the contacts are read, the box offered. While they load a tick is kept, as
  // nothing can be sent before they are read.
  const ack = form.acknowledgment_required;
  const offered = mayAsk && selected.length > 0;
  useEffect(() => {
    if (ack !== undefined && (ack !== true || !form.horse_id || (scope && !offered))) onChange({ acknowledgment_required: undefined });
  }, [ack, form.horse_id, scope, offered, onChange]);
  const choose = next => onChange({ selected_recipient_ids: next, recipient_context_version: scope?.context_version || null, ...(next.length ? {} : { acknowledgment_required: undefined }) });
  const toggle = id => choose(selected.includes(id) ? selected.filter(value => value !== id) : [...selected, id]);
  const guardians = [...new Map(selected.flatMap(id => contacts.find(contact => contact.user_id === id)?.required_guardians || []).map(person => [person.user_id, person])).values()];
  if (!enabled) return <p>Care contacts are held until this private draft context is ready.</p>;
  return <div className="space-y-2" data-testid="message-care-recipients">
    <label className="block text-[12px]">Find a current horse
      <input aria-label="Find a current horse" value={horseQuery} disabled={disabled} onChange={event => setHorseQuery(event.target.value)} className="w-full mt-1 rounded border p-2 min-h-[44px] text-equine-ink bg-white" />
    </label>
    {truncated && <p className="text-[11px]">More current horses match. Refine the horse name to find its care contacts.</p>}
    <label className="block text-[12px]">{horseRequired ? "Horse" : "Horse care contacts (optional)"}
      <select aria-label="Horse care context" value={form.horse_id || ""} disabled={disabled} className="w-full mt-1 rounded border p-2 min-h-[44px] text-equine-ink bg-white"
        onChange={event => { setQuery(""); onChange({ horse_id: event.target.value || null, selected_recipient_ids: [], recipient_context_version: null, acknowledgment_required: undefined }); }}>
        <option value="">{horseRequired ? "Choose a horse" : "General message"}</option>
        {form.horse_id && !horses.some(horse => horse.id === form.horse_id) && <option value={form.horse_id}>Previously selected horse — review access</option>}
        {horses.map(horse => <option key={horse.id} value={horse.id}>{horse.name}</option>)}
      </select>
    </label>
    {form.horse_id && <>
      <button type="button" disabled={disabled || loading} className="text-[12px] underline min-h-[44px]" onClick={() => setRetry(value => value + 1)}>Refresh care contacts</button>
      <label className="block text-[12px]">Search current name, role or horse
        <input aria-label="Search care contacts" value={query} disabled={disabled || !scope} onChange={event => setQuery(event.target.value)} className="w-full mt-1 rounded border p-2 min-h-[44px] text-equine-ink bg-white" />
      </label>
      {loading && <p role="status">Checking current care contacts…</p>}
      {scope && <div className="space-y-1" aria-label="Eligible care contacts">
        {filtered.map(contact => <label key={contact.user_id} className="flex items-center gap-2 min-h-[44px] text-[12px]">
          <input type="checkbox" checked={selected.includes(contact.user_id)} disabled={disabled} onChange={() => toggle(contact.user_id)} /> {contact.name} · {label(contact.role)} · {scope.horse.name}
          {contact.through_guardian
            ? <span data-testid={`care-contact-through-guardian-${contact.user_id}`}> · you message their guardian: {(contact.required_guardians || []).map(person => person.name).join(", ")}</span>
            : contact.routing_rule === "guardian_only" && <span> · parent/guardian receives this message</span>}
        </label>)}
        {!filtered.length && <p>No matching eligible care contacts. Try another search or horse context.</p>}
      </div>}
      {selected.length > 0 && <div aria-label="Selected care recipients" className="text-[12px] space-y-1">
        {selected.map(id => <div key={id}>{contacts.find(contact => contact.user_id === id)?.name || "Previously selected contact unavailable"}
          <button type="button" disabled={disabled} className="ml-2 underline min-h-[44px]" onClick={() => choose(selected.filter(value => value !== id))}>Remove</button>
        </div>)}
        {guardians.map(person => <div key={person.user_id}>Required guardian: {person.name} · {label(person.role)}</div>)}
      </div>}
      {mayAsk && selected.length > 0 && <label className="flex items-center gap-2 min-h-[44px] text-[12px]">
        <input type="checkbox" checked={asking} disabled={disabled} onChange={event => onChange({ acknowledgment_required: event.target.checked || undefined })} />
        Ask each person to acknowledge it
      </label>}
      {stale && <p role="status">Care contacts changed or this draft needs a fresh review. Confirm the visible recipients before sending.
        <button type="button" disabled={disabled || missing.length > 0} className="ml-2 underline min-h-[44px]" onClick={() => onChange({ recipient_context_version: scope.context_version })}>Confirm current recipients</button>
      </p>}
    </>}
    {error && <p role="alert">{error} <button type="button" disabled={disabled} className="underline" onClick={() => setRetry(value => value + 1)}>Retry care contacts</button></p>}
    <p className="text-[11px]">Only current care relationships are offered. Selecting or restoring contacts does not send a message.</p>
  </div>;
}
