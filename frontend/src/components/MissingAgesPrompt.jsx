import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

// Founder C47 readiness: a rider with no age on file is treated as a possible minor, so messages to them go
// through a guardian or are held, and once the rule is on they read only messages that name them. Barn
// management and trainers are asked to record the barn's riders' ages, and a guardian their child's. The list
// 404s (and this shows nothing) until COMMS_FEATURES opens it. A rider record's age is saved through that
// record's own route.
const HIDE_KEY = "missing-ages-prompt-hidden";

function hiddenThisSession() {
  try { return sessionStorage.getItem(HIDE_KEY) === "1"; } catch { return false; }
}

export function AgeRow({ item, onSaved }) {
  const [birthdate, setBirthdate] = useState("");
  const [saving, setSaving] = useState(false);
  const save = async (e) => {
    e.preventDefault();
    if (!birthdate) return;
    setSaving(true);
    try {
      if (item.kind === "rider") await api.put(`/riders/${encodeURIComponent(item.target_id)}/age`, { birthdate });
      else await api.put(`/me/ages-to-record/${encodeURIComponent(item.kind)}/${encodeURIComponent(item.target_id)}`, { birthdate });
      toast.success(`Saved ${item.name}'s date of birth.`);
      onSaved();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Could not save this date of birth");
    } finally {
      setSaving(false);
    }
  };
  const id = `missing-age-${item.kind}-${item.target_id}`;
  return (
    <form onSubmit={save} className="flex flex-wrap items-center gap-2" data-testid={`missing-age-row-${item.target_id}`}>
      <label htmlFor={id} className="flex-1 min-w-[160px] text-equine-ivory">
        {item.name}{item.relation === "rider" && !item.has_guardian ? " · no guardian linked" : ""}
      </label>
      <input id={id} type="date" value={birthdate} onChange={(e) => setBirthdate(e.target.value)} required
        aria-label={`${item.name}'s date of birth`} data-testid={`missing-age-input-${item.target_id}`}
        className="bg-equine-soft border border-equine-graphite/60 rounded-xl px-3 py-2 text-equine-ivory focus:outline-none focus:border-equine-lilac" />
      <button type="submit" disabled={saving || !birthdate} className="btn-primary disabled:opacity-60" data-testid={`missing-age-save-${item.target_id}`}>
        {saving ? "Saving…" : "Save"}
      </button>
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
  const title = mine.length === items.length
    ? (items.length === 1 ? `Add ${items[0].name}'s date of birth` : "Add your riders' dates of birth")
    : `${items.length} rider${items.length === 1 ? " has" : "s have"} no age on file`;
  const hide = () => {
    try { sessionStorage.setItem(HIDE_KEY, "1"); } catch { /* the prompt returns next visit */ }
    setHidden(true);
  };

  return (
    <div className="mx-5 lg:mx-10 mt-4 mb-2">
      <div className="bg-brand-slate border-l-4 border-brand-lilac p-4 text-brand-disabled text-sm tracking-wide rounded-r-md" data-testid="missing-ages-prompt">
        <div className="flex flex-wrap items-start gap-3">
          <div className="flex-1 min-w-[220px]">
            <div className="font-medium text-white mb-0.5">{title}</div>
            <div className="text-equine-platinum/85 text-[13px]">
              Without an age, a rider is treated as under 18: messages go to their guardian, or wait until one is linked.
              Record a date of birth so messages reach them the right way.
            </div>
          </div>
          <button type="button" className="btn-ghost min-h-[44px]" onClick={() => setOpen(o => !o)} aria-expanded={open} data-testid="missing-ages-toggle">
            {open ? "Hide list" : "Record ages"}
          </button>
          <button type="button" className="btn-ghost min-h-[44px]" onClick={hide} data-testid="missing-ages-later">Later</button>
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
