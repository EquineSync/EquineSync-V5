import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { api, fmtDate, fmtDateTime } from "../lib/api";
import { withMergedHorses } from "../lib/ownerNeeded";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { useAuth } from "../context/AuthContext";

// FF-10 grouped provider visits, organised by the barn (core/care_group_visits.py). Management gathers a roster,
// opens sign-up, sends the checked horses to the provider as one visit request and reads the visit's preparation;
// the horse's owner side signs its own horse up. The server decides every permission and every state shown here
// (who may act, which horses the provider can see, what was sent); this page only shows what it says.

export const MANAGEMENT_ROLES = ["admin", "barn_owner", "barn_manager"];
const HOME = "/care/group-visits";
const OWNER_HOME = "/owner/group-visits";
const CATEGORIES = { vet: "Vet", farrier: "Farrier", body_worker: "Bodywork", rehab: "Rehab", other: "Other" };
const STATUS = { draft: "Taking sign-ups", sent: "Sent to the provider", cancelled: "Cancelled" };
const REQUEST_STATUS = { open: "Waiting for the provider", accepted: "Planned by the provider",
  declined: "Declined by the provider", withdrawn: "Withdrawn", expired: "Past its reply date" };

const button = "min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/20 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-inkMuted/10 px-4 py-2 rounded disabled:opacity-40";
const input = "w-full rounded bg-equine-black/40 border border-equine-inkMuted/20 p-2 text-sm text-equine-inkMuted";
const card = "rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4";

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

