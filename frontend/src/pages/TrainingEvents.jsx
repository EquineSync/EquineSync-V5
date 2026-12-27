import { isMinorAccount, riderAgeUnknown } from "../lib/billingAccess";
import React, { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { activeBarn, api } from "../lib/api";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { useAuth } from "../context/AuthContext";
import { TRAINING_EVENT_ROLES, useTrainingEventCapabilities, useTrainingEventsAvailable } from "../lib/trainingEventsCapability";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import { CancelPanel, ReadinessPanel, RideTimesPanel } from "./TrainingEventPanels";

// FF-17 training events: blank or template events, divisions with optional
// caps and waitlists, and one entry per rider-horse pair per division. The
// server decides every permission and every admission; this page only shows
// what the server returns and sends what the person chose.

const HOME = "/training-events";
// Mirrors the server: training:write (admin, barn manager, trainer) manages;
// training:read owners and guardians see their own riders. So does a guardian
// whose login's role holds neither, for the riders whose events they decide.
export const STAFF_ROLES = ["admin", "barn_manager", "trainer"];
const ATTEMPT_PREFIX = "tev-attempt:";

const STATE_LABEL = { interested: "Interested", entered: "Entered", waitlisted: "Waitlisted", withdrawn: "Withdrawn",
  requested: "Waiting for guardian", awaiting_trainer: "Waiting for trainer" };
const CONFIRMATION_LABEL = { not_recorded: "Show office: not recorded", confirmed: "Show office: confirmed", declined: "Show office: declined" };
const STATUS_ACTIONS = { draft: [["open", "Open for Entries"]], open: [["closed", "Close Entries"]], closed: [["open", "Reopen Entries"]], cancelled: [] };

const rideText = (ride) => (ride?.at ? ` · rides ${ride.at.replace("T", " ")}${ride.ring ? ` ${ride.ring}` : ""}${ride.source_version ? ` (${ride.source_version})` : ""}` : "");

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

const store = {
  get(key) { try { return JSON.parse(window.sessionStorage.getItem(key) || "null"); } catch (_) { return null; } },
  set(key, value) { try { window.sessionStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* storage unavailable */ } },
  remove(key) { try { window.sessionStorage.removeItem(key); } catch (_) { /* storage unavailable */ } },
};

export function clearPrivateEventWork() {
  try {
    Object.keys(window.sessionStorage).filter((key) => key.startsWith(ATTEMPT_PREFIX))
      .forEach((key) => window.sessionStorage.removeItem(key));
  } catch (_) { /* storage unavailable */ }
  return true;
}
registerRecoveryLifecycle({ seal: async () => clearPrivateEventWork() });

// The same intended change sent again (after a lost response) reuses its id,
// so the server applies it once; a different change gets a new id.
export function attemptId(key, body) {
  const fingerprint = JSON.stringify(body);
  const saved = store.get(ATTEMPT_PREFIX + key);
  if (saved && saved.body === fingerprint) return saved.id;
  const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  store.set(ATTEMPT_PREFIX + key, { id, body: fingerprint });
  return id;
}
const attemptDone = (key) => store.remove(ATTEMPT_PREFIX + key);

export async function send(key, method, url, body) {
  const request_id = attemptId(key, body);
  try {
    const response = await api[method](url, { request_id, ...body });
    attemptDone(key);
    return response.data;
  } catch (err) {
    // A definite refusal is a known outcome: a corrected retry is a new change.
    // A lost response or server error keeps the id, so a resend applies once.
    const status = err?.response?.status;
    if (status >= 400 && status < 500) attemptDone(key);
    throw err;
  }
}

function Unavailable({ available }) {
  if (available === null) return <p className="text-sm text-muted-foreground">Checking whether training events are available…</p>;
  return <p className="text-sm text-muted-foreground">Training events are not switched on in this environment.</p>;
}

const emptyDivision = () => ({ name: "", capacity: "", waitlist: false });

function NewEventForm({ templates, onCreated }) {
  const [form, setForm] = useState({ title: "", kind: "show", discipline: "", start_date: "", end_date: "", location: "", template: "" });
  const [divisions, setDivisions] = useState([emptyDivision()]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));
  const chosen = templates.find((t) => t.id === form.template);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError("");
    const body = { title: form.title, kind: form.kind, discipline: form.discipline || null, start_date: form.start_date || null,
      end_date: form.end_date || null, location: form.location || null };
    if (chosen) Object.assign(body, { template_id: chosen.id, template_version: chosen.version });
    else body.divisions = divisions.filter((d) => d.name.trim()).map((d) => ({
      name: d.name.trim(), capacity: d.capacity === "" ? null : Number(d.capacity), waitlist: d.waitlist }));
    try {
      onCreated(await send("new-event", "post", HOME, body));
    } catch (err) {
      setError(errorText(err, "The event was not created."));
    } finally { setBusy(false); }
  };

  return (
    <form onSubmit={submit} className="space-y-2 border rounded p-3" aria-label="New Event">
      <h3 className="font-semibold">New Event</h3>
      <label className="block">Title<input value={form.title} onChange={set("title")} maxLength={200} required /></label>
      <label className="block">Start from
        <select value={form.template} onChange={set("template")}>
          <option value="">Blank event</option>
          {templates.map((t) => <option key={t.id} value={t.id}>Template: {t.name}</option>)}
        </select>
      </label>
      <label className="block">Kind
        <select value={form.kind} onChange={set("kind")}>
          {["show", "clinic", "schooling", "other"].map((k) => <option key={k} value={k}>{k}</option>)}
        </select>
      </label>
      <label className="block">Discipline<input value={form.discipline} onChange={set("discipline")} maxLength={100} /></label>
      <label className="block">Start date<input type="date" value={form.start_date} onChange={set("start_date")} /></label>
      <label className="block">End date<input type="date" value={form.end_date} onChange={set("end_date")} /></label>
      <label className="block">Location<input value={form.location} onChange={set("location")} maxLength={200} /></label>
      {chosen ? <p className="text-sm">Divisions and sections come from the template. Its people, dates and notes are never copied.</p> : (
        <fieldset>
          <legend>Divisions</legend>
          {divisions.map((d, i) => (
            <div key={i} className="flex gap-2">
              <label>Division name<input value={d.name} onChange={(e) => setDivisions((all) => all.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))} /></label>
              <label>Cap<input type="number" min={1} value={d.capacity} onChange={(e) => setDivisions((all) => all.map((x, j) => (j === i ? { ...x, capacity: e.target.value } : x)))} /></label>
              <label><input type="checkbox" checked={d.waitlist} onChange={(e) => setDivisions((all) => all.map((x, j) => (j === i ? { ...x, waitlist: e.target.checked } : x)))} />Waitlist</label>
            </div>
          ))}
          <button type="button" onClick={() => setDivisions((all) => [...all, emptyDivision()])}>Add Division</button>
        </fieldset>
      )}
      {error && <p role="alert">{error}</p>}
      <button type="submit" disabled={busy || !form.title.trim()}>Create Draft Event</button>
    </form>
  );
}

