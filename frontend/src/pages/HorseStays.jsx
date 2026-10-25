import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { api, fmtDate } from "../lib/api";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { useAuth } from "../context/AuthContext";
import { useArrivalsAvailable } from "../lib/arrivalsCapability";

// FF-12 arrival checklists. One case per arrival; each person sees the items
// their roles allow, once. The server decides every permission; this page
// only shows what the server says this person may do.

const HOME = "/horse-stays";

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

// One stable id per intended change, kept for this browser tab, so a retry
// after a lost response repeats the same change instead of making a new one.
function useAttemptId(key) {
  const [id, setId] = useState(() => {
    let stored = null;
    try { stored = window.sessionStorage.getItem(key); } catch (_) { /* storage unavailable */ }
    const value = stored || `${key.replace(/[^A-Za-z0-9_-]/g, "-").slice(0, 80)}-${Date.now().toString(36)}`;
    try { window.sessionStorage.setItem(key, value); } catch (_) { /* storage unavailable */ }
    return value;
  });
  const clear = () => {
    try { window.sessionStorage.removeItem(key); } catch (_) { /* storage unavailable */ }
    setId(`${key.replace(/[^A-Za-z0-9_-]/g, "-").slice(0, 80)}-${Date.now().toString(36)}`);
  };
  return [id, clear];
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
};

const ROLE_COPY = { owner: "Owner", management: "Management", care_staff: "Care staff", trainer: "Trainer" };

const button = "min-h-11 text-[11px] tracking-[0.18em] uppercase border border-equine-silver/20 text-equine-platinum/70 hover:text-equine-silver hover:bg-equine-silver/10 px-4 py-2 rounded disabled:opacity-40";
const input = "w-full rounded bg-equine-black/40 border border-equine-silver/20 p-2 text-[13px] text-equine-platinum/85";

// Horse → Arrival & departure. Hidden where the feature is off.
export function ArrivalEntryLink({ horseId }) {
  const available = useArrivalsAvailable();
  const location = useLocation();
  if (!available || !horseId) return null;
  return (
    <Link to={`${HOME}?horse_id=${encodeURIComponent(horseId)}`} state={{ from: `${location.pathname}${location.search}` }}
      data-testid="horse-arrival-departure-link" className="text-equine-lilac underline underline-offset-4 text-[13px]">
      Arrival &amp; departure
    </Link>
  );
}

function Unavailable({ message }) {
  return (
    <div className="max-w-2xl mx-auto px-4 py-10 space-y-3" data-testid="horse-stays-unavailable">
      <p className="text-equine-platinum/75">{message}</p>
      <Link to={HOME} className="text-equine-lilac">Arrivals and departures</Link>
    </div>
  );
}

// A private draft of a form, kept in this browser for this person and case
// only. It is restored when the form reopens and is never submitted on its own.
export function usePrivateDraft(key, initial) {
  const [value, setValue] = useState(() => {
    try {
      const saved = window.localStorage.getItem(key);
      return saved ? { ...initial, ...JSON.parse(saved) } : initial;
    } catch (_) {
      return initial;
    }
  });
  const update = (patch) => setValue((current) => {
    const next = { ...current, ...patch };
    try { window.localStorage.setItem(key, JSON.stringify(next)); } catch (_) { /* storage unavailable */ }
    return next;
  });
  const discard = () => {
    try { window.localStorage.removeItem(key); } catch (_) { /* storage unavailable */ }
    setValue(initial);
  };
  return [value, update, discard];
}

