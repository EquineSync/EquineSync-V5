import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { api, fmtDate, fmtDateTime } from "../lib/api";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { useArrivalsAvailable } from "../lib/arrivalsCapability";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";

// FF-12 arrival checklists. One case per arrival; each person sees the items
// their roles allow, once. The server decides every permission; this page
// only shows what the server says this person may do.

const HOME = "/horse-stays";

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

// Unsaved entries live in this tab only (sessionStorage), are scoped to the
// person, expire, and are cleared when the app seals private work at sign-out.
const DRAFT_PREFIX = "hst-draft:";
const ATTEMPT_PREFIX = "hst-attempt:";
const DRAFT_TTL_MS = 12 * 60 * 60 * 1000;

const store = {
  get(key) {
    try { return JSON.parse(window.sessionStorage.getItem(key) || "null"); } catch (_) { return null; }
  },
  set(key, value) {
    try { window.sessionStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* storage unavailable */ }
  },
  remove(key) {
    try { window.sessionStorage.removeItem(key); } catch (_) { /* storage unavailable */ }
  },
};

export function clearPrivateStayWork() {
  try {
    Object.keys(window.sessionStorage)
      .filter((key) => key.startsWith(DRAFT_PREFIX) || key.startsWith(ATTEMPT_PREFIX))
      .forEach((key) => window.sessionStorage.removeItem(key));
  } catch (_) { /* storage unavailable */ }
  return true;
}
registerRecoveryLifecycle({ seal: async () => clearPrivateStayWork() });

// The id of an intended change. The same entry sent again (after a lost
// response) reuses its id, so it is applied once; a different entry gets a
// new id.
function attemptId(key, body) {
  const fingerprint = JSON.stringify(body);
  const saved = store.get(ATTEMPT_PREFIX + key);
  if (saved && saved.body === fingerprint) return saved.id;
  const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  store.set(ATTEMPT_PREFIX + key, { id, body: fingerprint });
  return id;
}

const attemptDone = (key) => store.remove(ATTEMPT_PREFIX + key);

// A private draft of only the fields the person changed, tied to the version
// it was typed against. A draft typed against an older version is set aside
// rather than sent over someone else's change.
export function usePrivateDraft(key, base, baseRev) {
  const [state, setState] = useState(() => {
    const saved = store.get(DRAFT_PREFIX + key);
    if (!saved || Date.now() - (saved.at || 0) > DRAFT_TTL_MS) return { fields: {}, setAside: false };
    if (saved.rev !== baseRev) {
      store.remove(DRAFT_PREFIX + key);
      return { fields: {}, setAside: true };
    }
    return { fields: saved.fields || {}, setAside: false };
  });
  const value = { ...base, ...state.fields };
  const update = (patch) => setState((current) => {
    const merged = { ...current.fields, ...patch };
    const fields = Object.fromEntries(Object.entries(merged).filter(([k, v]) => v !== base[k]));
    if (Object.keys(fields).length) store.set(DRAFT_PREFIX + key, { rev: baseRev, at: Date.now(), fields });
    else store.remove(DRAFT_PREFIX + key);
    return { fields, setAside: false };
  });
  const discard = () => {
    store.remove(DRAFT_PREFIX + key);
    setState({ fields: {}, setAside: false });
  };
  return [value, update, discard, state.setAside];
}

const STAGE_COPY = {
  pre_arrival: "Before arrival",
  arrival: "Arrival",
  days_1_5: "Days 1 to 5",
  last_week: "Last week",
  departure_day: "Departure day",
  after_departure: "After departure",
};

const STATUS_COPY = {
  open: "Open",
  done: "Done",
  needs_info: "Needs information",
  not_applicable: "Not applicable",
  skipped: "Skipped",
};

const FLAG_COPY = {
  waits_for_arrival: "Starts when the arrival is recorded",
  date_passed_unrecorded: "Date has passed with no review recorded",
  after_planned_departure: "After the planned departure",
  waits_for_departure: "Starts when the departure is recorded",
  waits_for_space_released: "Waits for the space to be released",
  waits_for_space_cleaned: "Waits for the space to be cleaned",
  review_after_correction: "The arrival record was corrected. Check this review is still right.",
};
const SETTLED = ["done", "not_applicable", "skipped"];

const ROLE_COPY = { owner: "Owner", management: "Management", care_staff: "Care staff", trainer: "Trainer" };

const button = "min-h-11 text-[11px] tracking-[0.18em] uppercase border border-equine-silver/20 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-silver/10 px-4 py-2 rounded disabled:opacity-40";
const input = "w-full rounded bg-equine-black/40 border border-equine-silver/20 p-2 text-[13px] text-equine-inkMuted";

// Horse → Arrival & departure. Hidden where the feature is off.
export function ArrivalEntryLink({ horseId }) {
  const available = useArrivalsAvailable();
  const location = useLocation();
  if (!available || !horseId) return null;
  return (
    <Link to={`${HOME}?horse_id=${encodeURIComponent(horseId)}`} state={{ from: `${location.pathname}${location.search}` }}
      data-testid="horse-arrival-departure-link" className="text-equine-deepIce underline underline-offset-4 text-[13px]">
      Arrival &amp; departure
    </Link>
  );
}

// Only paths inside this app; never "//host" or a full URL.
const safeInternal = (value) => typeof value === "string" && value.startsWith("/") && !value.startsWith("//");

function Unavailable({ message }) {
  return (
    <div className="max-w-2xl mx-auto px-4 py-10 space-y-3" data-testid="horse-stays-unavailable">
      <p className="text-equine-inkMuted">{message}</p>
      <Link to={HOME} className="text-equine-deepIce">Arrivals and departures</Link>
    </div>
  );
}

