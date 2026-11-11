import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

// Founder C47 readiness: a rider with no age on file is treated as a possible minor, so messages to them go
// through a guardian or are held, and once the rule is on they read only messages that name them. Barn
// management and trainers are asked to record the barn's riders' ages, and a guardian their child's. The list
// 404s (and this shows nothing) until COMMS_FEATURES opens it. A rider record's age is saved through that
// record's own route.
//
// Founder item 14 (9 Nov 2026), with IDENTITY_FEATURES=under_13_guardian_profiles: a profile with no login of its
// own may be recorded as "under 13" with no date (the list marks it can_record_under_13), and a child recorded that
// way is listed to their guardian with under_13_without_date, so the date can be added once.
const HIDE_KEY = "missing-ages-prompt-hidden";

function hiddenThisSession() {
  try { return sessionStorage.getItem(HIDE_KEY) === "1"; } catch { return false; }
}

export function AgeRow({ item, onSaved }) {
  const [birthdate, setBirthdate] = useState("");
  const [busy, setBusy] = useState(null);                 // "save" or "under13" while a request is in flight
  const recordUnder13 = async () => {
    setBusy("under13");
    try {
      await api.put(`/me/ages-to-record/${encodeURIComponent(item.kind)}/${encodeURIComponent(item.target_id)}/under-13`);
      toast.success(`Recorded ${item.name} as under 13.`);
      onSaved();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Could not record this rider as under 13");
      const status = err?.response?.status;
      if (status >= 400 && status < 500) onSaved();        // the list may be stale (a login linked, or recorded meanwhile)
    } finally {
      setBusy(null);
    }
  };
  const save = async (e) => {
    e.preventDefault();
    if (!birthdate) return;
    setBusy("save");
    try {
      if (item.kind === "rider") await api.put(`/riders/${encodeURIComponent(item.target_id)}/age`, { birthdate });
      else await api.put(`/me/ages-to-record/${encodeURIComponent(item.kind)}/${encodeURIComponent(item.target_id)}`, { birthdate });
      toast.success(`Saved ${item.name}'s date of birth.`);
      onSaved();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Could not save this date of birth");
    } finally {
      setBusy(null);
    }
  };
  const id = `missing-age-${item.kind}-${item.target_id}`;
  const note = [
    item.relation === "rider" && !item.has_guardian ? "no guardian linked" : "",
    item.under_13_without_date ? "recorded as under 13; add a date of birth so their age stays current" : "",
  ].filter(Boolean).map(text => ` · ${text}`).join("");
  return (
    <form onSubmit={save} className="flex flex-wrap items-center gap-2" data-testid={`missing-age-row-${item.target_id}`}>
      <span className="flex-1 min-w-[160px] text-equine-ivory">
        <label htmlFor={id}>{item.name}</label>
        {note && <span id={`${id}-note`}>{note}</span>}
      </span>
      <input id={id} type="date" value={birthdate} onChange={(e) => setBirthdate(e.target.value)} required
        aria-label={`${item.name}'s date of birth`} aria-describedby={note ? `${id}-note` : undefined}
        data-testid={`missing-age-input-${item.target_id}`}
        className="bg-equine-soft border border-equine-graphite/60 rounded-xl px-3 py-2 text-equine-ivory focus:outline-none focus:border-equine-lilac" />
      <button type="submit" disabled={Boolean(busy) || !birthdate} className="btn-primary disabled:opacity-60" data-testid={`missing-age-save-${item.target_id}`}>
        {busy === "save" ? "Saving…" : "Save"}
      </button>
      {item.can_record_under_13 && (
        // A typed date is the more exact record, so the band is offered only while the date field is empty.
        <button type="button" onClick={recordUnder13} disabled={Boolean(busy) || Boolean(birthdate)} className="btn-secondary disabled:opacity-60"
          aria-label={`Record ${item.name} as under 13 without a date of birth`} data-testid={`missing-age-under13-${item.target_id}`}>
          {busy === "under13" ? "Saving…" : "Under 13"}
        </button>
      )}
    </form>
  );
}

export default function MissingAgesPrompt() {
  const { user } = useAuth();
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(false);
  const [hidden, setHidden] = useState(hiddenThisSession);
  const load = useCallback(() => api.get("/me/ages-to-record")
    .then(r => setItems(r.data?.items || [])).catch(() => setItems([])), []);
  useEffect(() => { if (user?.id && !user?.needs_birthdate) load(); }, [user?.id, user?.needs_birthdate, load]);
  if (hidden || !items.length) return null;

  const mine = items.filter(i => i.relation === "guardian");
  // Children recorded as "under 13" without a date already have an age: they only lack the date (founder item 14).
  const allBandOnly = items.every(i => i.under_13_without_date);
  const title = mine.length === items.length
    ? (items.length === 1 ? `Add ${items[0].name}'s date of birth` : "Add your riders' dates of birth")
    : `${items.length} rider${items.length === 1 ? " has" : "s have"} no age on file`;
  const hide = () => {
    try { sessionStorage.setItem(HIDE_KEY, "1"); } catch { /* the prompt returns next visit */ }
    setHidden(true);
  };

  return (
    <div className="mx-5 lg:mx-10 mt-4 mb-2">
      <div className="equine-card p-4 text-sm" data-testid="missing-ages-prompt">
        <div className="flex flex-wrap items-start gap-3">
          <div className="flex-1 min-w-[220px]">
            <div className="font-medium text-equine-ink mb-0.5">{title}</div>
            <div className="text-equine-ink text-[13px]">
              {allBandOnly
                ? "Messages about them already go to you. A date of birth lets EquineSync tell when they turn 13."
                : <>Without an age, a rider is treated as under 18: messages go to their guardian, or wait until one is linked.
                  {" "}Record a date of birth so messages reach them the right way.</>}
            </div>
          </div>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setOpen(o => !o)} aria-expanded={open} data-testid="missing-ages-toggle">
            {open ? "Hide list" : "Record ages"}
          </button>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={hide} data-testid="missing-ages-later">Later</button>
        </div>
        {open && (
          <div className="mt-3 space-y-2 max-h-72 overflow-y-auto" data-testid="missing-ages-list">
            {items.map(item => <AgeRow key={`${item.kind}:${item.target_id}`} item={item} onSaved={load} />)}
          </div>
        )}
      </div>
    </div>
  );
}