export function HorseStaysList() {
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
    setParams(next);
  };

  if (state.off) return <Unavailable message="Arrival and departure checklists are not available here." />;
  const cameFrom = typeof location.state?.from === "string" && location.state.from.startsWith("/")
    && !location.state.from.startsWith(HOME) ? location.state.from : null;

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="horse-stays-page">
      {cameFrom ? (
        <Link to={cameFrom} data-testid="horse-stays-back" className="inline-flex items-center gap-2 text-equine-platinum/70 hover:text-equine-ivory">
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
          ["departure", "open", "Departures"]].map(([k, s, label]) => (
          <button key={label} type="button" className={button} aria-pressed={kind === k && status === s}
            data-testid={`horse-stays-filter-${k}-${s}`} onClick={() => setFilter({ kind: k, status: s })}>
            {label}
          </button>
        ))}
        {horseId ? (
          <button type="button" className={button} onClick={() => setFilter({ horse_id: "" })}>All horses</button>
        ) : null}
      </div>
      {state.loading ? <p className="text-equine-platinum/55">Loading…</p> : null}
      {state.error && !state.loading ? <p role="alert" className="text-equine-platinum/75">{state.error}</p> : null}
      {!state.loading && !state.error && !state.items.length ? (
        <p className="text-equine-platinum/65" data-testid="horse-stays-empty">
          {kind === "departure" ? "Departure planning is not available yet." : "Nothing here."}
        </p>
      ) : null}
      <ul className="grid gap-3">
        {state.items.map((stay) => (
          <li key={stay.id}>
            <Link to={`${HOME}/${stay.id}`} state={{ from: `${location.pathname}${location.search}` }}
              data-testid={`horse-stay-row-${stay.id}`}
              className="block rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 hover:bg-equine-silver/5">
              <div className="text-equine-silver font-serif text-lg">{stay.horse_name || stay.horse_id}</div>
              <div className="text-[12px] text-equine-platinum/60 mt-1">
                {stay.arrival ? `Arrived ${fmtDate(stay.arrival.actual_at)}`
                  : stay.expected_date ? `Expected ${stay.expected_date}` : "Arrival date not set"}
                {stay.readiness ? ` · ${stay.readiness.settled} of ${stay.readiness.total} ready` : ""}
              </div>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ItemRow({ stay, item, userId, onSaved }) {
  const [draft, setDraft, discard] = usePrivateDraft(`hst-item:${userId}:${stay.id}:${item.key}`,
    { status: item.status, reason: "", note: item.note || "", suggested_date: item.suggested_date || "" });
  const [attemptId, clearAttempt] = useAttemptId(`hst-item-${stay.id}-${item.key}-${item.rev}`);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const [current, setCurrent] = useState(null);

  const save = async () => {
    setWorking(true);
    setError(null);
    const body = { request_id: attemptId, rev: item.rev };
    if (draft.status !== item.status) Object.assign(body, { status: draft.status, reason: draft.reason || null });
    if ((draft.note || "") !== (item.note || "")) body.note = draft.note;
    if (item.suggested_date && draft.suggested_date && draft.suggested_date !== item.suggested_date) {
      body.suggested_date = draft.suggested_date;
    }
    try {
      const response = await api.post(`${HOME}/${stay.id}/items/${item.key}`, body);
      discard();
      clearAttempt();
      onSaved(response.data);
    } catch (e) {
      setCurrent(e?.response?.data?.detail?.current || null);
      setError(errorText(e, "Not saved. Your entry is kept here; check the item and try again."));
    } finally {
      setWorking(false);
    }
  };

  const changed = draft.status !== item.status || (draft.note || "") !== (item.note || "")
    || (item.suggested_date && draft.suggested_date !== item.suggested_date);
  const needsReason = ["not_applicable", "skipped"].includes(draft.status) && draft.status !== item.status;

  return (
    <li className="rounded border border-equine-silver/10 p-3 space-y-2" data-testid={`horse-stay-item-${item.key}`}>
      <div className="flex justify-between gap-3">
        <span className="text-equine-platinum/85 text-[13px]">{item.title}</span>
        <span className="text-equine-platinum/60 text-[12px]">{STATUS_COPY[item.status] || item.status}</span>
      </div>
      <div className="text-[12px] text-equine-platinum/55">
        {ROLE_COPY[item.responsible_role]}
        {item.suggested_date ? ` · suggested ${item.suggested_date}` : ""}
        {item.reason ? ` · ${item.reason}` : ""}
      </div>
      {item.flags.map((flag) => (
        <p key={flag} className="text-[12px] text-equine-platinum/70">{FLAG_COPY[flag] || flag}</p>
      ))}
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
              onChange={(e) => setDraft({ suggested_date: e.target.value })} />
          ) : null}
          {needsReason ? (
            <input className={input} value={draft.reason} placeholder="Reason" aria-label="Reason" maxLength={500}
              data-testid={`horse-stay-reason-${item.key}`} onChange={(e) => setDraft({ reason: e.target.value })} />
          ) : null}
          <input className={input} value={draft.note} placeholder="Note (optional)" aria-label="Note" maxLength={1000}
            onChange={(e) => setDraft({ note: e.target.value })} />
          <button type="button" className={button} disabled={working || !changed || (needsReason && !draft.reason.trim())}
            data-testid={`horse-stay-save-${item.key}`} onClick={save}>
            {working ? "Saving…" : "Save"}
          </button>
        </div>
      ) : null}
      {error ? <p role="alert" className="text-[12px] text-equine-platinum/85">{error}</p> : null}
      {current ? (
        <p className="text-[12px] text-equine-platinum/70" data-testid={`horse-stay-current-${item.key}`}>
          Now: {STATUS_COPY[current.status] || current.status}{current.note ? ` · ${current.note}` : ""}.
          Reload to review it; your entry is kept.
        </p>
      ) : null}
    </li>
  );
}