export function HorseStaysList() {
  const { user } = useAuth();
  const userId = user?.id || "anonymous";
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const kind = params.get("kind") || "arrival";
  const status = params.get("status") || "open";
  const horseId = params.get("horse_id") || "";
  const [state, setState] = useState({ loading: true, items: [], error: null, off: false });

  useEffect(() => {
    let live = true;
    setState((s) => ({ ...s, loading: true, error: null }));
    api.get("/horse-stays", { params: { kind, status, ...(horseId ? { horse_id: horseId } : {}) } })
      .then((response) => live && setState({ loading: false, items: response.data?.items || [], error: null, off: false }))
      .catch((e) => live && setState({ loading: false, items: [], off: e?.response?.status === 404,
        error: errorText(e, "Could not load arrivals.") }));
    return () => { live = false; };
  }, [kind, status, horseId]);

  const setFilter = (patch) => {
    const next = new URLSearchParams(params);
    Object.entries(patch).forEach(([k, v]) => (v ? next.set(k, v) : next.delete(k)));
    setParams(next, { state: location.state });
  };

  if (state.off) return <Unavailable message="Arrival and departure checklists are not available here." />;
  const cameFrom = safeInternal(location.state?.from) && !location.state.from.startsWith(HOME)
    ? location.state.from : null;

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="horse-stays-page">
      {cameFrom ? (
        <Link to={cameFrom} data-testid="horse-stays-back" className="inline-flex items-center gap-2 text-equine-inkMuted hover:text-equine-ivory">
          <ArrowLeft className="w-4 h-4" /> Back to the horse
        </Link>
      ) : null}
      <header className="space-y-2">
        <div className="label-eyebrow">Operations</div>
        <h1 className="text-3xl sm:text-4xl font-serif text-equine-silver">
          <FeatureHomeTitle>Arrivals and departures</FeatureHomeTitle>
        </h1>
      </header>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Filter">
        {[["arrival", "open", "Upcoming arrivals"], ["arrival", "closed", "Past arrivals"],
          ["departure", "open", "Departures"], ["departure", "closed", "Past departures"]].map(([k, s, label]) => (
          <button key={label} type="button" className={button} aria-pressed={kind === k && status === s}
            data-testid={`horse-stays-filter-${k}-${s}`} onClick={() => setFilter({ kind: k, status: s })}>
            {label}
          </button>
        ))}
        {horseId ? (
          <button type="button" className={button} onClick={() => setFilter({ horse_id: "" })}>All horses</button>
        ) : null}
      </div>
      {state.loading ? <p className="text-equine-inkMuted">Loading…</p> : null}
      {state.error && !state.loading ? <p role="alert" className="text-equine-inkMuted">{state.error}</p> : null}
      {horseId ? <OpenStayPanel horseId={horseId} userId={userId} role={isMinorAccount(user) ? "" : user?.role}
        onOpened={(stay) => navigate(`${HOME}/${stay.id}`, { state: { from: `${location.pathname}${location.search}` } })} /> : null}
      {!state.loading && !state.error && !state.items.length ? (
        <p className="text-equine-inkMuted" data-testid="horse-stays-empty">Nothing here.</p>
      ) : null}
      <ul className="grid gap-3">
        {state.items.map((stay) => (
          <li key={stay.id}>
            <Link to={`${HOME}/${stay.id}`} state={{ from: `${location.pathname}${location.search}` }}
              data-testid={`horse-stay-row-${stay.id}`}
              className="block rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 hover:bg-equine-silver/5">
              <div className="text-equine-silver font-serif text-lg">{stay.horse_name || stay.horse_id}</div>
              <div className="text-[12px] text-equine-inkMuted mt-1">
                {stay.kind === "departure"
                  ? (stay.departure ? `Left ${fmtDate(stay.departure.actual_at)}` : `${TYPE_COPY[stay.plan?.departure_type] || "Departure"} · planned ${stay.plan?.planned_date || "—"}`)
                  : stay.arrival ? `Arrived ${fmtDate(stay.arrival.actual_at)}`
                    : stay.expected_date ? `Expected ${stay.expected_date}` : "Arrival date not set"}
                {stay.open_obligations ? ` · ${stay.open_obligations} follow-up open` : ""}
                {stay.readiness ? ` · ${stay.readiness.settled} of ${stay.readiness.total} ready` : ""}
              </div>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

// Only what the person changed, so nothing they did not touch is sent.
export function itemChanges(item, draft) {
  const body = {};
  if (draft.status !== item.status) {
    body.status = draft.status;
    // A reasoned status needs its reason; changing a recorded outcome is a correction and needs one too.
    if (["not_applicable", "skipped"].includes(draft.status) || SETTLED.includes(item.status)) body.reason = draft.reason.trim();
  }
  if ((draft.note || "") !== (item.note || "")) body.note = draft.note;
  if (item.can_move_date && draft.suggested_date && draft.suggested_date !== item.suggested_date) {
    body.suggested_date = draft.suggested_date;
  }
  return body;
}

function ItemRow({ stay, item, userId, onSaved }) {
  const key = `${userId}:${stay.id}:${item.key}`;
  const [draft, setDraft, discard, setAside] = usePrivateDraft(key,
    { status: item.status, reason: "", note: item.note || "", suggested_date: item.suggested_date || "" }, item.rev);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const [current, setCurrent] = useState(null);
  const changes = itemChanges(item, draft);
  const changed = Object.keys(changes).length > 0;
  const needsReason = "reason" in changes;

  const save = async () => {
    setWorking(true);
    setError(null);
    try {
      const response = await api.post(`${HOME}/${stay.id}/items/${item.key}`,
        { request_id: attemptId(key, { rev: item.rev, ...changes }), rev: item.rev, ...changes });
      discard();
      attemptDone(key);
      onSaved(response.data);
    } catch (e) {
      setCurrent(e?.response?.data?.detail?.current || null);
      setError(errorText(e, "Not saved. Your entry is kept here; check the item and try again."));
    } finally {
      setWorking(false);
    }
  };

  return (
    <li className="rounded border border-equine-silver/10 p-3 space-y-2" data-testid={`horse-stay-item-${item.key}`}>
      <div className="flex justify-between gap-3">
        <span className="text-equine-inkMuted text-[13px]">{item.title}</span>
        <span className="text-equine-inkMuted text-[12px]">{STATUS_COPY[item.status] || item.status}</span>
      </div>
      <div className="text-[12px] text-equine-inkMuted">
        {ROLE_COPY[item.responsible_role]}
        {item.suggested_date ? ` · suggested ${item.suggested_date}` : ""}
        {item.reason ? ` · ${item.reason}` : ""}
      </div>
      {setAside ? (
        <p className="text-[12px] text-equine-inkMuted" data-testid={`horse-stay-set-aside-${item.key}`}>
          This item changed since your unsaved entry, so the entry was set aside. Review the item as it is now.
        </p>
      ) : null}
      {item.flags.map((flag) => (
        <p key={flag} className="text-[12px] text-equine-inkMuted">{FLAG_COPY[flag] || flag}</p>
      ))}
      {item.can_update && item.flags.includes("review_after_correction") ? (
        <button type="button" className={button} disabled={working} data-testid={`horse-stay-confirm-${item.key}`}
          aria-label={`Still right: ${item.title}`}
          onClick={async () => {
            setWorking(true);
            setError(null);
            const body = { rev: item.rev, status: item.status };
            try {
              const response = await api.post(`${HOME}/${stay.id}/items/${item.key}`, { request_id: attemptId(`${key}:confirm`, body), ...body });
              attemptDone(`${key}:confirm`);
              onSaved(response.data);
            } catch (e) {
              setError(errorText(e, "Not confirmed. Try again."));
            } finally {
              setWorking(false);
            }
          }}>Still right</button>
      ) : null}
      {item.can_update ? (
        <div className="grid gap-2 sm:grid-cols-2">
          <select className={input} value={draft.status} aria-label={`Status for ${item.title}`}
            data-testid={`horse-stay-status-${item.key}`} onChange={(e) => setDraft({ status: e.target.value })}>
            <option value={item.status}>{STATUS_COPY[item.status]}</option>
            {item.allowed_statuses.filter((s) => s !== item.status).map((s) => (
              <option key={s} value={s}>{STATUS_COPY[s]}</option>
            ))}
          </select>
          {item.can_move_date ? (
            <input type="date" className={input} value={draft.suggested_date} aria-label={`Date for ${item.title}`}
              data-testid={`horse-stay-date-${item.key}`}
              onChange={(e) => setDraft({ suggested_date: e.target.value })} />
          ) : null}
          {needsReason ? (
            <input className={input} value={draft.reason} aria-label="Reason" maxLength={500}
              placeholder={SETTLED.includes(item.status) ? "Why this recorded outcome is changing" : "Reason"}
              data-testid={`horse-stay-reason-${item.key}`} onChange={(e) => setDraft({ reason: e.target.value })} />
          ) : null}
          <input className={input} value={draft.note} placeholder="Note (optional)" aria-label="Note" maxLength={1000}
            onChange={(e) => setDraft({ note: e.target.value })} />
          <button type="button" className={button} disabled={working || !changed || (needsReason && !changes.reason)}
            aria-label={`Save ${item.title}`}
            data-testid={`horse-stay-save-${item.key}`} onClick={save}>
            {working ? "Saving…" : "Save"}
          </button>
        </div>
      ) : null}
      {error ? <p role="alert" className="text-[12px] text-equine-inkMuted">{error}</p> : null}
      {current ? (
        <p className="text-[12px] text-equine-inkMuted" data-testid={`horse-stay-current-${item.key}`}>
          Now: {STATUS_COPY[current.status] || current.status}{current.note ? ` · ${current.note}` : ""}.
          Reload to review it; your entry is kept.
        </p>
      ) : null}
    </li>
  );
}

// FF-12-R008: management corrects a recorded arrival or departure, with the reason. The original stays in the record, and
// everyone who can read the case sees that it was corrected; who corrected it and why is for the people who hold the record.
const pad = (n) => String(n).padStart(2, "0");
const localInput = (iso) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

export function StayCorrections({ stay, userId, onSaved, onReload }) {
  const event = stay[stay.kind];
  const noun = stay.kind === "departure" ? "departure" : "arrival";
  const key = `${userId}:${stay.id}:correct`;
  // The record is the base, so the draft holds only what the person typed and a field they didn't touch follows the
  // record. It's keyed to the recorded event itself, not the case's version, which every checklist edit moves: a reload
  // sets the draft aside only when the record it corrects has changed, and says so.
  const base = { actual_at: event ? localInput(event.actual_at) : "", location: event?.location || "", reason: "" };
  const recorded = event ? `${event.actual_at}|${event.location || ""}|${(stay.corrections || []).length}` : "none";
  const [draft, setDraft, discard, setAside] = usePrivateDraft(key, base, recorded);
  const [opened, setOpened] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const [conflict, setConflict] = useState(false);
  const corrections = stay.corrections || [];
  if (!event || (!stay.can_correct && !corrections.length)) return null;

  const start = () => setOpened(true);
  const save = async () => {
    const body = { version: stay.version, reason: draft.reason.trim() };
    // Compared as the person sees it, so an untouched time never moves (an hour repeated when clocks go back included).
    if (draft.actual_at !== base.actual_at) {
      const at = new Date(draft.actual_at);
      if (Number.isNaN(at.getTime())) { setError(`Enter when the horse ${noun === "arrival" ? "arrived" : "left"}.`); return; }
      body.actual_at = at.toISOString();
    }
    if (draft.location.trim() !== base.location) body.location = draft.location.trim();
    if (!("actual_at" in body) && !("location" in body)) { setError("Change the time or the place to correct it."); return; }
    setWorking(true);
    setError(null);
    try {
      const response = await api.post(`${HOME}/${stay.id}/corrections`, { request_id: attemptId(key, { ...body, version: undefined }), ...body });
      discard();
      attemptDone(key);
      setOpened(false);
      onSaved(response.data);
    } catch (e) {
      setConflict(e?.response?.status === 409);
      setError(errorText(e, "Not saved. Your entry is kept here; try again."));
    } finally {
      setWorking(false);
    }
  };

  return (
    <section className="space-y-2 text-[13px]" data-testid="horse-stay-corrections">
      {corrections.length ? (
        <ul className="space-y-1 text-equine-inkMuted" data-testid="horse-stay-correction-history">
          {corrections.map((c, i) => (
            <li key={`${c.at}-${i}`}>
              Corrected {fmtDate(c.at)}{c.by_name ? ` by ${c.by_name}` : ""}: it was recorded as {fmtDateTime(c.previous?.actual_at)}
              {c.previous?.location ? ` at ${c.previous.location}` : ""}.{c.reason ? ` Reason: ${c.reason}` : ""}
            </li>
          ))}
        </ul>
      ) : null}
      {setAside && !opened ? (
        <p className="text-[12px] text-equine-inkMuted" data-testid="horse-stay-correct-set-aside">
          The recorded {noun} changed since your unsaved correction, so it was set aside. Check the record before correcting it again.
        </p>
      ) : null}
      {stay.can_correct && !opened ? (
        <button type="button" className={button} data-testid="horse-stay-correct-open" onClick={start}>Correct the {noun}</button>
      ) : null}
      {stay.can_correct && opened ? (
        <fieldset className="rounded border border-equine-silver/20 p-3 space-y-2" data-testid="horse-stay-correct-form">
          <legend className="text-equine-ink">Correct the recorded {noun}</legend>
          <p className="text-[12px] text-equine-inkMuted">The original stays in the record with your reason. The owner, management and care staff are told.</p>
          <input type="datetime-local" className={input} aria-label={noun === "arrival" ? "Arrived at" : "Left at"} value={draft.actual_at}
            data-testid="horse-stay-correct-at" onChange={(e) => setDraft({ actual_at: e.target.value })} />
          <input className={input} aria-label="Where" maxLength={200} value={draft.location} data-testid="horse-stay-correct-location"
            onChange={(e) => setDraft({ location: e.target.value })} />
          <textarea className={input} rows={2} aria-label="Reason for the correction" placeholder="Why it's being corrected" maxLength={500}
            value={draft.reason} data-testid="horse-stay-correct-reason" onChange={(e) => setDraft({ reason: e.target.value })} />
          <button type="button" className={button} disabled={working || !draft.reason.trim()} data-testid="horse-stay-correct-save" onClick={save}>
            {working ? "Saving…" : "Save the correction"}
          </button>
          {error ? <p role="alert" className="text-[12px] text-equine-ink">{error}</p> : null}
          {conflict ? (
            <button type="button" className={button} onClick={onReload} data-testid="horse-stay-correct-reload">Show the current record</button>
          ) : null}
        </fieldset>
      ) : null}
    </section>
  );
}

function ArrivalForm({ stay, userId, onSaved, onReload }) {
  const key = `${userId}:${stay.id}:arrival`;
  const [draft, setDraft, discard] = usePrivateDraft(key,
    { actual_at: "", location: "", observations: "", belongings_received: "" }, "arrival");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const [conflict, setConflict] = useState(false);
  const open = stay.stages.flatMap((s) => s.items).filter((i) => i.stage === "pre_arrival" && i.status !== "done"
    && i.status !== "not_applicable");

  const save = async () => {
    const at = new Date(draft.actual_at);
    if (Number.isNaN(at.getTime())) {
      setError("Enter when the horse arrived.");
      return;
    }
    setWorking(true);
    setError(null);
    const body = {
      version: stay.version, actual_at: at.toISOString(), location: draft.location,
      observations: draft.observations || null, belongings_received: draft.belongings_received || null,
    };
    try {
      const response = await api.post(`${HOME}/${stay.id}/arrival`,
        { request_id: attemptId(key, { ...body, version: undefined }), ...body });
      discard();
      attemptDone(key);
      onSaved(response.data);
    } catch (e) {
      setConflict(e?.response?.status === 409);
      setError(errorText(e, "Not saved. Your entry is kept here; try again."));
    } finally {
      setWorking(false);
    }
  };

  return (
    <fieldset className="rounded border border-equine-silver/20 p-3 space-y-2" data-testid="horse-stay-arrival-form">
      <legend className="text-[13px] text-equine-inkMuted">Record the arrival</legend>
      <p className="text-[12px] text-equine-inkMuted">
        Record what happened. This does not confirm the horse's health.
        {open.length ? ` ${open.length} item${open.length === 1 ? " is" : "s are"} still open before arrival; they stay open.` : ""}
      </p>
      <input type="datetime-local" className={input} aria-label="Arrived at" value={draft.actual_at}
        data-testid="horse-stay-arrival-at" onChange={(e) => setDraft({ actual_at: e.target.value })} />
      <input className={input} aria-label="Where" placeholder="Where (for example stall 7)" maxLength={200}
        value={draft.location} data-testid="horse-stay-arrival-location"
        onChange={(e) => setDraft({ location: e.target.value })} />
      <textarea className={input} rows={2} aria-label="Observations" placeholder="What you observed" maxLength={2000}
        value={draft.observations} onChange={(e) => setDraft({ observations: e.target.value })} />
      <textarea className={input} rows={2} aria-label="Belongings received" placeholder="Belongings that came with the horse"
        maxLength={2000} value={draft.belongings_received}
        onChange={(e) => setDraft({ belongings_received: e.target.value })} />
      <button type="button" className={button} disabled={working || !draft.actual_at || !draft.location.trim()}
        data-testid="horse-stay-arrival-save" onClick={save}>
        {working ? "Saving…" : "Record arrival"}
      </button>
      {error ? <p role="alert" className="text-[12px] text-equine-inkMuted">{error}</p> : null}
      {conflict ? (
        <button type="button" className={button} onClick={onReload} data-testid="horse-stay-arrival-reload">
          Show the current record
        </button>
      ) : null}
    </fieldset>
  );
}

export function HorseStayDetail() {
  const { user } = useAuth();
  const userId = user?.id || "anonymous";
  const { stayId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const [stay, setStay] = useState(null);
  const [error, setError] = useState(null);
  const [missing, setMissing] = useState(false);
  // Back returns to where this person came from, with their filters.
  const back = useMemo(() => (safeInternal(location.state?.from) && location.state.from.startsWith(HOME)
    ? location.state.from : HOME), [location.state]);
  const [reloads, setReloads] = useState(0);
  const reload = useCallback(() => setReloads((n) => n + 1), []);

  useEffect(() => {
    let live = true;
    setError(null);
    setMissing(false);
    api.get(`${HOME}/${stayId}`)
      .then((response) => { if (live) setStay(response.data); })
      .catch((e) => {
        if (!live) return;
        if (e?.response?.status === 404) setMissing(true);
        else setError(errorText(e, "Could not load this arrival."));
      });
    return () => { live = false; };
  }, [stayId, reloads]);

  if (missing) return <Unavailable message="This arrival is not available to you." />;
  if (error) {
    return (
      <div className="p-6 space-y-3">
        <p className="text-equine-inkMuted" role="alert">{error}</p>
        <button type="button" className={button} onClick={reload}>Try again</button>
      </div>
    );
  }
  if (!stay) return <div className="p-6 text-equine-inkMuted">Loading…</div>;

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="horse-stay-page">
      <button type="button" onClick={() => navigate(back)} data-testid="horse-stay-back"
        className="inline-flex items-center gap-2 text-equine-inkMuted hover:text-equine-ivory">
        <ArrowLeft className="w-4 h-4" /> Back
      </button>
      <header className="space-y-1">
        <div className="label-eyebrow"><FeatureHomeTitle>Arrivals and departures</FeatureHomeTitle></div>
        <h1 className="text-3xl font-serif text-equine-silver">{stay.horse_name || stay.horse_id}: {stay.kind === "departure" ? "departure" : "arrival"}</h1>
        <p className="text-[12px] text-equine-inkMuted">
          You see this as {stay.my_roles.map((r) => ROLE_COPY[r]).join(" and ")}.
          {stay.status !== "open" ? ` This ${stay.kind === "departure" ? "departure" : "arrival"} is ${stay.status}.` : ""}
        </p>
      </header>
      {stay.readiness ? (
        <section className="text-[12px] text-equine-inkMuted" data-testid="horse-stay-readiness">
          {stay.readiness.settled} of {stay.readiness.total} ready before arrival. {stay.readiness.meaning}
        </section>
      ) : null}
      {stay.arrival ? (
        <section className="rounded border border-equine-silver/10 p-3 text-[13px] text-equine-inkMuted" data-testid="horse-stay-arrival">
          Arrived {fmtDate(stay.arrival.actual_at)} ({stay.arrival.local_date}) at {stay.arrival.location}, received by {stay.arrival.received_by_name}.
          {stay.arrival.observations ? <p className="mt-1">Observed: {stay.arrival.observations}</p> : null}
          {stay.arrival.belongings_received ? <p className="mt-1">Belongings: {stay.arrival.belongings_received}</p> : null}
        </section>
      ) : stay.can_record_arrival ? <ArrivalForm stay={stay} userId={userId} onSaved={setStay} onReload={reload} /> : null}
      {stay.kind === "departure" ? <DeparturePanel stay={stay} userId={userId} onSaved={setStay} onReload={reload} /> : null}
      <StayCorrections stay={stay} userId={userId} onSaved={setStay} onReload={reload} />
      {stay.stages.map((stage) => (
        <section key={stage.stage} className="space-y-2">
          <h2 className="label-eyebrow">{STAGE_COPY[stage.stage] || stage.stage}</h2>
          <ul className="grid gap-2">
            {stage.items.map((item) => (
              <ItemRow key={`${item.key}-${item.rev}`} stay={stay} item={item} userId={userId} onSaved={setStay} />
            ))}
          </ul>
          {stage.not_applicable?.length ? (
            <p className="text-sm text-equine-inkMuted" data-testid={`not-applicable-${stage.stage}`}>
              {stage.not_applicable[0].reason} Not on this checklist:{" "}
              {stage.not_applicable.map((left) => left.title).join("; ")}.
            </p>
          ) : null}
          {stage.stage === "after_departure" ? <FollowUp stay={stay} userId={userId} onSaved={setStay} /> : null}
        </section>
      ))}
      {stay.can_close || (stay.status === "open" && stay.my_roles.includes("management")) ? (
        <FinishPanel stay={stay} userId={userId} onSaved={setStay} />
      ) : null}
      {stay.notices?.length ? (
        <section className="space-y-1 text-[12px] text-equine-inkMuted" data-testid="horse-stay-notices">
          <h2 className="label-eyebrow">Notices sent in the app</h2>
          {stay.notices.map((n) => (
            <p key={n.event_key}>{fmtDate(n.at)} · {n.title} · {NOTICE_COPY[n.outcome] || n.outcome}
              {n.recipients ? ` · read by ${n.read} of ${n.recipients}` : ""}</p>
          ))}
        </section>
      ) : null}
    </div>
  );
}

const TYPE_COPY = {
  physical_departure: "Leaving the barn",
  temporary_absence: "Away for a while (show, clinic, hospital)",
  service_ending: "A service ends; the horse stays",
};
const KIND_COPY = { records: "Records", belongings: "Belongings", notes: "Notes", access: "Access", space: "Space", financial: "Financial" };
const OB_STATUS = { open: "Open", resolved: "Settled", waived: "No longer needed" };

// Horse-scoped list: open an arrival or plan a departure. The server decides
// who may; a refusal is shown as it is.
const MANAGEMENT_ROLES = ["admin", "barn_owner", "barn_manager"];

// Who may open what: management opens arrivals and plans departures; an owner
// plans departures. The server still decides for the particular horse.
export function openableKinds(role) {
  if (MANAGEMENT_ROLES.includes(role)) return ["arrival", "departure"];
  if (role === "horse_owner" || role === "parent") return ["departure"];   // a guardian acts for a minor owner (founder C104)
  return [];
}

export function OpenStayPanel({ horseId, userId, role, onOpened }) {
  const kinds = openableKinds(role);
  const key = `${userId}:${horseId}:open`;
  const [draft, setDraft, discard] = usePrivateDraft(key,
    { kind: kinds[0] || "arrival", expected_date: "", departure_type: "physical_departure", planned_date: "", destination: "", notice_reference: "" }, "new");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const submit = async () => {
    const body = draft.kind === "arrival"
      ? { horse_id: horseId, kind: "arrival", expected_date: draft.expected_date || null }
      : { horse_id: horseId, kind: "departure", departure_type: draft.departure_type, planned_date: draft.planned_date,
        destination: draft.destination || null, notice_reference: draft.notice_reference || null };
    setWorking(true);
    setError(null);
    try {
      const response = await api.post(HOME, { request_id: attemptId(key, body), ...body });
      discard();
      attemptDone(key);
      onOpened(response.data);
    } catch (e) {
      setError(errorText(e, "Not opened. Your entry is kept; try again."));
    } finally {
      setWorking(false);
    }
  };
  if (!kinds.length) return null;
  return (
    <fieldset className="rounded border border-equine-silver/20 p-3 grid gap-2 sm:grid-cols-2" data-testid="horse-stay-open">
      <legend className="text-[13px] text-equine-inkMuted">Open an arrival or plan a departure</legend>
      <select className={input} aria-label="What to open" value={draft.kind} onChange={(e) => setDraft({ kind: e.target.value })}
        data-testid="horse-stay-open-kind">
        {kinds.map((k) => <option key={k} value={k}>{k === "arrival" ? "Arrival" : "Departure"}</option>)}
      </select>
      {draft.kind === "arrival" ? (
        <input type="date" className={input} aria-label="Expected arrival date" value={draft.expected_date}
          onChange={(e) => setDraft({ expected_date: e.target.value })} />
      ) : (
        <>
          <select className={input} aria-label="Kind of departure" value={draft.departure_type}
            onChange={(e) => setDraft({ departure_type: e.target.value })} data-testid="horse-stay-open-type">
            {Object.entries(TYPE_COPY).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <input type="date" className={input} aria-label="Planned date" value={draft.planned_date}
            onChange={(e) => setDraft({ planned_date: e.target.value })} data-testid="horse-stay-open-date" />
          <input className={input} aria-label="Going to" placeholder="Going to (optional)" maxLength={200}
            value={draft.destination} onChange={(e) => setDraft({ destination: e.target.value })} />
          <input className={input} aria-label="Notice or terms" placeholder="Existing notice or terms (optional)"
            maxLength={300} value={draft.notice_reference} onChange={(e) => setDraft({ notice_reference: e.target.value })} />
        </>
      )}
      <button type="button" className={button} onClick={submit} data-testid="horse-stay-open-submit"
        disabled={working || (draft.kind === "departure" && !draft.planned_date)}>
        {working ? "Opening…" : draft.kind === "arrival" ? "Open arrival" : "Plan departure"}
      </button>
      {error ? <p role="alert" className="text-[12px] text-equine-inkMuted sm:col-span-2">{error}</p> : null}
    </fieldset>
  );
}

const NOTICE_COPY = { pending: "not confirmed yet", queued: "sent", no_current_recipient: "nobody to tell", failed: "could not be sent" };

function useSubmit(key, onSaved) {
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const submit = async (url, body, after) => {
    setWorking(true);
    setError(null);
    try {
      // The same entry retried after a lost response keeps its id even if the version moved.
      const { version: _version, ...entry } = body;
      const response = await api.post(url, { request_id: attemptId(key, entry), ...body });
      attemptDone(key);
      if (after) after();
      onSaved(response.data);
    } catch (e) {
      setError(errorText(e, "Not saved. Your entry is kept; try again."));
    } finally {
      setWorking(false);
    }
  };
  return { working, error, submit };
}

function DeparturePanel({ stay, userId, onSaved, onReload }) {
  const plan = stay.plan || {};
  const key = `${userId}:${stay.id}:departure`;
  // The plan date draft is tied to the date it was typed against, so someone
  // else's move sets it aside; the departure details are kept whatever moves.
  const [planDraft, setPlanDraft, discardPlan, planSetAside] = usePrivateDraft(`${key}:plan`,
    { planned_date: plan.planned_date || "" }, plan.planned_date || "none");
  const [draft, setDraft, discard] = usePrivateDraft(key,
    { actual_at: "", location: "", departed_with: "", belongings_sent: "", records_handed: "" }, "departure");
  const planSubmit = useSubmit(`${key}:plan`, onSaved);
  const factSubmit = useSubmit(`${key}:fact`, onSaved);
  const departure = stay.departure;
  return (
    <section className="space-y-3" data-testid="horse-stay-departure">
      <p className="text-[13px] text-equine-inkMuted">
        {TYPE_COPY[plan.departure_type] || plan.departure_type} · planned {plan.planned_date}
        {plan.destination ? ` · to ${plan.destination}` : ""}
        {plan.notice_reference ? ` · notice: ${plan.notice_reference}` : ""}
      </p>
      {stay.care_continues ? <p className="text-[12px] text-equine-inkMuted" data-testid="horse-stay-care-continues">{stay.care_continues}</p> : null}
      {stay.can_change_plan ? (
        <div className="flex flex-wrap gap-2 items-center">
          <input type="date" className={`${input} max-w-[12rem]`} aria-label="Planned date" value={planDraft.planned_date}
            data-testid="horse-stay-plan-date" onChange={(e) => setPlanDraft({ planned_date: e.target.value })} />
          <button type="button" className={button} data-testid="horse-stay-plan-save"
            disabled={planSubmit.working || !planDraft.planned_date || planDraft.planned_date === plan.planned_date}
            onClick={() => planSubmit.submit(`${HOME}/${stay.id}/plan`, { version: stay.version, planned_date: planDraft.planned_date }, discardPlan)}>
            Move the date
          </button>
          {planSetAside ? <p className="text-[12px] text-equine-inkMuted">The planned date changed since your unsaved entry, so it was set aside.</p> : null}
          {planSubmit.error ? <p role="alert" className="text-[12px] text-equine-inkMuted">{planSubmit.error}</p> : null}
        </div>
      ) : null}
      {departure ? (
        <div className="rounded border border-equine-silver/10 p-3 text-[13px] text-equine-inkMuted" data-testid="horse-stay-departed">
          Left {fmtDate(departure.actual_at)} ({departure.local_date}){departure.location ? ` from ${departure.location}` : ""}
          {departure.departed_with ? ` with ${departure.departed_with}` : ""}.
          {departure.records_handed ? <p className="mt-1">Records handed over: {departure.records_handed}.</p> : null}
          {departure.belongings_sent ? <p className="mt-1">Belongings: {departure.belongings_sent}</p> : null}
        </div>
      ) : stay.can_record_departure ? (
        <fieldset className="rounded border border-equine-silver/20 p-3 grid gap-2" data-testid="horse-stay-departure-form">
          <legend className="text-[13px] text-equine-inkMuted">Record the departure</legend>
          <p className="text-[12px] text-equine-inkMuted">Record what happened. Work still open becomes follow-up; nothing is settled by recording this.</p>
          <input type="datetime-local" className={input} aria-label="Left at" value={draft.actual_at}
            data-testid="horse-stay-departure-at" onChange={(e) => setDraft({ actual_at: e.target.value })} />
          <input className={input} aria-label="From where" placeholder="From where (optional)" maxLength={200}
            value={draft.location} onChange={(e) => setDraft({ location: e.target.value })} />
          <input className={input} aria-label="Who took the horse" placeholder="Who took the horse (optional)" maxLength={200}
            value={draft.departed_with} onChange={(e) => setDraft({ departed_with: e.target.value })} />
          <textarea className={input} rows={2} aria-label="Belongings sent" placeholder="Belongings sent (optional)" maxLength={2000}
            value={draft.belongings_sent} onChange={(e) => setDraft({ belongings_sent: e.target.value })} />
          <select className={input} aria-label="Records handed over" value={draft.records_handed}
            onChange={(e) => setDraft({ records_handed: e.target.value })}>
            <option value="">Records handed over: not said</option>
            <option value="yes">Records handed over: yes</option>
            <option value="partly">Records handed over: partly</option>
            <option value="no">Records handed over: no</option>
          </select>
          <button type="button" className={button} data-testid="horse-stay-departure-save"
            disabled={factSubmit.working || !draft.actual_at}
            onClick={() => {
              const at = new Date(draft.actual_at);
              if (Number.isNaN(at.getTime())) return;
              factSubmit.submit(`${HOME}/${stay.id}/departure`, {
                actual_at: at.toISOString(), location: draft.location || null, departed_with: draft.departed_with || null,
                belongings_sent: draft.belongings_sent || null, records_handed: draft.records_handed || null,
              }, discard);
            }}>
            Record departure
          </button>
          {factSubmit.error ? (
            <p role="alert" className="text-[12px] text-equine-inkMuted">{factSubmit.error}
              {" "}<button type="button" className="underline" onClick={onReload}>Show the current record</button></p>
          ) : null}
        </fieldset>
      ) : null}
    </section>
  );
}

const ROLE_FOR_KIND = { records: "management", belongings: "care_staff", notes: "care_staff", access: "management", space: "care_staff", financial: "management" };

function FollowUp({ stay, userId, onSaved }) {
  const [adding, setAdding, discardAdd] = usePrivateDraft(`${userId}:${stay.id}:followup`,
    { kind: "records", description: "" }, "add");
  const add = useSubmit(`${userId}:${stay.id}:followup-add`, onSaved);
  const obligations = stay.obligations || [];
  return (
    <div className="space-y-2" data-testid="horse-stay-follow-up">
      <h3 className="text-[12px] text-equine-inkMuted">Follow-up {stay.open_obligations ? `(${stay.open_obligations} open)` : ""}</h3>
      {obligations.length ? (
        <ul className="grid gap-2">
          {obligations.map((ob) => <FollowUpRow key={`${ob.id}-${ob.rev}`} stay={stay} ob={ob} userId={userId} onSaved={onSaved} />)}
        </ul>
      ) : <p className="text-[12px] text-equine-inkMuted">No follow-up recorded.</p>}
      {stay.can_add_obligation ? (
        <div className="flex flex-wrap gap-2">
          <select className={`${input} max-w-[10rem]`} aria-label="Kind of follow-up" value={adding.kind}
            onChange={(e) => setAdding({ kind: e.target.value })}>
            {Object.keys(KIND_COPY).map((k) => <option key={k} value={k}>{KIND_COPY[k]}</option>)}
          </select>
          <input className={`${input} flex-1 min-w-[12rem]`} aria-label="What is outstanding" placeholder="What is outstanding"
            maxLength={500} value={adding.description} data-testid="horse-stay-follow-up-text"
            onChange={(e) => setAdding({ description: e.target.value })} />
          <button type="button" className={button} disabled={add.working || !adding.description.trim()} data-testid="horse-stay-follow-up-add"
            onClick={() => add.submit(`${HOME}/${stay.id}/obligations`, {
              kind: adding.kind, description: adding.description.trim(), responsible_role: ROLE_FOR_KIND[adding.kind],
            }, discardAdd)}>Add follow-up</button>
          {add.error ? <p role="alert" className="text-[12px] text-equine-inkMuted">{add.error}</p> : null}
        </div>
      ) : null}
    </div>
  );
}

function FollowUpRow({ stay, ob, userId, onSaved }) {
  const key = `${userId}:${stay.id}:${ob.id}`;
  const [draft, setDraft, discard] = usePrivateDraft(key, { status: "", text: "" }, ob.rev);
  const save = useSubmit(key, onSaved);
  const needsText = draft.status === "resolved" || draft.status === "waived";
  return (
    <li className="rounded border border-equine-silver/10 p-2 text-[12px] space-y-1" data-testid={`horse-stay-follow-up-${ob.id}`}>
      <div className="flex justify-between gap-2">
        <span className="text-equine-inkMuted">{KIND_COPY[ob.kind] || ob.kind}: {ob.description}</span>
        <span className="text-equine-inkMuted">{OB_STATUS[ob.status] || ob.status} · {ROLE_COPY[ob.responsible_role]}</span>
      </div>
      {ob.disposition ? <p className="text-equine-inkMuted">Settled: {ob.disposition}</p> : null}
      {ob.reason ? <p className="text-equine-inkMuted">Not needed: {ob.reason}</p> : null}
      {ob.kind === "financial" ? <p className="text-equine-inkMuted">Recording this settles or refunds nothing.</p> : null}
      {ob.can_update ? (
        <div className="flex flex-wrap gap-2">
          <select className={`${input} max-w-[12rem]`} aria-label={`Status of follow-up: ${ob.description}`} value={draft.status}
            data-testid={`horse-stay-follow-up-status-${ob.id}`} onChange={(e) => setDraft({ status: e.target.value })}>
            <option value="">Keep as it is</option>
            {ob.allowed_statuses.map((st) => <option key={st} value={st}>{OB_STATUS[st] || st}</option>)}
          </select>
          {needsText ? (
            <input className={`${input} flex-1 min-w-[12rem]`} maxLength={draft.status === "resolved" ? 1000 : 500}
              aria-label={draft.status === "resolved" ? "How it was settled" : "Why it is no longer needed"}
              placeholder={draft.status === "resolved" ? "How it was settled" : "Why it is no longer needed"}
              value={draft.text} data-testid={`horse-stay-follow-up-text-${ob.id}`} onChange={(e) => setDraft({ text: e.target.value })} />
          ) : null}
          <button type="button" className={button} disabled={save.working || !draft.status || (needsText && !draft.text.trim())}
            data-testid={`horse-stay-follow-up-save-${ob.id}`} aria-label={`Save follow-up: ${ob.description}`}
            onClick={() => save.submit(`${HOME}/${stay.id}/obligations/${ob.id}`, {
              rev: ob.rev, status: draft.status,
              ...(draft.status === "resolved" ? { disposition: draft.text.trim() } : {}),
              ...(draft.status === "waived" ? { reason: draft.text.trim() } : {}),
            }, discard)}>Save</button>
          {save.error ? <p role="alert" className="text-equine-inkMuted">{save.error}</p> : null}
        </div>
      ) : null}
    </li>
  );
}

function FinishPanel({ stay, userId, onSaved }) {
  const key = `${userId}:${stay.id}:finish`;
  const [draft, setDraft, discard] = usePrivateDraft(key, { reason: "" }, "finish");
  const finish = useSubmit(key, onSaved);
  const noun = stay.kind === "departure" ? "departure" : "arrival";
  const happened = Boolean(stay[noun]);
  return (
    <section className="space-y-2" data-testid="horse-stay-finish">
      <p className="text-[12px] text-equine-inkMuted">
        {happened ? "Closing keeps anything still open listed and open; it completes and settles nothing."
          : `If this ${noun} is not going to happen, cancel it with a reason.`}
      </p>
      {!happened ? (
        <input className={input} aria-label="Reason for cancelling" placeholder="Reason for cancelling" maxLength={500}
          value={draft.reason} onChange={(e) => setDraft({ reason: e.target.value })} data-testid="horse-stay-cancel-reason" />
      ) : null}
      <button type="button" className={button} disabled={finish.working || (!happened && !draft.reason.trim())}
        data-testid="horse-stay-finish-submit"
        onClick={() => finish.submit(`${HOME}/${stay.id}/finish`, {
          version: stay.version, outcome: happened ? "closed" : "cancelled", ...(happened ? {} : { reason: draft.reason.trim() }),
        }, discard)}>
        {happened ? `Close this ${noun}` : `Cancel this ${noun}`}
      </button>
      {finish.error ? <p role="alert" className="text-[12px] text-equine-inkMuted">{finish.error}</p> : null}
    </section>
  );
}
