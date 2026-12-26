import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, fmtDateTime } from "../lib/api";
import { isMergedHorse, withMergedHorses } from "../lib/ownerNeeded";
import { useAuth } from "../context/AuthContext";
import { careHelpAvailable, careHelpKnownAbsent, careHelpRefusal, LEAD_ROLES, MANAGEMENT_ROLES, SETTINGS } from "../lib/careHelp";

// FF-09-R006 / FF-41-R003: staff ask for help, record a direct contact, and barn leads follow each request
// (core/care_help.py). Every state shown is the server's. A notice in someone's inbox is said to be just that: nobody
// is said to have it until they acknowledge, nor to be handling it until they take it.

const REQUESTS = "/care-help/requests";
const MINE = "/care-help/requests/mine";   // G-078: the reader's own requests (core/care_help.my_requests)
const CONTACTS = "/care-help/contacts";
const RECIPIENT_ROLES = ["admin", "barn_manager", "trainer"];   // core/care_help.RECIPIENT_ROLES
const MAX_RECIPIENTS = 10;   // core/care_help.MAX_RECIPIENTS
const URGENCY = { routine: "Routine", urgent: "Urgent" };
const STATE = {
  pending_send: "Saved. Not yet confirmed as sent.",
  sent: "In the inbox of the people named. Nobody has said they have it yet.",
  acknowledged: "Seen",
  no_recipient: "Not sent: nobody current is set up to receive help requests.",
  delivery_failed: "Not confirmed for everyone: at least one inbox notice could not be written.",
};
const ATTEMPT = { written: "written to their inbox", already_written: "already in their inbox",
  failed: "could not be written", not_confirmed: "not confirmed" };
const CLOSURE = { resolved: "Resolved", no_longer_needed: "No longer needed" };