export function TrainingEventsList() {
  const { user } = useAuth();
  const available = useTrainingEventsAvailable(true);
  const staff = STAFF_ROLES.includes(user?.role);
  const navigate = useNavigate();
  const [events, setEvents] = useState(null);
  const [templates, setTemplates] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!available) return undefined;
    let live = true;
    api.get(HOME).then((r) => { if (live) setEvents(r.data.items || []); })
      .catch((e) => { if (live) setError(errorText(e, "Events could not be loaded.")); });
    if (staff) api.get("/training-event-templates").then((r) => { if (live) setTemplates(r.data.items || []); }).catch(() => {});
    return () => { live = false; };
  }, [available, staff]);

  return (
    <div className="space-y-4">
      <FeatureHomeTitle title="Training Events" />
      {!available ? <Unavailable available={available} /> : (
        <>
          {staff && <NewEventForm templates={templates} onCreated={(event) => navigate(`${HOME}/${event.id}`)} />}
          {error && <p role="alert">{error}</p>}
          {events && events.length === 0 && <p>No events yet.</p>}
          <ul>
            {(events || []).map((event) => (
              <li key={event.id} className="border rounded p-2 my-1">
                <Link to={`${HOME}/${event.id}`}>{event.title}</Link>{" "}
                <span>{event.status}</span>{event.start_date && <span> · {event.start_date}</span>}
                <span> · {event.entered_total} entered</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

const entryName = (entry) => `${entry.rider_name}${entry.horse_name ? ` on ${entry.horse_name}` : ""}`;

// A guardian's review of a waiting request. The server says whose it is (entry.can_review), whatever their login's role.
function RequestReview({ event, entry, onChanged, reload, setError }) {
  const [division, setDivision] = useState(entry.division_id);
  const [busy, setBusy] = useState(false);
  const who = entryName(entry);
  const decide = async (decision) => {
    setError(""); setBusy(true);
    const body = { version: entry.version, decision, ...(decision === "approve" && division !== entry.division_id ? { division_id: division } : {}) };
    try { onChanged(await send(`${entry.id}:guardian-${decision}`, "post", `${HOME}/${event.id}/entries/${entry.id}/guardian-review`, body)); }
    catch (err) { setError(errorText(err, "Your review was not saved.")); reload(); }
    finally { setBusy(false); }
  };
  return (
    <div className="flex gap-2 flex-wrap">
      <label>Division for {who}<select value={division} onChange={(e) => setDivision(e.target.value)}>
        {event.divisions.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </select></label>
      <button type="button" disabled={busy} aria-label={`Approve request for ${who}`} onClick={() => decide("approve")}>Approve</button>
      <button type="button" disabled={busy} aria-label={`Decline request for ${who}`} onClick={() => decide("decline")}>Decline</button>
    </div>
  );
}

function EntryRow({ event, entry, onChanged, setError, reload }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const who = entryName(entry);
  const base = `${HOME}/${event.id}/entries/${entry.id}`;
  const act = async (key, path, body) => {
    setError(""); setBusy(true);
    try { onChanged(await send(`${entry.id}:${key}`, "post", `${base}/${path}`, { version: entry.version, ...body })); }
    catch (err) { setError(errorText(err, "That change was not saved.")); reload(); }
    finally { setBusy(false); }
  };
  return (
    <li className="border rounded p-2 my-1" data-testid={`entry-${entry.id}`}>
      <span>{who}</span>{" — "}
      <span>{STATE_LABEL[entry.state] || entry.state}{entry.state === "waitlisted" ? ` #${entry.waitlist_position}` : ""}</span>
      {entry.state === "entered" && <span> · {CONFIRMATION_LABEL[entry.confirmation?.state] || ""}</span>}
      <span>{rideText(entry.ride_time)}</span>
      {entry.guardian_authority_current === false && (
        <p role="status">This rider is a minor whose guardian authority or event consent has been withdrawn. Review this place.</p>
      )}
      {entry.can_review && <RequestReview key={entry.version} event={event} entry={entry} onChanged={onChanged} reload={reload} setError={setError} />}
      <div className="flex gap-2 flex-wrap">
        {["interested", "waitlisted", "awaiting_trainer"].includes(entry.state) && (
          <button type="button" disabled={busy} aria-label={`Admit ${who}`} onClick={() => act("admit", "admit", {})}>Admit</button>
        )}
        {entry.state === "entered" && ["confirmed", "declined"].map((state) => (
          <button key={state} type="button" disabled={busy} aria-label={`Record show office ${state} for ${who}`}
            onClick={() => act(`confirm-${state}`, "confirmation", { state })}>Record show office {state}</button>
        ))}
        {entry.state !== "withdrawn" && (
          <>
            <label>Withdrawal reason<input aria-label={`Withdrawal reason for ${who}`} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} /></label>
            <button type="button" disabled={busy || !reason.trim()} aria-label={`Withdraw ${who}`} onClick={() => act("withdraw", "withdraw", { reason })}>Withdraw</button>
          </>
        )}
      </div>
    </li>
  );
}

// actsFor: the riders to offer, given for a login whose role's own rider list isn't theirs to ask for (a barn owner's
// is the whole barn, a provider's is empty).
function RequestEntryForm({ event, onChanged, reload, userId, actsFor }) {
  const [listed, setRiders] = useState([]);
  const riders = actsFor || listed;
  const [horses, setHorses] = useState([]);
  const [form, setForm] = useState({ rider_id: "", horse_id: "", division_id: event.divisions[0]?.id || "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    if (!actsFor) api.get("/riders").then((r) => { if (live) setRiders(Array.isArray(r.data) ? r.data : r.data?.items || []); })
      .catch(() => { if (live) setError("Your riders could not be loaded."); });
    // A family may name only a horse it owns (the server enforces this too).
    api.get("/horses").then((r) => {
      const rows = Array.isArray(r.data) ? r.data : r.data?.items || [];
      if (live) setHorses(rows.filter((h) => userId && h.owner_id === userId));
    }).catch(() => {});
    return () => { live = false; };
  }, [userId, actsFor]);
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));
  const submit = async (e) => {
    e.preventDefault(); setError(""); setBusy(true);
    const body = { ...form, horse_id: form.horse_id || null };
    try { onChanged(await send(`${event.id}:request`, "post", `${HOME}/${event.id}/entry-requests`, body)); }
    catch (err) { setError(errorText(err, "The request was not sent.")); reload(); }
    finally { setBusy(false); }
  };
  return (
    <form onSubmit={submit} aria-label="Ask to Enter" className="space-y-2 border rounded p-3">
      <h3 className="font-semibold">Ask to Enter</h3>
      <p className="text-sm">A request holds no place. A rider under 18 needs their guardian's approval, and the trainer decides.</p>
      <label className="block">Rider<select value={form.rider_id} onChange={set("rider_id")} required>
        <option value="">Choose a rider</option>{riders.map((r) => <option key={r.id} value={r.id}>{r.full_name || r.name}</option>)}
      </select></label>
      <label className="block">Horse<select value={form.horse_id} onChange={set("horse_id")}>
        <option value="">Trainer will choose</option>{horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
      </select></label>
      <label className="block">Division<select value={form.division_id} onChange={set("division_id")} required>
        {event.divisions.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </select></label>
      {error && <p role="alert">{error}</p>}
      <button type="submit" disabled={busy || !form.rider_id || !form.division_id}>Send Request</button>
    </form>
  );
}

function MyEntryRow({ event, entry, onChanged, reload, setError }) {
  return (
    <li>
      {entryName(entry)} — {STATE_LABEL[entry.state] || entry.state}{entry.state === "waitlisted" ? ` #${entry.waitlist_position}` : ""}{rideText(entry.ride_time)}
      {entry.can_review && <RequestReview event={event} entry={entry} onChanged={onChanged} reload={reload} setError={setError} />}
    </li>
  );
}

function AddEntryForm({ event, onChanged, reload }) {
  const [riders, setRiders] = useState([]);
  const [horses, setHorses] = useState([]);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ rider_id: "", horse_id: "", division_id: event.divisions[0]?.id || "", intent: "enter" });
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api.get("/riders").then((r) => { if (live) setRiders(Array.isArray(r.data) ? r.data : r.data?.items || []); })
      .catch(() => { if (live) setError("Riders could not be loaded."); });
    api.get("/horses").then((r) => { if (live) setHorses(Array.isArray(r.data) ? r.data : r.data?.items || []); })
      .catch(() => { if (live) setError("Horses could not be loaded."); });
    return () => { live = false; };
  }, []);
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));
  const submit = async (e) => {
    e.preventDefault(); setError("");
    const body = { ...form, horse_id: form.horse_id || null };
    setBusy(true);
    try { onChanged(await send(`${event.id}:entry`, "post", `${HOME}/${event.id}/entries`, body)); }
    catch (err) { setError(errorText(err, "The entry was not saved.")); reload(); }
    finally { setBusy(false); }
  };
  return (
    <form onSubmit={submit} aria-label="Add entry" className="space-y-2 border rounded p-3">
      <h3 className="font-semibold">Add a Rider</h3>
      <label className="block">Rider<select value={form.rider_id} onChange={set("rider_id")} required>
        <option value="">Choose a rider</option>{riders.map((r) => <option key={r.id} value={r.id}>{r.full_name || r.name}</option>)}
      </select></label>
      <label className="block">Horse<select value={form.horse_id} onChange={set("horse_id")}>
        <option value="">No horse</option>{horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
      </select></label>
      <label className="block">Division<select value={form.division_id} onChange={set("division_id")} required>
        {event.divisions.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
      </select></label>
      <label className="block">Record as<select value={form.intent} onChange={set("intent")}>
        <option value="enter">Entry (takes a place or joins the waitlist)</option>
        <option value="interest">Interest only (holds no place)</option>
      </select></label>
      {error && <p role="alert">{error}</p>}
      <button type="submit" disabled={busy || !form.rider_id || !form.division_id}>Save Entry</button>
    </form>
  );
}

function Divisions({ event }) {
  if (!(event.divisions || []).length) return <p>No divisions yet.</p>;
  return (
    <table>
      <thead><tr><th>Division</th><th>Entered</th><th>Cap</th><th>Waitlist</th></tr></thead>
      <tbody>
        {event.divisions.map((d) => (
          <tr key={d.id}><td>{d.name}</td><td>{d.entered}</td><td>{d.capacity ?? "No cap"}</td>
            <td>{d.waitlist ? `${d.waitlisted} waiting` : "None"}</td></tr>
        ))}
      </tbody>
    </table>
  );
}

export function TrainingEventDetail() {
  const { user } = useAuth();
  const { eventId } = useParams();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  return <EventDetailWorkspace key={JSON.stringify([eventId, user?.id, barn, user?.role])} barn={barn} />;
}

function EventDetailWorkspace({ barn }) {
  const { eventId } = useParams();
  const { user } = useAuth();
  const switches = useTrainingEventCapabilities(true);
  const available = switches === null ? null : switches.available;
  const [event, setEvent] = useState(null);
  const [error, setError] = useState("");
  // FF-01-R010: the event read's own outcome, apart from action errors: loading, ready, missing (404) or failed.
  const [loadState, setLoadState] = useState("loading");
  const [templateName, setTemplateName] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    let live = true;
    api.get(`${HOME}/${eventId}`).then((r) => { if (live) { setEvent(r.data); setLoadState("ready"); } })
      .catch((e) => {
        if (!live) return;
        setEvent(null);
        if (e?.response?.status === 404) setLoadState("missing");
        else { setLoadState("failed"); setError(errorText(e, "This event could not be loaded.")); }
      });
    return () => { live = false; };
  }, [eventId]);
  useEffect(() => (available ? load() : undefined), [available, load]);

  const changed = (next) => { setEvent(next); setNote(""); };
  const status = async (target) => {
    setError("");
    try { changed(await send(`${event.id}:status:${target}`, "post", `${HOME}/${event.id}/status`, { version: event.version, status: target })); }
    catch (err) { setError(errorText(err, "The event was not changed.")); load(); }
  };
  const saveTemplate = async () => {
    setError("");
    try {
      await send(`${event.id}:template`, "post", `${HOME}/${event.id}/template`, { name: templateName });
      setNote("Saved as a template. Only the divisions, sections and caps were copied."); setTemplateName("");
    } catch (err) { setError(errorText(err, "The template was not saved.")); load(); }
  };

  if (!available) return <Unavailable available={available} />;
  return (
    <div className="space-y-4">
      <Link to={HOME}><ArrowLeft size={16} /> Training Events</Link>
      {!event && loadState === "loading" && <p role="status" data-testid="event-loading">Loading…</p>}
      {!event && loadState === "missing" && <p role="alert" data-testid="event-unavailable">This event is not available. It may have been removed, or you may not have access to it.</p>}
      {error && <p role="alert">{error}</p>}
      {!event && loadState === "failed" && (
        <button type="button" onClick={() => { setError(""); setLoadState("loading"); load(); }} data-testid="event-retry">Try Again</button>
      )}
      {note && <p role="status">{note}</p>}
      {event && (
        <>
          <h2 className="text-xl font-semibold">{event.title}</h2>
          {event.id === eventId && <nav className="flex flex-wrap gap-4" aria-label="Duties and results">
            <Link className="underline" to={HOME + "/" + encodeURIComponent(event.id) + "/duties"}>Duties and attendance</Link>
            {switches.results && <Link className="underline" to={HOME + "/" + encodeURIComponent(event.id) + "/results"}>Results and review</Link>}
          </nav>}
          <p>{event.status}{event.start_date ? ` · ${event.start_date}` : ""}{event.end_date && event.end_date !== event.start_date ? ` to ${event.end_date}` : ""}{event.location ? ` · ${event.location}` : ""}</p>
          <Divisions event={event} />
          {event.id === eventId && <nav className="flex flex-wrap gap-4" aria-label="Event planning">
            <Link className="underline" to={HOME + "/" + encodeURIComponent(event.id) + "/transport"}>Transport and stabling</Link>
            {!isMinorAccount(user) && !riderAgeUnknown(user) && <Link className="underline" to={HOME + "/" + encodeURIComponent(event.id) + "/costs"}>Event cost estimates</Link>}
            <Link className="underline" to={HOME + "/" + encodeURIComponent(event.id) + "/itinerary"}>Event itinerary</Link>
          </nav>}
          {event.can_manage ? (
            <>
              <div className="flex gap-2">
                {(STATUS_ACTIONS[event.status] || []).map(([target, label]) => <button key={target} type="button" onClick={() => status(target)}>{label}</button>)}
              </div>
              <CancelPanel event={event} onChanged={changed} allocationScope={user?.role === "trainer"
                ? { _expectedUser: user.id, _expectedBarn: barn } : undefined} />
              <p className="text-sm">Cancelling shows everything it touches first. It never refunds, reallocates or cancels transport by itself.</p>
              <p className="text-sm">Roster: {event.roster_visibility === "names_released" ? "names released to participants" : "participants see counts only"}.</p>
              {event.status === "open" && (event.divisions || []).length > 0 && <AddEntryForm event={event} onChanged={changed} reload={load} />}
              <h3 className="font-semibold">Entries</h3>
              {(event.entries || []).length === 0 ? <p>No entries yet.</p> : (
                <ul>{event.entries.map((entry) => <EntryRow key={entry.id} event={event} entry={entry} onChanged={changed} setError={setError} reload={load} />)}</ul>
              )}
              <p className="text-sm">A withdrawal frees a place but admits nobody automatically. Admit the first waitlisted pair yourself.</p>
              <ReadinessPanel event={event} staff onChanged={load} />
              {["open", "closed"].includes(event.status) && <RideTimesPanel event={event} onApplied={load} />}
              <label>Template name<input value={templateName} onChange={(e) => setTemplateName(e.target.value)} maxLength={100} /></label>
              <button type="button" disabled={!templateName.trim()} onClick={saveTemplate}>Save Structure as a Template</button>
            </>
          ) : (
            <>
              {event.status === "open" && (event.divisions || []).length > 0 && <RequestEntryForm event={event} onChanged={changed} reload={load} userId={user?.id}
                actsFor={TRAINING_EVENT_ROLES.includes(user?.role) ? undefined : switches.actsFor} />}
              <h3 className="font-semibold">Your Entries</h3>
              {(event.my_entries || []).length === 0 ? <p>None of your riders are on this event.</p> : (
                <ul>{event.my_entries.map((entry) => (
                  <MyEntryRow key={`${entry.id}:${entry.version}`} event={event} entry={entry} onChanged={changed} reload={load} setError={setError} />
                ))}</ul>
              )}
              <ReadinessPanel event={event} staff={false} onChanged={load} />
              {event.roster ? (
                <><h3 className="font-semibold">Entered Riders</h3>
                  <ul>{event.roster.map((row, i) => <li key={i}>{row.rider_name}{row.horse_name ? ` on ${row.horse_name}` : ""}</li>)}</ul></>
              ) : <p className="text-sm">The trainer has not released the names of other riders.</p>}
            </>
          )}
        </>
      )}
    </div>
  );
}