// One id per intended create, so a create sent again after a lost response is the same group visit.
const requestId = () => `cgv-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

// A datetime-local value is the reader's own clock; the server takes a time with an offset.
const toInstant = (local) => (local ? new Date(local).toISOString() : null);
const localIn = (days) => {
  const d = new Date(Date.now() + days * 86400000);
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
};

// A stored instant as a datetime-local value on the reader's own clock (the inverse of toInstant).
const fromInstant = (iso) => {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return "";
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
};
const timingForm = (timing) => ({ mode: timing?.mode || "day", day: timing?.day || "",
  window_start: fromInstant(timing?.window_start), window_end: fromInstant(timing?.window_end), at: fromInstant(timing?.at) });
// Providers' timing shapes (provider_visits.normalize_timing): a day, a window or an exact time.
const timingBody = (form) => (form.mode === "day" ? { mode: "day", day: form.day }
  : form.mode === "window" ? { mode: "window", window_start: toInstant(form.window_start), window_end: toInstant(form.window_end) }
    : { mode: "exact", at: toInstant(form.at) });

// The fields management sets on a group visit, as the form holds them and as the server takes them.
const detailsForm = (g) => ({ provider_user_id: g?.provider_user_id || "", category: g?.category || "vet",
  service: g?.service || "", location: g?.location || "", signup_deadline: fromInstant(g?.signup_deadline),
  note: g?.note || "", ...timingForm(g?.timing) });
const detailsBody = (form) => ({ provider_user_id: form.provider_user_id, category: form.category,
  service: form.service.trim(), timing: timingBody(form), location: form.location.trim() || null,
  signup_deadline: toInstant(form.signup_deadline), note: form.note.trim() || null });
// Only what differs from the visit as read, compared as the form shows both (instants on the reader's clock).
const changedDetails = (form, from) => {
  const before = detailsBody(detailsForm(from));
  return Object.fromEntries(Object.entries(detailsBody(form)).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(before[k])));
};
const sameDetails = (a, b) => !Object.keys(changedDetails(detailsForm(a), b)).length;
// What the provider receives (care_group_visits.SENT_FIELDS): a change to any of these waits for the next send.
const SENT_FIELDS = ["provider_user_id", "category", "service", "timing", "note"];

export function timingText(timing) {
  if (!timing) return "—";
  if (timing.mode === "day") return `${fmtDate(timing.day)} (any time that day)`;
  if (timing.mode === "window") return `${fmtDateTime(timing.window_start)} to ${fmtDateTime(timing.window_end)}`;
  return fmtDateTime(timing.at);
}

function Unavailable() {
  return (
    <div className="max-w-2xl mx-auto px-4 py-10" data-testid="group-visits-unavailable">
      <p className="text-equine-inkMuted">Professional visits are not available here.</p>
    </div>
  );
}

function Header({ eyebrow, title }) {
  return (
    <header className="space-y-2">
      <div className="label-eyebrow">{eyebrow}</div>
      <h1 className="text-3xl sm:text-4xl font-serif text-equine-inkMuted"><FeatureHomeTitle>{title}</FeatureHomeTitle></h1>
    </header>
  );
}

function useLoad(url) {
  const [state, setState] = useState({ loading: true, data: null, error: null, off: false });
  const load = useCallback(() => {
    let live = true;
    api.get(url)
      .then((r) => live && setState({ loading: false, data: r.data, error: null, off: false }))
      .catch((e) => live && setState({ loading: false, data: null, off: e?.response?.status === 404 && url.endsWith("group-visits"),
        error: errorText(e, "Could not load this group visit.") }));
    return () => { live = false; };
  }, [url]);
  useEffect(() => load(), [load]);
  return [state, load];
}

// The "When" inputs, shared by the create form and the reschedule form; prefix keeps each form's test ids its own.
function TimingFields({ form, set, prefix }) {
  return (
    <>
      <label className="grid gap-1 text-sm text-equine-inkMuted">When
        <select className={input} value={form.mode} onChange={set("mode")} data-testid={`${prefix}-mode`}>
          <option value="day">A day</option><option value="window">A window</option><option value="exact">An exact time</option>
        </select>
      </label>
      {form.mode === "day" ? <input type="date" className={input} value={form.day} onChange={set("day")} required
        aria-label="Day" data-testid={`${prefix}-day`} /> : null}
      {form.mode === "window" ? (
        <div className="grid sm:grid-cols-2 gap-2">
          <input type="datetime-local" className={input} value={form.window_start} onChange={set("window_start")} required aria-label="From" />
          <input type="datetime-local" className={input} value={form.window_end} onChange={set("window_end")} required aria-label="To" />
        </div>
      ) : null}
      {form.mode === "exact" ? <input type="datetime-local" className={input} value={form.at} onChange={set("at")} required aria-label="At" /> : null}
    </>
  );
}

function useProviders() {
  const [state, setState] = useState({ items: [], loading: true, failed: false });
  useEffect(() => {
    let live = true;
    api.get(`${HOME}/providers`)
      .then((r) => live && setState({ items: r.data?.items || [], loading: false, failed: false }))
      .catch(() => live && setState({ items: [], loading: false, failed: true }));
    return () => { live = false; };
  }, []);
  return state;
}

// Every field of a group visit, shared by the create form and the change form. A provider already on the visit stays
// a choice when the directory no longer lists them, so opening the form never drops them.
function DetailFields({ form, set, prefix, providers, current }) {
  const kept = current && !providers.items.some((p) => p.provider_user_id === current);
  return (
    <>
      <label className="grid gap-1 text-sm text-equine-inkMuted">Provider
        <select className={input} value={form.provider_user_id} onChange={set("provider_user_id")} required
          data-testid={`${prefix}-provider`}>
          <option value="">Choose a provider</option>
          {kept ? <option value={current}>{providers.loading || providers.failed ? "The provider on this visit" : "The provider on this visit (not in the directory)"}</option> : null}
          {providers.items.map((p) => <option key={p.provider_user_id} value={p.provider_user_id}>{p.name}</option>)}
        </select>
      </label>
      {providers.failed ? (
        <p role="alert" className="text-sm text-equine-inkMuted">Could not load the barn's providers. Reload to try again.</p>
      ) : !providers.loading && !providers.items.length ? (
        <p className="text-sm text-equine-inkMuted">Only providers in the barn's directory who have an account can be chosen.</p>
      ) : null}
      <label className="grid gap-1 text-sm text-equine-inkMuted">Kind of visit
        <select className={input} value={form.category} onChange={set("category")} data-testid={`${prefix}-category`}>
          {Object.entries(CATEGORIES).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
        </select>
      </label>
      <label className="grid gap-1 text-sm text-equine-inkMuted">Service
        <input className={input} value={form.service} onChange={set("service")} required maxLength={200}
          data-testid={`${prefix}-service`} />
      </label>
      <TimingFields form={form} set={set} prefix={prefix} />
      <label className="grid gap-1 text-sm text-equine-inkMuted">Where at the barn (optional)
        <input className={input} value={form.location} onChange={set("location")} maxLength={200} data-testid={`${prefix}-location`} />
      </label>
      <label className="grid gap-1 text-sm text-equine-inkMuted">Sign-up closes (optional)
        <input type="datetime-local" className={input} value={form.signup_deadline} onChange={set("signup_deadline")}
          data-testid={`${prefix}-deadline`} />
      </label>
      <label className="grid gap-1 text-sm text-equine-inkMuted">Note for the provider (optional)
        <textarea className={input} value={form.note} onChange={set("note")} maxLength={2000} rows={2} data-testid={`${prefix}-note`} />
      </label>
    </>
  );
}

// ---------------------------------------------------------------- the list (management and owner side)

function CreateForm({ onMade }) {
  const providers = useProviders();
  const [form, setForm] = useState(() => detailsForm(null));
  const [rid] = useState(requestId);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const submit = async (e) => {
    e.preventDefault();
    setSaving(true); setError(null);
    try {
      const r = await api.post(HOME, { request_id: rid, ...detailsBody(form) });
      onMade(r.data.group_visit);
    } catch (err) {
      setError(errorText(err, "Could not create the group visit."));
    } finally {
      setSaving(false);
    }
  };
  return (
    <form onSubmit={submit} className={`${card} grid gap-3`} data-testid="group-visit-create">
      <h2 className="font-serif text-xl text-equine-inkMuted">New Group Visit</h2>
      <DetailFields form={form} set={set} prefix="group-visit" providers={providers} />
      {error ? <p role="alert" className="text-equine-inkMuted">{error}</p> : null}
      <div><button type="submit" className={button} disabled={saving} data-testid="group-visit-create-submit">Create</button></div>
    </form>
  );
}

export function GroupVisitsList() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const management = MANAGEMENT_ROLES.includes(user?.role);
  const [state] = useLoad(HOME);
  const [creating, setCreating] = useState(false);
  if (state.off) return <Unavailable />;
  const items = state.data?.items || [];
  const open = (gid) => navigate(management ? `${HOME}/${gid}` : `${OWNER_HOME}/${gid}`);
  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="group-visits-page">
      <Header eyebrow={management ? "Care" : "My Horses"} title="Professional Visits" />
      <p className="text-equine-inkMuted text-sm">
        {management
          ? "Gather horses for one provider visit, open sign-up for their owners, and send the checked horses to the provider as one request."
          : "Visits the barn is gathering horses for. Sign your horse up while sign-up is open; the barn sends the visit to the provider."}
      </p>
      {management ? (
        creating ? <CreateForm onMade={(g) => navigate(`${HOME}/${g.id}`)} />
          : <button type="button" className={button} onClick={() => setCreating(true)} data-testid="group-visit-new">New Group Visit</button>
      ) : null}
      {state.loading ? <p className="text-equine-inkMuted">Loading…</p> : null}
      {state.error && !state.loading ? <p role="alert" className="text-equine-inkMuted">{state.error}</p> : null}
      {!state.loading && !state.error && !items.length ? (
        <p className="text-equine-inkMuted" data-testid="group-visits-empty">No group visits yet.</p>
      ) : null}
      <ul className="grid gap-3">
        {items.map((g) => (
          <li key={g.id}>
            <button type="button" onClick={() => open(g.id)} className={`${card} w-full text-left hover:bg-equine-inkMuted/5`}
              data-testid={`group-visit-row-${g.id}`}>
              <div className="text-equine-inkMuted font-serif text-lg">{g.service}</div>
              <div className="text-sm text-equine-inkMuted mt-1">
                {CATEGORIES[g.category] || g.category} · {timingText(g.timing)} · {STATUS[g.status] || g.status}
                {management ? ` · ${(g.roster || []).filter((r) => r.checked).length} horses checked` : ""}
              </div>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

// ---------------------------------------------------------------- management: one group visit

function PrepPanel({ gid }) {
  const [state, setState] = useState(null);
  const [error, setError] = useState(null);
  const load = () => api.get(`${HOME}/${gid}/prep`).then((r) => setState(r.data))
    .catch((e) => setError(errorText(e, "Could not load the preparation.")));
  if (error) return <p role="alert" className="text-equine-inkMuted">{error}</p>;
  if (!state) return <button type="button" className={button} onClick={load} data-testid="group-visit-prep-load">Show Preparation</button>;
  if (!state.prep_available) return <p className="text-equine-inkMuted" data-testid="group-visit-prep-off">Visit preparation lists are not switched on here.</p>;
  return (
    <div className="grid gap-3" data-testid="group-visit-prep">
      <p className="text-sm text-equine-inkMuted">The provider's preparation lists for {fmtDate(state.day)}. Read only: the provider and the people they assigned record on them.</p>
      {state.horses.map((h) => (
        <div key={h.horse_id} className={card} data-testid={`group-visit-prep-${h.horse_id}`}>
          <div className="font-serif text-equine-inkMuted">{h.horse_name || h.horse_id}</div>
          {h.missing.map((m, i) => (
            <p key={i} className="text-sm text-equine-inkMuted" data-testid="group-visit-prep-missing">
              {m.kind === "no_list" ? "No preparation list from the provider for this day."
                : m.kind === "task_unassigned" ? `Nobody is assigned: ${m.label}` : `Not recorded yet: ${m.label}`}
            </p>
          ))}
          {h.lists.map((l) => (
            <ul key={l.id} className="mt-2 text-sm text-equine-inkMuted grid gap-1">
              {l.tasks.map((t) => <li key={t.key}>{t.label}: {t.outcome ? t.outcome.replace("_", " ") : "open"}</li>)}
              {l.readiness.map((r) => <li key={r.key}>{r.label}: {r.answer || "not answered"}</li>)}
              {l.reminders.map((r) => <li key={r.key}>{r.label}</li>)}
            </ul>
          ))}
        </div>
      ))}
    </div>
  );
}

function RosterRow({ row, horseName, closed, busy, onSet, onRemove }) {
  const [need, setNeed] = useState(row.need || "");
  const [editing, setEditing] = useState(false);
  useEffect(() => { if (!editing) setNeed(row.need || ""); }, [row.need, editing]);
  const saveNeed = async () => {
    if (await onSet({ need: need || null })) setEditing(false);   // a failed save keeps what was typed
  };
  const unreviewed = row.late && !row.review;
  return (
    <li className={`${card} grid gap-2`} data-testid={`group-visit-horse-${row.horse_id}`}>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-equine-inkMuted">
          <input type="checkbox" checked={Boolean(row.checked)} disabled={closed || busy}
            onChange={(e) => onSet({ checked: e.target.checked })} data-testid={`group-visit-check-${row.horse_id}`} />
          {horseName}
        </label>
        {row.late ? (
          <span className="text-sm text-equine-inkMuted" data-testid={`group-visit-late-${row.horse_id}`}>
            {row.review ? `Late sign-up, ${row.review}` : "Late sign-up: include or decline it before sending"}
          </span>
        ) : null}
        {unreviewed && !closed ? (
          <button type="button" className={button} disabled={busy} onClick={() => onSet({ checked: false })}
            data-testid={`group-visit-decline-${row.horse_id}`}>Decline</button>
        ) : null}
        {row.provider_access === false ? (
          <span className="text-sm text-equine-inkMuted" data-testid={`group-visit-noaccess-${row.horse_id}`}>
            The provider has no access to this horse, so it is not sent.
          </span>
        ) : null}
        {row.on_request ? <span className="text-sm text-equine-inkMuted">On the request as sent</span> : null}
      </div>
      <div className="flex flex-wrap gap-2 items-center">
        <input className={`${input} sm:max-w-sm`} value={need} disabled={closed}
          onChange={(e) => { setNeed(e.target.value); setEditing(e.target.value !== (row.need || "")); }}
          placeholder="What this horse needs" aria-label={`What ${horseName} needs`} maxLength={500} />
        {!closed && need !== (row.need || "") ? (
          <button type="button" className={button} disabled={busy} onClick={saveNeed}>Save Need</button>
        ) : null}
        {!closed ? <button type="button" className={button} disabled={busy} onClick={onRemove}>Remove</button> : null}
      </div>
    </li>
  );
}

// FF-10-R006: management changes the group visit: its day or time, provider, kind, service, place, sign-up deadline or
// note. It is saved against the version this page read (a change made meanwhile is refused, not overwritten) and kept
// on the group visit with its before and after. Only before the provider plans the visit: from then on every change is
// the provider's (care_group_visits._changeable).
function ChangeForm({ from, providers, busy, onSave, onClose }) {
  const [form, setForm] = useState(() => detailsForm(from));
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const submit = async (e) => {
    e.preventDefault();
    // Saved: the form closes. Refused because the visit changed meanwhile: it closes too, so it is never saved again
    // over details this page has not shown; opening it again starts from the ones just read. Any other refusal keeps
    // what was chosen, to be corrected.
    const outcome = await onSave(changedDetails(form, from));
    if (outcome === true || outcome === "changed") onClose();
  };
  return (
    <form onSubmit={submit} className={`${card} grid gap-3`} data-testid="group-visit-reschedule" aria-label="Change Visit">
      <DetailFields form={form} set={set} prefix="group-visit-reschedule" providers={providers} current={from.provider_user_id} />
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={button} disabled={busy} data-testid="group-visit-reschedule-save">Save Changes</button>
        <button type="button" className={button} onClick={onClose}>Keep as Is</button>
      </div>
    </form>
  );
}

// One page per group visit: moving to another group (a notice link) starts it afresh, never with this one's state.
export function GroupVisitDetail() {
  const { gid } = useParams();
  return <GroupVisitPage key={gid} gid={gid} />;
}

function GroupVisitPage({ gid }) {
  const [state, reload] = useLoad(`${HOME}/${gid}`);
  const [busy, setBusy] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [horses, setHorses] = useState([]);
  const [message, setMessage] = useState(null);
  const [error, setError] = useState(null);
  const [respondBy, setRespondBy] = useState(() => localIn(3));
  const [reason, setReason] = useState("");
  const [adding, setAdding] = useState("");
  // The change being made: the version and details the form opened on. A save is checked against that version, never a
  // later one, so it can't replace details the form has not shown.
  const [changing, setChanging] = useState(null);
  const [changedNote, setChangedNote] = useState(null);   // its own line: never replaces another action's result
  const providers = useProviders();
  useEffect(() => {
    api.get("/horses", withMergedHorses()).then((r) => setHorses(Array.isArray(r.data) ? r.data : r.data?.items || [])).catch(() => setHorses([]));
  }, []);
  const names = useMemo(() => Object.fromEntries(horses.map((h) => [h.id, h.name])), [horses]);
  const act = async (fn, done) => {
    if (busy) return false;   // one action at a time: a second click never sends twice
    setBusy(true); setError(null); setMessage(null);
    let ok = false;
    try {
      const r = await fn();
      if (done) setMessage(done(r.data));
      ok = true;
    } catch (e) {
      setError(errorText(e, "That did not go through. Reload and try again."));
    } finally {
      setBusy(false);
      reload();
    }
    return ok;
  };
  const g = state.data;
  // A reload while the form is open (after this page's own roster change, say) brings a newer version. The same
  // details as the form started from: the change is checked against the newer version. Different ones: the form closes,
  // and opening it again starts from those.
  useEffect(() => {
    if (!changing || !g || g.version === changing.version) return;
    if (sameDetails(g, changing.from)) setChanging((c) => c && { ...c, version: g.version });
    else {
      setChanging(null);
      setChangedNote("The visit is no longer as it was when the form opened. Open the form again to start from what it says now.");
    }
  }, [g, changing]);
  if (state.loading) return <p className="max-w-4xl mx-auto px-4 py-8 text-equine-inkMuted">Loading…</p>;
  if (!g) return <p role="alert" className="max-w-4xl mx-auto px-4 py-8 text-equine-inkMuted">{state.error}</p>;
  const providerName = providers.items.find((p) => p.provider_user_id === g.provider_user_id)?.name;
  const planned = Boolean(g.request?.visit_id);
  const closed = g.status === "cancelled" || planned;
  const onRoster = new Set((g.roster || []).map((r) => r.horse_id));
  const setRow = (hid, body) => act(() => api.put(`${HOME}/${gid}/roster/${hid}`, body));
  // A change while the request is open reaches the provider only when it is sent again (the server marks it).
  // Answers true when saved, "changed" when refused because the visit changed since this page read it, else false.
  const saveChange = async (fields) => {
    if (!Object.keys(fields).length) {
      setError(null); setMessage("Nothing was changed.");
      return true;
    }
    const asked = g.request?.status === "open";
    let changedMeanwhile = false;
    const saved = await act(async () => {
      try {
        return await api.patch(`${HOME}/${gid}`, { ...fields, expected_version: changing.version });
      } catch (e) {
        changedMeanwhile = e?.response?.data?.detail?.code === "group_visit_changed";
        throw e;
      }
    }, (d) => {
      if (!d.changed) return "Nothing was changed.";
      if (!d.group_visit?.resend_needed || !SENT_FIELDS.some((f) => f in fields)) return "Saved.";
      if (!("provider_user_id" in fields)) return "Saved. The provider gets the change when you send it again.";
      return asked ? "Saved. The provider you asked before still has the request. Send again to withdraw it and ask the new provider."
        : "Saved. Send again to ask the new provider.";
    });
    if (changedMeanwhile) setError("The visit was changed meanwhile. The page now shows its latest details; make your change again.");
    return saved || (changedMeanwhile ? "changed" : false);
  };
  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="group-visit-page">
      <Link to={HOME} className="text-equine-deepIce text-sm">All group visits</Link>
      <Header eyebrow={`${CATEGORIES[g.category] || g.category} Visit`} title={g.service} />
      <div className={`${card} grid gap-1 text-sm text-equine-inkMuted`}>
        {providerName ? <div data-testid="group-visit-provider-name">Provider: {providerName}</div> : null}
        <div>When: {timingText(g.visit?.timing || g.timing)}</div>
        {g.location ? <div>Where: {g.location}</div> : null}
        {g.note ? <div className="whitespace-pre-wrap break-words" data-testid="group-visit-note">Note for the provider: {g.note}</div> : null}
        <div>Sign-up: {g.signup_deadline ? `closes ${fmtDateTime(g.signup_deadline)}` : "no deadline"}{g.signup_opened_at ? " (owners told)" : ""}</div>
        <div data-testid="group-visit-status">{STATUS[g.status] || g.status}{g.request ? ` · ${REQUEST_STATUS[g.request.status] || g.request.status}` : ""}</div>
      </div>
      {!closed ? (
        changing ? <ChangeForm from={changing.from} providers={providers} busy={busy} onSave={saveChange} onClose={() => setChanging(null)} />
          : <div><button type="button" className={button} disabled={busy} onClick={() => { setChangedNote(null); setChanging({ version: g.version, from: g }); }}
            data-testid="group-visit-reschedule-open">Change Visit</button></div>
      ) : null}
      {changedNote ? <p role="status" className="text-equine-inkMuted" data-testid="group-visit-moved-note">{changedNote}</p> : null}
      {/* Planned by the provider and not cancelled since: from here every change is theirs (Providers refuses a move once
          the visit is cancelled or has a result recorded, so nothing here says a change is still possible). */}
      {planned && g.status !== "cancelled" && ["planned", "missed"].includes(g.visit?.state) ? (
        <p className="text-equine-inkMuted" data-testid="group-visit-move-provider">The provider has planned this visit. Any change to it is now the provider&apos;s to make.</p>
      ) : planned && g.status !== "cancelled" && ["unresolved", "completed"].includes(g.visit?.state) ? (
        <p className="text-equine-inkMuted" data-testid="group-visit-move-provider">The provider has recorded results for this visit.</p>
      ) : null}
      {g.resend_needed ? <p className="text-equine-inkMuted" data-testid="group-visit-resend">Changes since it was sent wait for you to send it again.</p> : null}
      {g.held_changes_not_sent ? <p className="text-equine-inkMuted" data-testid="group-visit-held">The provider planned the visit before your later changes were sent; those changes did not reach them.</p> : null}
      {(g.unsettled_sends || []).length ? (
        <p className="text-equine-inkMuted" data-testid="group-visit-unsettled">
          A send could not be confirmed. Check with the provider whether they received a request for this visit.
        </p>
      ) : null}
      {message ? <p role="status" className="text-equine-inkMuted">{message}</p> : null}
      {error ? <p role="alert" className="text-equine-inkMuted">{error}</p> : null}

      <section className="space-y-3">
        <h2 className="font-serif text-xl text-equine-inkMuted">Horses</h2>
        {!(g.roster || []).length ? <p className="text-equine-inkMuted">No horses yet.</p> : null}
        <ul className="grid gap-2">
          {(g.roster || []).map((row) => (
            <RosterRow key={row.horse_id} row={row} horseName={names[row.horse_id] || row.horse_id}
              closed={closed} busy={busy} onSet={(body) => setRow(row.horse_id, body)}
              onRemove={() => act(() => api.delete(`${HOME}/${gid}/roster/${row.horse_id}`))} />
          ))}
        </ul>
        {!closed ? (
          <div className="flex flex-wrap gap-2">
            <select className={`${input} sm:max-w-xs`} value={adding} onChange={(e) => setAdding(e.target.value)}
              aria-label="Add a horse" data-testid="group-visit-add">
              <option value="">Add a horse</option>
              {horses.filter((h) => !onRoster.has(h.id) && h.lifecycle_state !== "merged").map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
            <button type="button" className={button} disabled={!adding || busy}
              onClick={() => { const hid = adding; setAdding(""); setRow(hid, {}); }}>Add</button>
          </div>
        ) : null}
      </section>

      {!closed ? (
        <section className="space-y-3">
          <h2 className="font-serif text-xl text-equine-inkMuted">Send to Provider</h2>
          {g.status === "draft" ? (
            <button type="button" className={button} disabled={busy} data-testid="group-visit-open-signup"
              onClick={() => act(() => api.post(`${HOME}/${gid}/open-sign-up`),
                (d) => (d.told ? `Told ${d.told} ${d.told === 1 ? "person" : "people"} on the owner side.` : "Everyone on the roster was already told."))}>
              Open Sign-Up
            </button>
          ) : null}
          <label className="grid gap-1 text-sm text-equine-inkMuted sm:max-w-xs">Provider replies by
            <input type="datetime-local" className={input} value={respondBy} onChange={(e) => setRespondBy(e.target.value)}
              data-testid="group-visit-respond-by" />
          </label>
          <button type="button" className={button} disabled={busy} data-testid="group-visit-send"
            onClick={() => act(() => api.post(`${HOME}/${gid}/send`, { respond_by: toInstant(respondBy) }),
              (d) => (d.not_sent?.length
                ? `Sent. Not sent, because the provider has no access: ${d.not_sent.map((h) => names[h] || h).join(", ")}.`
                : "Sent to the provider. A delivered request is not an acceptance."))}>
            {g.status === "sent" ? "Send Again" : "Send"}
          </button>
          <div className="flex flex-wrap gap-2 items-center">
            <input className={`${input} sm:max-w-sm`} value={reason} onChange={(e) => setReason(e.target.value)}
              placeholder="Reason (optional)" aria-label="Reason for cancelling" maxLength={500} />
            {confirmCancel ? (
              <>
                <button type="button" className={button} disabled={busy} data-testid="group-visit-cancel-confirm"
                  onClick={() => { setConfirmCancel(false); act(() => api.post(`${HOME}/${gid}/cancel`, { reason: reason || null }), () => "Cancelled."); }}>
                  Yes, Cancel It{g.status === "sent" ? " and Withdraw the Request" : ""}
                </button>
                <button type="button" className={button} onClick={() => setConfirmCancel(false)}>Keep It</button>
              </>
            ) : (
              <button type="button" className={button} disabled={busy} data-testid="group-visit-cancel"
                onClick={() => setConfirmCancel(true)}>Cancel Group Visit</button>
            )}
          </div>
        </section>
      ) : null}

      <section className="space-y-3">
        <h2 className="font-serif text-xl text-equine-inkMuted">Preparation</h2>
        <PrepPanel gid={gid} />
      </section>
    </div>
  );
}

// ---------------------------------------------------------------- the owner side: one group visit

export function OwnerGroupVisit() {
  const { gid } = useParams();
  const { user } = useAuth();
  // Management reads the whole group on its own page (the server gives it the management view).
  if (MANAGEMENT_ROLES.includes(user?.role)) return <Navigate replace to={`${HOME}/${gid}`} />;
  return <OwnerGroupVisitPage key={gid} gid={gid} />;
}

function ownerLine(group, row) {
  if (row.on_request) {
    if (group.request_closed === "declined") return "The provider declined the request";
    if (group.request_closed === "withdrawn") return "The request to the provider was withdrawn";
    return "On the visit request sent to the provider";
  }
  if (row.late && !row.review) return "Signed up late: the barn reviews it";
  if (row.checked) return group.status === "sent" ? "Included by the barn, not sent to the provider yet" : "Included by the barn";
  return "Not included";
}

function OwnerGroupVisitPage({ gid }) {
  const [state, reload] = useLoad(`${HOME}/${gid}`);
  const [choice, setChoice] = useState("");
  const [need, setNeed] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  const [error, setError] = useState(null);
  const g = state.data;
  if (state.loading) return <p className="max-w-3xl mx-auto px-4 py-8 text-equine-inkMuted">Loading…</p>;
  if (!g) return <p role="alert" className="max-w-3xl mx-auto px-4 py-8 text-equine-inkMuted">{state.error}</p>;
  const signUp = async () => {
    if (busy) return;
    setBusy(true); setError(null); setMessage(null);
    try {
      const r = await api.post(`${HOME}/${gid}/sign-up/${choice}`, { need: need || null });
      setMessage(r.data.late
        ? "Signed up after the deadline: the barn reviews it before it goes on the visit."
        : "Signed up. The barn sends the visit to the provider.");
      setChoice(""); setNeed("");
    } catch (e) {
      setError(errorText(e, "Could not sign up this horse."));
    } finally {
      setBusy(false);
      reload();
    }
  };
  const signable = g.sign_up_horses || [];
  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="owner-group-visit-page">
      <Link to={OWNER_HOME} className="text-equine-deepIce text-sm">All group visits</Link>
      <Header eyebrow={`${CATEGORIES[g.category] || g.category} Visit`} title={g.service} />
      <div className={`${card} grid gap-1 text-sm text-equine-inkMuted`}>
        <div>When: {timingText(g.visit?.timing || g.timing)}</div>
        {g.location ? <div>Where: {g.location}</div> : null}
        <div>{STATUS[g.status] || g.status}{g.visit ? " · Planned by the provider" : ""}</div>
        {g.status === "draft" ? <div>Sign-up {g.signup_deadline ? `closes ${fmtDateTime(g.signup_deadline)}` : "has no deadline"}</div> : null}
      </div>
      {message ? <p role="status" className="text-equine-inkMuted">{message}</p> : null}
      {error ? <p role="alert" className="text-equine-inkMuted">{error}</p> : null}
      <section className="space-y-2">
        <h2 className="font-serif text-xl text-equine-inkMuted">Your Horses</h2>
        {!(g.roster || []).length ? <p className="text-equine-inkMuted">None of your horses are on it yet.</p> : null}
        <ul className="grid gap-2">
          {(g.roster || []).map((r) => (
            <li key={r.horse_id} className={`${card} text-sm text-equine-inkMuted`} data-testid={`owner-group-visit-horse-${r.horse_id}`}>
              <div className="font-serif text-equine-inkMuted">{r.horse_name || r.horse_id}</div>
              <div data-testid={`owner-group-visit-line-${r.horse_id}`}>{ownerLine(g, r)}</div>
              {r.need ? <div>Needs: {r.need}</div> : null}
              {r.provider_access === false ? (
                <div data-testid={`owner-group-visit-noaccess-${r.horse_id}`}>
                  The provider has no access to this horse yet, so the barn cannot send it.
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      </section>
      {g.status === "draft" && signable.length ? (
        <section className="space-y-2">
          <h2 className="font-serif text-xl text-equine-inkMuted">Horse Sign-Up</h2>
          <select className={input} value={choice} onChange={(e) => setChoice(e.target.value)} aria-label="Your horse"
            data-testid="owner-group-visit-choose">
            <option value="">Choose your horse</option>
            {signable.map((h) => <option key={h.horse_id} value={h.horse_id}>{h.name || h.horse_id}</option>)}
          </select>
          <input className={input} value={need} onChange={(e) => setNeed(e.target.value)} maxLength={500}
            placeholder="What it needs (optional)" aria-label="What it needs" />
          <button type="button" className={button} disabled={!choice || busy} onClick={signUp} data-testid="owner-group-visit-sign-up">
            Sign Up
          </button>
        </section>
      ) : null}
    </div>
  );
}