function ArrivalForm({ stay, userId, onSaved }) {
  const [draft, setDraft, discard] = usePrivateDraft(`hst-arrival:${userId}:${stay.id}`,
    { actual_at: "", location: "", observations: "", belongings_received: "" });
  const [attemptId, clearAttempt] = useAttemptId(`hst-arrival-${stay.id}`);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const open = stay.stages.flatMap((s) => s.items).filter((i) => i.stage === "pre_arrival" && i.status !== "done"
    && i.status !== "not_applicable");

  const save = async () => {
    setWorking(true);
    setError(null);
    try {
      const response = await api.post(`${HOME}/${stay.id}/arrival`, {
        request_id: attemptId, version: stay.version, actual_at: new Date(draft.actual_at).toISOString(),
        location: draft.location, observations: draft.observations || null,
        belongings_received: draft.belongings_received || null,
      });
      discard();
      clearAttempt();
      onSaved(response.data);
    } catch (e) {
      setError(errorText(e, "Not saved. Your entry is kept here; try again."));
    } finally {
      setWorking(false);
    }
  };

  return (
    <fieldset className="rounded border border-equine-silver/20 p-3 space-y-2" data-testid="horse-stay-arrival-form">
      <legend className="text-[13px] text-equine-platinum/85">Record the arrival</legend>
      <p className="text-[12px] text-equine-platinum/60">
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
      {error ? <p role="alert" className="text-[12px] text-equine-platinum/85">{error}</p> : null}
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
  const back = useMemo(() => (typeof location.state?.from === "string" && location.state.from.startsWith(HOME)
    ? location.state.from : HOME), [location.state]);

  const load = useCallback(() => {
    api.get(`${HOME}/${stayId}`)
      .then((response) => { setStay(response.data); setMissing(false); })
      .catch((e) => {
        if (e?.response?.status === 404) setMissing(true);
        else setError(errorText(e, "Could not load this arrival."));
      });
  }, [stayId]);
  useEffect(load, [load]);

  if (missing) return <Unavailable message="This arrival is not available to you." />;
  if (error) return <div className="p-6 text-equine-platinum/75" role="alert">{error}</div>;
  if (!stay) return <div className="p-6 text-equine-platinum/55">Loading…</div>;

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="horse-stay-page">
      <button type="button" onClick={() => navigate(back)} data-testid="horse-stay-back"
        className="inline-flex items-center gap-2 text-equine-platinum/70 hover:text-equine-ivory">
        <ArrowLeft className="w-4 h-4" /> Back
      </button>
      <header className="space-y-1">
        <div className="label-eyebrow"><FeatureHomeTitle>Arrivals and departures</FeatureHomeTitle></div>
        <h1 className="text-3xl font-serif text-equine-silver">{stay.horse_name || stay.horse_id}: arrival</h1>
        <p className="text-[12px] text-equine-platinum/60">
          You see this as {stay.my_roles.map((r) => ROLE_COPY[r]).join(" and ")}.
          {stay.status !== "open" ? ` This arrival is ${stay.status}.` : ""}
        </p>
      </header>
      {stay.readiness ? (
        <section className="text-[12px] text-equine-platinum/70" data-testid="horse-stay-readiness">
          {stay.readiness.settled} of {stay.readiness.total} ready before arrival. {stay.readiness.meaning}
        </section>
      ) : null}
      {stay.arrival ? (
        <section className="rounded border border-equine-silver/10 p-3 text-[13px] text-equine-platinum/80" data-testid="horse-stay-arrival">
          Arrived {fmtDate(stay.arrival.actual_at)} ({stay.arrival.local_date}) at {stay.arrival.location}, received by {stay.arrival.received_by_name}.
          {stay.arrival.observations ? <p className="mt-1">Observed: {stay.arrival.observations}</p> : null}
          {stay.arrival.belongings_received ? <p className="mt-1">Belongings: {stay.arrival.belongings_received}</p> : null}
        </section>
      ) : stay.can_record_arrival ? <ArrivalForm stay={stay} userId={userId} onSaved={setStay} /> : null}
      {stay.stages.map((stage) => (
        <section key={stage.stage} className="space-y-2">
          <h2 className="label-eyebrow">{STAGE_COPY[stage.stage] || stage.stage}</h2>
          <ul className="grid gap-2">
            {stage.items.map((item) => (
              <ItemRow key={`${item.key}-${item.rev}`} stay={stay} item={item} userId={userId} onSaved={setStay} />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