const button = "min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-silver/20 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-silver/10 px-4 py-2 rounded disabled:opacity-40";
const input = "w-full rounded bg-equine-black/40 border border-equine-silver/20 p-2 text-sm text-equine-inkMuted";
const card = "rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4";

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return "Some of these details were refused. Check them and try again.";
  return detail?.message || fallback;
};
// One id per intended record: sent again after a lost answer it is the same record, never a second one.
const newOperation = () => `help-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const localNow = () => {
  const d = new Date();
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
};
const names = (people) => (people || []).map((p) => p.name).filter(Boolean).join(", ");

// A form whose operation id changes with its content: a retry of the same details replays, changed details are new.
function useOperationForm(initial) {
  const [form, setForm] = useState(initial);
  const [operation, setOperation] = useState(newOperation);
  const set = (k) => (e) => { setForm((f) => ({ ...f, [k]: e.target.value })); setOperation(newOperation()); };
  const reset = () => { setForm(initial); setOperation(newOperation()); };
  return { form, set, reset, operation };
}

function HorseSelect({ value, onChange, horses, id }) {
  return (
    <select id={id} className={input} value={value} onChange={onChange} required>
      <option value="">Choose a horse</option>
      {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
    </select>
  );
}

function CloseForm({ requestId, onDone, testid }) {
  const [kind, setKind] = useState("resolved");
  const [outcome, setOutcome] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      const r = await api.post(`${REQUESTS}/${requestId}/close`, { kind, outcome });
      onDone(r.data, null);
    } catch (err) {
      setError(errorText(err, "The request could not be closed. Try again."));
      onDone(null, err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="grid gap-2" data-testid={testid} aria-label="Close the request">
      <select className={input} value={kind} onChange={(e) => setKind(e.target.value)} aria-label="How it ended">
        <option value="resolved">Resolved</option>
        <option value="no_longer_needed">No longer needed</option>
      </select>
      <textarea className={input} value={outcome} onChange={(e) => setOutcome(e.target.value)} required maxLength={1000}
        aria-label="What happened" placeholder="What happened" />
      {error ? <p role="alert" className="text-equine-inkMuted text-sm">{error}</p> : null}
      <div><button type="submit" className={button} disabled={busy || !outcome.trim()}>Close the request</button></div>
    </form>
  );
}

// What the server said after asking: who it reached, who to reach directly, and who to call while nobody has it.
// G-078: one of the reader's own requests, as the server answered it (core/care_help._answer), in Your Requests: the
// same words after a reload as right after asking, each only once its action is recorded. Management are never told
// to contact their manager.
function Answer({ answer, horseName, management, onClosed }) {
  const record = answer.record;
  return (
    <li className={`${card} grid gap-2 text-sm text-equine-inkMuted`} data-testid="care-help-answer">
      <div className="text-equine-inkMuted">{URGENCY[record.urgency] || record.urgency} · {horseName}</div>
      <p>{record.message}</p>
      <div data-testid="care-help-answer-state">{stateWords(record)}</div>
      {answer.direct_contact ? (
        <p data-testid="care-help-direct-contact">
          {answer.direct_contact.length
            ? `Not every inbox notice was confirmed written. Contact them directly: ${names(answer.direct_contact)}.`
            : management ? "Contact someone who can help directly, then record that contact below."
              : "Contact your manager directly, then record that contact below."}
        </p>
      ) : null}
      {answer.call_now ? (
        <p data-testid="care-help-call-now">
          Nobody has taken this yet.{answer.call_now.length ? ` Call or find: ${names(answer.call_now)}.` : ""}
          {answer.call_now_number?.tel ? (
            <> <a className="underline text-equine-ink" href={`tel:${answer.call_now_number.tel}`} data-testid="care-help-call-number">
              Call {answer.call_now_number.display}</a></>
          ) : null}
        </p>
      ) : null}
      {record.responsibility ? (
        <div data-testid="care-help-answer-responsibility">{handlingWords(record.responsibility)}</div>
      ) : null}
      {record.closure ? <p data-testid="care-help-answer-closure">{closureWords(record.closure)}</p> : (
        <>
          <p>Close it here when it is over. It stays in Your Requests until a day after it is closed.</p>
          <CloseForm requestId={record.id} testid="care-help-answer-close" onDone={(data) => data && onClosed(data)} />
        </>
      )}
    </li>
  );
}

function stateWords(record) {
  if (record.state === "acknowledged") {
    return `Seen by ${record.acknowledged_by?.name || "a recipient"}${record.acknowledged_at ? `, ${fmtDateTime(record.acknowledged_at)}` : ""}.`;
  }
  return STATE[record.state] || record.state;
}
// A refusal in the server's own words, then ours, with exactly one stop between them whatever the server ended with.
const thenSay = (refusal, next) => {
  const words = String(refusal).trim();
  return `${/[.!?]$/.test(words) ? words : `${words}.`} ${next}`;
};

function handlingWords(responsibility) {
  return `${responsibility.by?.name || "Someone"} is handling it, since ${fmtDateTime(responsibility.at)}.`;
}
function closureWords(closure) {
  return `${CLOSURE[closure.kind] || closure.kind}, by ${closure.by?.name || "someone"}, ${fmtDateTime(closure.at)}: ${closure.outcome}`;
}

// Barn leads read the barn's own setting (barn.on: null until a read has answered). Other staff cannot read it and learn
// it is off only from the server's refusal, so the form says so before they need it. A lead refused as off reads the
// setting again, and the refusal goes only when an answer to a read or save started after it says the setting is on;
// while none has, the refusal stays, and if a read fails the settings say they may be out of date.
function AskForHelp({ horses, lead, barn, seq, management, onRefusedOff, onAsked }) {
  const reads = lead && barn.on !== null;
  const barnOn = reads ? barn.on : null;
  const { form, set, reset, operation } = useOperationForm({ horse_id: "", urgency: "routine", message: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [refusedOff, setRefusedOff] = useState(null);
  // A lead's "off" refusal is stamped with the newest settings request started when it arrives (seq). Only an answer to
  // a request started after it, saying on, retires it, in the same render that shows that answer.
  const [offRefusal, setOffRefusal] = useState(null);
  const offStill = offRefusal && !(barn.on && barn.seq > offRefusal.seq);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError(null); setOffRefusal(null);
    try {
      const r = await api.post(REQUESTS, { operation_id: operation, ...form });
      onAsked(r.data);   // shown in Your Requests below
      reset();
    } catch (err) {
      if (err?.response?.data?.detail?.code === "need_help_off") {
        if (lead) { setOffRefusal({ text: err.response.data.detail.message, seq: seq.current }); onRefusedOff(); }   // the reread shows the off view
        else setRefusedOff(err.response.data.detail.message);
      } else setError(errorText(err, management ? "That did not go through. Try again, or contact someone who can help directly."
        : "That did not go through. Try again, or contact your manager directly."));
    } finally {
      setBusy(false);
    }
  };
  // After the newest read failed, "off" is what the last answer said; it may have changed since.
  const offNow = barnOn === false ? (management
    ? "Need Help is off for this barn. Turn it on in Need Help Settings below."
    : "Need Help is off for this barn; barn management turns it on. Contact your manager directly, then record that contact below.")
    : null;
  const off = offNow ? (barn.failed ? `${offNow} This may be out of date: the setting could not be read again.` : offNow)
    : lead ? null : refusedOff;
  if (lead && barn.on === null && !barn.failed) {
    return (
      <section className="space-y-3" data-testid="care-help-ask">
        <h2 className="text-xl font-serif text-equine-silver">Ask for Help</h2>
        <p className="text-sm text-equine-inkMuted">Checking whether Need Help is on for this barn…</p>
      </section>
    );
  }
  if (off) {
    return (
      <section className="space-y-3" data-testid="care-help-ask">
        <h2 className="text-xl font-serif text-equine-silver">Ask for Help</h2>
        <p className={`${card} text-sm text-equine-inkMuted`} data-testid="care-help-off">{off}</p>
      </section>
    );
  }
  return (
    <section className="space-y-3" data-testid="care-help-ask">
      <h2 className="text-xl font-serif text-equine-silver">Ask for Help</h2>
      {!reads ? (
        <p className="text-sm text-equine-inkMuted" data-testid="care-help-ask-note">
          {management
            ? "Barn management decides whether Need Help is on for this barn. If it is off, your request is refused: contact someone who can help directly, then record that contact below."
            : "Barn management decides whether Need Help is on for this barn. If it is off, your request is refused: contact your manager directly, then record that contact below."}
        </p>
      ) : null}
      <form onSubmit={submit} className={`${card} grid gap-3`}>
        <label className="grid gap-1 text-sm text-equine-inkMuted" htmlFor="care-help-horse">Horse
          <HorseSelect id="care-help-horse" value={form.horse_id} onChange={set("horse_id")} horses={horses} />
        </label>
        <label className="grid gap-1 text-sm text-equine-inkMuted">How soon
          <select className={input} value={form.urgency} onChange={set("urgency")} data-testid="care-help-urgency">
            <option value="routine">Routine</option>
            <option value="urgent">Urgent</option>
          </select>
        </label>
        <label className="grid gap-1 text-sm text-equine-inkMuted">What you need
          <textarea className={input} value={form.message} onChange={set("message")} required maxLength={1000}
            data-testid="care-help-message" />
        </label>
        {error || offRefusal ? (
          <p role="alert" className="text-equine-inkMuted text-sm" data-testid="care-help-ask-error">
            {error || (offStill ? (management
              ? "Need Help is off for this barn. Record the exception on the task and contact someone who can help directly, then record that contact."
              : offRefusal.text)
              : "Your last request was not sent. Need Help is on now: send it again.")}
          </p>
        ) : null}
        <div><button type="submit" className={button} disabled={busy || !form.horse_id || !form.message.trim()}
          data-testid="care-help-ask-send">Ask for help</button></div>
      </form>
    </section>
  );
}

// G-078 (CARE-WF-006): the reader's own requests as the server holds them now (GET /care-help/requests/mine): open
// ones, and those closed in the last day. A request asked or closed on this page shows at once with the server's
// answer, until a read started after it answers with that request; an older read's answer is dropped. While Need Help
// is off they still read and close. Nobody else's requests are here.
function YourRequests({ horseNames, management, latest }) {
  const [rows, setRows] = useState(null);   // the newest read's answers; null until a read has answered
  const [here, setHere] = useState({});     // answers given on this page that no later read has answered, by id
  const [error, setError] = useState(null);
  const reads = useRef(0);
  const load = useCallback(() => {
    const mine = ++reads.current;
    setError(null);
    api.get(MINE)
      .then((r) => {
        if (mine !== reads.current) return;
        const read = Array.isArray(r.data) ? r.data : [];
        const ids = new Set(read.map((a) => a.record?.id));
        setRows(read);
        setHere((h) => Object.fromEntries(Object.entries(h).filter(([id]) => !ids.has(id))));
      })
      .catch((e) => { if (mine === reads.current) setError(errorText(e, "Your requests could not be loaded.")); });
  }, []);
  useEffect(() => { load(); }, [load]);
  const keep = useCallback((data) => {
    if (data?.record?.id) setHere((h) => ({ ...h, [data.record.id]: data }));
    load();
  }, [load]);
  useEffect(() => { if (latest) keep(latest); }, [latest, keep]);
  const shown = useMemo(() => {
    const read = rows || [];
    const ids = new Set(read.map((a) => a.record?.id));
    const added = Object.values(here).filter((a) => !ids.has(a.record.id))
      .sort((a, b) => String(b.record.requested_at).localeCompare(String(a.record.requested_at)));
    return [...added, ...read.map((a) => here[a.record?.id] || a)];
  }, [rows, here]);
  return (
    <section className="space-y-3" data-testid="care-help-mine">
      <h2 className="text-xl font-serif text-equine-inkMuted">Your Requests</h2>
      {error ? (
        <div className="space-y-2">
          <p role="alert" className="text-equine-inkMuted" data-testid="care-help-mine-failed">{error}</p>
          <button type="button" className={button} onClick={load}>Try Again</button>
        </div>
      ) : null}
      {shown.length ? (
        <ul className="grid gap-3">
          {shown.map((a) => (
            <Answer key={a.record.id} answer={a} horseName={horseNames[a.record.horse_id] || "A horse"}
              management={management} onClosed={keep} />
          ))}
        </ul>
      ) : rows !== null ? <p className="text-equine-inkMuted" data-testid="care-help-mine-empty">No open help requests from you.</p>
        : !error ? <p role="status" className="text-equine-inkMuted">Loading your requests…</p> : null}
      {rows !== null && !error ? (
        <div><button type="button" className={button} onClick={load} data-testid="care-help-mine-again">Check Again</button></div>
      ) : null}
    </section>
  );
}

function DirectContact({ horses }) {
  const { form, set, reset, operation } = useOperationForm({ horse_id: "", method: "phone", contacted_name: "",
    contacted_at: localNow(), outcome: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError(null); setSaved(false);
    try {
      await api.post(CONTACTS, { operation_id: operation, ...form, contacted_at: new Date(form.contacted_at).toISOString() });
      setSaved(true);
      reset();
    } catch (err) {
      setError(errorText(err, "The contact could not be recorded. Try again."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="space-y-3" data-testid="care-help-contact">
      <h2 className="text-xl font-serif text-equine-silver">Record a Conversation</h2>
      <p className="text-sm text-equine-inkMuted">If you phoned or found someone yourself, record who, when and what happened.</p>
      <form onSubmit={submit} className={`${card} grid gap-3`}>
        <label className="grid gap-1 text-sm text-equine-inkMuted" htmlFor="care-contact-horse">Horse
          <HorseSelect id="care-contact-horse" value={form.horse_id} onChange={set("horse_id")} horses={horses} />
        </label>
        <label className="grid gap-1 text-sm text-equine-inkMuted">How
          <select className={input} value={form.method} onChange={set("method")} data-testid="care-contact-method">
            <option value="phone">By phone</option>
            <option value="in_person">In person</option>
          </select>
        </label>
        <label className="grid gap-1 text-sm text-equine-inkMuted">Who
          <input className={input} value={form.contacted_name} onChange={set("contacted_name")} required maxLength={120}
            data-testid="care-contact-who" />
        </label>
        <label className="grid gap-1 text-sm text-equine-inkMuted">When
          <input type="datetime-local" className={input} value={form.contacted_at} onChange={set("contacted_at")} required
            data-testid="care-contact-when" />
        </label>
        <label className="grid gap-1 text-sm text-equine-inkMuted">What happened
          <textarea className={input} value={form.outcome} onChange={set("outcome")} required maxLength={1000}
            data-testid="care-contact-outcome" />
        </label>
        {error ? <p role="alert" className="text-equine-inkMuted text-sm">{error}</p> : null}
        {saved ? <p role="status" className="text-equine-inkMuted text-sm" data-testid="care-contact-saved">Recorded.</p> : null}
        <div><button type="submit" className={button}
          disabled={busy || !form.horse_id || !form.contacted_name.trim() || !form.outcome.trim() || !form.contacted_at}
          data-testid="care-contact-save">Record it</button></div>
      </form>
    </section>
  );
}

function RequestCard({ row, horseName, me, management, onChanged }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const recipient = (row.recipients || []).some((r) => r.user_id === me);
  const open = !row.closure;
  const mayClose = open && (row.requested_by?.user_id === me || row.responsibility?.by?.user_id === me || management);
  const who = Object.fromEntries((row.recipients || []).map((r) => [r.user_id, r.name]));
  const act = async (path, done) => {
    setBusy(true); setNote(null);
    try {
      const r = await api.post(`${REQUESTS}/${row.id}/${path}`);
      setNote(done(r.data));
    } catch (err) {
      setNote(errorText(err, "That did not go through. Reload and try again."));
    } finally {
      setBusy(false);
      onChanged();
    }
  };
  return (
    <li className={`${card} grid gap-2 text-sm text-equine-inkMuted`} data-testid={`care-help-request-${row.id}`}>
      <div className="text-equine-silver">{URGENCY[row.urgency] || row.urgency} · {horseName}</div>
      <p>{row.message}</p>
      <div>Asked by {row.requested_by?.name || "a team member"}, {fmtDateTime(row.requested_at)}</div>
      <div data-testid="care-help-request-state">{stateWords(row)}</div>
      {(row.recipients || []).length ? <div>Recipients: {names(row.recipients)}</div> : null}
      {(row.delivery_attempts || []).length ? (
        <ul className="grid gap-1" data-testid="care-help-attempts" aria-label="Delivery attempts">
          {row.delivery_attempts.map((a, i) => (
            <li key={`${a.user_id}-${a.at}-${i}`}>
              {who[a.user_id] || "A recipient"}: in the app, {ATTEMPT[a.result] || a.result}, {fmtDateTime(a.at)}
            </li>
          ))}
        </ul>
      ) : null}
      {row.responsibility ? (
        <div data-testid="care-help-responsibility">{handlingWords(row.responsibility)}</div>
      ) : null}
      {row.closure ? <div data-testid="care-help-closure">{closureWords(row.closure)}</div> : null}
      {note ? <p role="status">{note}</p> : null}
      {open && recipient ? (
        <div className="flex flex-wrap gap-2">
          {!row.acknowledged_at ? (
            <button type="button" className={button} disabled={busy} data-testid="care-help-acknowledge"
              onClick={() => act("acknowledge", (d) => (d.record?.acknowledged_by && d.record.acknowledged_by.user_id !== me
                ? `Already seen by ${d.record.acknowledged_by.name || "another recipient"}.` : "Marked as seen."))}>I&apos;ve seen it</button>
          ) : null}
          {!row.responsibility ? (
            <button type="button" className={button} disabled={busy} data-testid="care-help-take"
              onClick={() => act("take", (d) => (d.taken_by_someone_else
                ? `${d.record?.responsibility?.by?.name || "Someone else"} is already handling it.` : "You are handling it."))}>
              I&apos;m handling it</button>
          ) : null}
        </div>
      ) : null}
      {mayClose ? <CloseForm requestId={row.id} testid="care-help-request-close" onDone={() => onChanged()} /> : null}
    </li>
  );
}

function HelpRequests({ horseNames, me, management }) {
  const [state, setState] = useState({ loading: true, rows: [], error: null });
  const load = useCallback(() => {
    api.get(REQUESTS)
      .then((r) => setState({ loading: false, rows: Array.isArray(r.data) ? r.data : [], error: null }))
      .catch((e) => setState({ loading: false, rows: [], error: errorText(e, "Help requests could not be loaded.") }));
  }, []);
  useEffect(() => { load(); }, [load]);
  return (
    <section className="space-y-3" data-testid="care-help-requests">
      <h2 className="text-xl font-serif text-equine-silver">Help Requests</h2>
      {state.loading ? <p className="text-equine-inkMuted">Loading…</p>
        : state.error ? <p role="alert" className="text-equine-inkMuted">{state.error}</p>
          : !state.rows.length ? <p className="text-equine-inkMuted" data-testid="care-help-requests-empty">No help requests yet.</p>
            : (
              <ul className="grid gap-3">
                {state.rows.map((row) => (
                  <RequestCard key={row.id} row={row} horseName={horseNames[row.horse_id] || "A horse"} me={me}
                    management={management} onChanged={load} />
                ))}
              </ul>
            )}
    </section>
  );
}

function HelpSettings({ management, seq, onLoaded, onFailed, onGone, reloadKey }) {
  const [state, setState] = useState({ loading: true, data: null, error: null, stale: false });
  const [staff, setStaff] = useState(null);
  // Reads and saves are numbered as they start (seq, which the page shares with the Ask form). An answer shows only if
  // it is newer than every answer shown or set aside, so an older answer never replaces a newer one, and a failure that
  // is not the newest leaves a good answer alone.
  const latest = seq;
  const shown = useRef(0);
  // The newest read that failed: an older answer that arrives after it still shows, but marked as possibly out of date.
  const failedAt = useRef(0);
  // Once this card is gone its answers are not this page's any more (a lead role can come back with a new card).
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const apply = useCallback((data, mine) => {
    const stale = mine < failedAt.current;   // a newer read has failed since this one started
    setState({ loading: false, data, error: null, stale });
    onLoaded(data, mine, stale);
    setForm({ on: Boolean(data.need_help_enabled), ids: (data.recipients || []).map((p) => p.user_id),
      phone: data.emergency_phone?.display || "" });
  }, [onLoaded]);
  const show = useCallback((mine, data) => {
    if (!live.current || mine <= shown.current) return false;
    shown.current = mine;
    apply(data, mine);
    return true;
  }, [apply]);
  const load = useCallback(() => {
    const mine = ++latest.current;
    api.get(SETTINGS)
      .then((r) => {
        if (typeof r?.data?.need_help_enabled !== "boolean") throw new Error("no setting in the answer");
        show(mine, r.data);
      })
      .catch((e) => {
        if (!live.current || mine <= shown.current) return;
        failedAt.current = Math.max(failedAt.current, mine);
        onFailed();
        setState((s) => (s.data ? { ...s, stale: true }
          : { loading: false, data: null, error: errorText(e, "Need Help settings could not be loaded."), stale: false }));
      });
  }, [show, onFailed, latest]);
  useEffect(() => { load(); }, [load, reloadKey]);
  useEffect(() => {
    if (!management) return;
    api.get("/staff-portal/staff-directory")
      .then((r) => setStaff((r.data?.items || []).filter((p) => RECIPIENT_ROLES.includes(p.role))))
      .catch(() => setStaff([]));
  }, [management]);
  if (state.loading) return <p className="text-equine-inkMuted">Loading…</p>;
  if (!state.data) return <p role="alert" className="text-equine-inkMuted">{state.error}</p>;
  const data = state.data;
  // The emergency number is offered only where the server includes the field (its own switch is on).
  const numberOffered = Object.prototype.hasOwnProperty.call(data, "emergency_phone");
  const candidates = [...(data.recipients || []).map((p) => ({ id: p.user_id, name: p.name })),
    ...(staff || []).map((p) => ({ id: p.id, name: p.full_name || p.email }))]
    .filter((p, i, all) => all.findIndex((q) => q.id === p.id) === i);
  const save = async (e) => {
    e.preventDefault();
    setBusy(true); setNote(null);
    try {
      const mine = ++latest.current;
      const r = await api.put(SETTINGS, { need_help_enabled: form.on, recipient_user_ids: form.ids,
        ...(numberOffered ? { emergency_phone: form.phone.trim() || null } : {}) });
      if (!live.current) { onGone(); return; }   // the card that shows the setting now reads it, after this save
      const answered = typeof r?.data?.need_help_enabled === "boolean" && show(mine, r.data);
      if (!answered || latest.current > mine) {
        // A read that started after this save may have been answered by the server before the save was written, and
        // another lead may have saved since, so neither this answer nor a read still on its way is trusted to be the
        // latest: a read started now decides. If it fails, what shows stays, marked as possibly out of date.
        shown.current = Math.max(shown.current, latest.current);
        load();
      }
      setNote("Saved.");
    } catch (err) {
      // With no answer (the request went, nothing came back) or a server error (the server writes, then reads the
      // setting back), the save may still have been written, so what the server holds is read again: by this card, or
      // by the card that replaced it. Reads already on their way may have been answered before the write, so they are
      // set aside; if the new read fails, what shows stays, marked as possibly out of date. A refusal wrote nothing,
      // and nor did a request the api client stopped before it went (`notSent`, lib/api.js). Any other error with no
      // answer from the server (an answer the client discarded because the session or barn changed meanwhile, or a
      // sign-in refresh that failed after a 401) is treated as possibly written: the read again shows what is held.
      const status = err?.response?.status;
      const mayHaveSaved = status >= 500 || (!err?.response && !err?.notSent);
      if (!live.current) onGone();
      else if (!mayHaveSaved) setNote(errorText(err, "The settings could not be saved. Try again."));
      else {
        shown.current = Math.max(shown.current, latest.current);
        load();
        setNote(`${status ? "The server reported an error" : "No answer reached this page"}, so this may or may not have been saved. Check the settings shown here before saving again.`);
      }
    } finally {
      if (live.current) setBusy(false);
    }
  };
  return (
    <section className="space-y-3" data-testid="care-help-settings">
      <h2 className="text-xl font-serif text-equine-silver">Need Help Settings</h2>
      <div className={`${card} grid gap-2 text-sm text-equine-inkMuted`}>
        {state.stale ? (
          <p role="alert" data-testid="care-help-settings-stale">These settings could not be read again, so they may be out of date. Reload the page.</p>
        ) : null}
        <div data-testid="care-help-settings-state">{data.need_help_enabled ? "Need Help is on." : "Need Help is off. Staff can still record a call or conversation."}</div>
        <div>Who receives requests: {names(data.recipients) || "nobody"}</div>
        {numberOffered ? <div>Barn emergency number: {data.emergency_phone?.display || "none saved"}</div> : null}
        {(data.missing_configuration || []).map((m) => (
          <p key={m} data-testid="care-help-missing">Needs attention: {m}.</p>
        ))}
      </div>
      {management && form ? (
        <form onSubmit={save} className={`${card} grid gap-3 text-sm text-equine-inkMuted`} data-testid="care-help-settings-form">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={form.on} onChange={(e) => setForm({ ...form, on: e.target.checked })}
              data-testid="care-help-settings-on" />
            Need Help is on for this barn
          </label>
          <fieldset className="grid gap-1">
            <legend>Who receives requests (admins, managers and trainers; up to {MAX_RECIPIENTS})</legend>
            {candidates.map((p) => (
              <label key={p.id} className="flex items-center gap-2">
                <input type="checkbox" checked={form.ids.includes(p.id)} data-testid={`care-help-recipient-${p.id}`}
                  disabled={!form.ids.includes(p.id) && form.ids.length >= MAX_RECIPIENTS}
                  onChange={(e) => setForm({ ...form, ids: e.target.checked ? [...form.ids, p.id] : form.ids.filter((id) => id !== p.id) })} />
                {p.name}
              </label>
            ))}
            {staff !== null && !candidates.length ? <p>No admin, manager or trainer was found to choose.</p> : null}
          </fieldset>
          {numberOffered ? (
            <label className="grid gap-1">Barn emergency number (the barn&apos;s own line, never a person&apos;s)
              <input className={input} value={form.phone} onChange={(e) => setForm({ ...form, phone: e.target.value })}
                maxLength={32} data-testid="care-help-settings-phone" />
            </label>
          ) : null}
          {note ? <p role="status">{note}</p> : null}
          <div><button type="submit" className={button} disabled={busy} data-testid="care-help-settings-save">Save</button></div>
        </form>
      ) : null}
    </section>
  );
}

export default function CareNeedHelp() {
  const { user } = useAuth();
  // The probe's answer as it was when it came: whether Need help is here, and if not, why (the module's copy is
  // replaced by the next probe, for example the menu's).
  const [probe, setProbe] = useState(null);
  const available = probe ? probe.available : null;
  const [horses, setHorses] = useState([]);
  // The barn's setting as a lead last read it, numbered with the read or save it came from. A lead's "off" refusal is
  // stamped with the newest number started when it arrives, so only an answer to a later read or save retires it.
  const [barn, setBarn] = useState({ on: null, seq: 0, failed: false });
  const settingsSeq = useRef(0);
  const [reloadKey, setReloadKey] = useState(0);
  const [asked, setAsked] = useState(0);
  const [latest, setLatest] = useState(null);   // the answer to the newest request asked on this page
  useEffect(() => {
    let live = true;
    careHelpAvailable().then((value) => live && setProbe({ available: value, absent: careHelpKnownAbsent(), refusal: careHelpRefusal() }));
    return () => { live = false; };
  }, [asked]);
  const askAgain = () => { setProbe(null); setAsked((n) => n + 1); };
  // Only the settings card on the page now calls this, and only with an answer newer than the one it shows.
  // `stale`: a newer read failed after this answer's own read started, so the off view keeps saying it may be out of date.
  const onSettings = useCallback((data, mine, stale) => setBarn({ on: Boolean(data?.need_help_enabled), seq: mine, failed: Boolean(stale) }), []);
  const onSettingsFailed = useCallback(() => setBarn((b) => ({ ...b, failed: true })), []);
  const readSettingsAgain = useCallback(() => setReloadKey((n) => n + 1), []);
  useEffect(() => {
    if (!available) return;
    api.get("/horses", withMergedHorses())
      .then((r) => setHorses(Array.isArray(r.data) ? r.data : r.data?.items || []))
      .catch(() => setHorses([]));
  }, [available]);
  const horseNames = useMemo(() => Object.fromEntries(horses.map((h) => [h.id, h.name])), [horses]);
  // Merged profiles are read for their names only; a request or contact is never made about one.
  const pickable = useMemo(() => horses.filter((h) => !isMergedHorse(h)), [horses]);
  const lead = LEAD_ROLES.includes(user?.role);
  const management = MANAGEMENT_ROLES.includes(user?.role);
  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-8" data-testid="care-help-page">
      <header className="space-y-2">
        <div className="label-eyebrow">Care</div>
        <h1 className="text-3xl sm:text-4xl font-serif text-equine-silver">Need Help</h1>
      </header>
      {available === null ? <p className="text-equine-inkMuted">Loading…</p>
        : !available ? (probe.absent
          ? <p className="text-equine-inkMuted" data-testid="care-help-unavailable">Need Help is not available here.</p>
          : probe.refusal ? (
            <p role="alert" className="text-equine-inkMuted" data-testid="care-help-refused">
              {thenSay(probe.refusal, management ? "Contact someone who can help directly." : "Contact your manager directly.")}
            </p>
          ) : (
            <div className="space-y-2" data-testid="care-help-unreachable">
              <p role="alert" className="text-equine-inkMuted">{management
                ? "Need Help could not be reached. Try again, or contact someone who can help directly."
                : "Need Help could not be reached. Try again, or contact your manager directly."}</p>
              <button type="button" className={button} onClick={askAgain}>Try again</button>
            </div>
          ))
          : (
            <>
              <AskForHelp horses={pickable} lead={lead} barn={barn} seq={settingsSeq} management={management} onRefusedOff={readSettingsAgain}
                onAsked={setLatest} />
              <YourRequests horseNames={horseNames} management={management} latest={latest} />
              <DirectContact horses={pickable} />
              {lead ? <HelpRequests horseNames={horseNames} me={user?.id} management={management} /> : null}
              {lead ? <HelpSettings management={management} seq={settingsSeq} onLoaded={onSettings} onFailed={onSettingsFailed}
                onGone={readSettingsAgain} reloadKey={reloadKey} /> : null}
            </>
          )}
    </div>
  );
}
