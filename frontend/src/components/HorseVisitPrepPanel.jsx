import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, activeBarn, fmtDate, fmtDateTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { isMinorAccount } from "../lib/billingAccess";

// FF-26-R004, the horse's side: what a provider asked to have ready before a visit (GET /horses/{id}/visit-prep,
// routes/provider_visit_prep.py). Nothing shows until the server answers with a list: where the switch is off it
// answers 404, a person it does not let read gets 403, and a first read that fails for another reason cannot tell,
// so it shows nothing either. A horse with no visit prep shows nothing.
// A task is recorded only by the person it is assigned to; a question about the horse is answered by the owner, the
// horse's trainer or the barn's admin and managers (the server refuses anyone else, in its own words; the panel then
// offers that person nothing more to record, and a form open at that moment stays, with what was typed and the
// server's sentence).
// Recording again sends the time last seen, so a change made meanwhile is refused, in the server's words, and a new
// read of the list is started. A list stays readable after the provider's access to the horse ends, but nothing more can
// be recorded on it: the first refusal saying so replaces that list's buttons with the server's sentence.
const OUTCOMES = [["done", "Done"], ["not_done", "Not done"], ["not_needed", "Not needed"]];
const ANSWERS = [["yes", "Yes"], ["no", "No"], ["unknown", "Unknown"]];
const WORD = Object.fromEntries([...OUTCOMES, ...ANSWERS]);
const detailText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
const GONE = new Set([401, 403, 404]);
// A save whose outcome is not known: no answer at all, or a server error with no words of the app's (the server's own
// 500 or a gateway's page does not say whether the write landed: record() reads the list back after it has saved).
const LOST = "No answer came back, so this may have been saved. Check whether it was before saving again.";
const ERRORED = "An error came back, so this may have been saved. Check whether it was before saving again.";
// The server's words when the provider no longer holds a grant for the horse (core/provider_visit_prep.py record();
// backend/tests/test_visit_prep_closed_pin.py keeps the two the same). Nothing more can be recorded on that list.
export const VISIT_PREP_CLOSED = "The provider no longer holds a grant for this horse; this visit prep is closed.";
const OWNER_FIELDS = ["owner_id", "primary_owner_id", "owner_user_id"];
const OWNER_LIST_FIELDS = ["secondary_owner_ids", "owner_user_ids"];
const TRAINER_FIELDS = ["trainer_id", "trainer_user_id"];

// The server reads the stored account, so the barn and role that count are the person's home ones, not those of a
// second barn they are working in (core/active_barn.apply_active_barn puts each request, and so /auth/me, in the
// working barn, and keeps the home barn's id beside it). While the person is working at home their role is the home
// one. Away from home this does not look for it: a horse on this page is in the working barn, which is then not the
// home barn, so the server's comparison fails whatever that role is.
function homeBarnAndRole(user) {
  const home = user?.home_barn_id || user?.barn_id;
  return [home, home === user?.barn_id ? user?.role : null];
}

// Who the server lets answer a question about the horse (core/provider_visit_prep._still_connected): its owner, its
// trainer, or someone whose home barn is the horse's and who is an admin or manager there. Used to decide whether to
// offer an answer; the server still decides.
// It takes no answer from a minor either, and it reads the age from more than this screen is sent
// (core/minor_communication.resolve_minor_recipients): the stored account's own status and date of birth, a student
// profile linked to it, a barn's student or rider row that names it, and, for a stored role of rider with none of
// those, unknown age, which it treats as a minor's. This screen is sent only the account's own status and date of
// birth, so those alone withhold an answer here (isMinorAccount: a status other than adult, or a date of birth under
// 18). Anyone else who is connected is offered the answer, and a refusal comes back in the server's words with what
// was typed kept. /auth/me's needs_birthdate is not part of the rule: with the date-of-birth step off it follows the
// role in the barn being worked in, where the server reads the stored role, and it takes no account of a barn's
// records.
export function mayAnswerVisitPrep(user, horse) {
  const uid = user?.id;
  if (!uid || !horse || isMinorAccount(user)) return false;
  if (OWNER_FIELDS.some((f) => horse[f] === uid) || OWNER_LIST_FIELDS.some((f) => (horse[f] || []).includes(uid))) return true;
  if (TRAINER_FIELDS.some((f) => horse[f] === uid)) return true;
  const [barn, role] = homeBarnAndRole(user);
  return Boolean(horse.barn_id) && barn === horse.barn_id && ["admin", "barn_manager"].includes(role);
}

export default function HorseVisitPrepPanel(props) {
  const { user } = useAuth() || {};
  return <VisitPrep key={JSON.stringify([user?.id, activeBarn.get(), props.horseId])} {...props} />;
}

// `answerable` is the page's own view of who may answer; a page that cannot say leaves it out, and the panel reads the
// horse to work it out (until it has, and if it cannot, no answers are offered: the server decides each one anyway).
function VisitPrep({ horseId, answerable, testid = "horse-visit-prep", className = "" }) {
  const { user } = useAuth() || {};
  const [lists, setLists] = useState(null);
  const [stale, setStale] = useState(false);
  // The server refused this person an answer. It puts a task through the same checks before it looks at whose the task
  // is (the route's horse check, then record()'s _still_connected), so nothing more is offered to them, a task included.
  const [refusal, setRefusal] = useState(null);
  const [held, setHeld] = useState(0);   // forms open now: under a refusal each shows the server's sentence itself
  const hold = useCallback((change) => setHeld((now) => now + change), []);
  const scope = useOperationalContext(() => { setLists(null); setStale(false); });
  const { capture, requestConfig } = scope;
  const latest = useRef(0);
  const reading = useRef(0);   // reads of the lists on their way
  const saves = useRef(0);   // the newest save started; an older one's answer may lack a newer one's
  const [closed, setClosed] = useState(() => new Set());
  const [horse, setHorse] = useState(null);
  const load = useCallback(async () => {
    if (!horseId) return;
    const mine = ++latest.current;
    const current = capture();
    reading.current += 1;
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/visit-prep`, requestConfig);
      if (!current() || mine !== latest.current) return;
      if (Array.isArray(data?.items)) { setLists(data.items); setStale(false); } else setStale(true);
    } catch (err) {
      if (!current() || mine !== latest.current) return;
      if (GONE.has(err?.response?.status)) setLists(null);   // switched off, or no longer this person's to read
      else setStale(true);
    } finally {
      reading.current -= 1;
    }
  }, [horseId, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const needsHorse = answerable === undefined && Boolean(lists?.some((list) => list.readiness?.length));   // only questions are answered
  useEffect(() => {
    if (!needsHorse) return;
    const current = capture();
    api.get(`/horses/${encodeURIComponent(horseId)}`, requestConfig)
      .then(({ data }) => { if (current()) setHorse(data || null); })
      .catch(() => {});
  }, [needsHorse, horseId, capture, requestConfig]);
  const mayAnswer = answerable === undefined ? mayAnswerVisitPrep(user, horse) : answerable;
  // An answer to a save is the list as it now stands; it shows unless a read, or another save, started after it. A
  // read already on its way when it shows started before it, so its answer may lack this save; it may also have been
  // asked for by another list (a refusal there reads again), so a new read takes its place rather than none.
  const saved = useCallback((row, startedAt, save) => {
    if (startedAt !== latest.current || save !== saves.current) { load(); return; }
    setLists((now) => (now || []).map((list) => (list.id === row.id ? row : list)));
    if (reading.current > 0) load();
  }, [load]);

  const close = (id) => setClosed((now) => new Set(now).add(id));
  if (!lists || lists.length === 0) return null;
  return (
    <section className={`rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mb-4 ${className}`} data-testid={testid}>
      <div className="label-eyebrow">Visit prep</div>
      <p className="text-[12.5px] text-equine-inkMuted mt-1">
        What a provider asked to have ready before a visit. It is optional: nothing follows from leaving it unanswered,
        and it never completes a care task or records a dose.
      </p>
      {stale ? (
        <p role="status" className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`${testid}-stale`}>
          This may be out of date: it could not be read again.
        </p>
      ) : null}
      {refusal && held === 0 ? (
        <p className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`${testid}-refusal`}>{refusal}</p>
      ) : null}
      {lists.map((list) => (
        <article key={list.id} className="mt-4 border-t border-equine-hairline pt-3" data-testid={`${testid}-list-${list.id}`}>
          <h3 className="text-equine-ink text-[14px]">
            {list.template_name || "Visit prep"} · for {fmtDate(list.day)}
          </h3>
          <div className="text-[12.5px] text-equine-inkMuted">From {list.professional?.name || "the provider"}</div>
          {closed.has(list.id) ? (
            <p className="text-[12.5px] text-equine-inkMuted mt-1" data-testid={`${testid}-closed-${list.id}`}>{VISIT_PREP_CLOSED}</p>
          ) : null}
          {list.tasks?.length ? (
            <ul className="mt-2 grid gap-2" aria-label="Tasks">
              {list.tasks.map((item) => {
                const mine = Boolean(user?.id) && item.assignee_user_id === user.id;
                return (
                  <li key={item.key} className="text-[13px]" data-testid={`${testid}-task-${list.id}-${item.key}`}>
                    <div className="text-equine-ink">{item.label}</div>
                    <div className="text-[12.5px] text-equine-inkMuted">
                      Task · {mine ? "Assigned to you" : "Assigned to another person"} ·{" "}
                      {item.outcome ? `${WORD[item.outcome] || item.outcome}, recorded ${fmtDateTime(item.recorded_at)}` : "Not recorded yet"}
                      {item.note ? ` · “${item.note}”` : ""}
                    </div>
                    {mine && !closed.has(list.id) ? (
                      <Record horseId={horseId} list={list} item={item} choices={OUTCOMES} scope={scope} latest={latest} saves={saves}
                        onSaved={saved} onChanged={load} onClosed={close} refusal={refusal} onHeld={hold}
                        testid={`${testid}-record-${list.id}-${item.key}`} />
                    ) : null}
                  </li>
                );
              })}
            </ul>
          ) : null}
          {list.readiness?.length ? (
            <ul className="mt-2 grid gap-2" aria-label="Questions about the horse">
              {list.readiness.map((item) => (
                <li key={item.key} className="text-[13px]" data-testid={`${testid}-question-${list.id}-${item.key}`}>
                  <div className="text-equine-ink">{item.label}</div>
                  <div className="text-[12.5px] text-equine-inkMuted">
                    Question ·{" "}
                    {item.answer
                      ? `${WORD[item.answer] || item.answer}, answered ${fmtDateTime(item.recorded_at)} by ${item.recorded_by === user?.id ? "you" : "another person"}`
                      : "Not answered yet"}
                    {item.note ? ` · “${item.note}”` : ""}
                  </div>
                  {mayAnswer && !closed.has(list.id) ? (
                    <Record horseId={horseId} list={list} item={item} choices={ANSWERS} scope={scope} latest={latest} saves={saves}
                      onSaved={saved} onChanged={load} onClosed={close} onRefused={setRefusal} refusal={refusal} onHeld={hold}
                      testid={`${testid}-answer-${list.id}-${item.key}`} />
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
          {list.reminders?.length ? (
            <ul className="mt-2 grid gap-1" aria-label="Reminders">
              {list.reminders.map((item) => (
                <li key={item.key} className="text-[13px] text-equine-ink" data-testid={`${testid}-reminder-${list.id}-${item.key}`}>
                  {item.label} <span className="text-[12.5px] text-equine-inkMuted">· Reminder, for information only</span>
                </li>
              ))}
            </ul>
          ) : null}
        </article>
      ))}
    </section>
  );
}

// `refusal` is the server's sentence once it has refused this person an answer: nothing further is offered, and a
// form already open stays, with what was typed, the sentence, and nothing to send.
function Record({ horseId, list, item, choices, scope, latest, saves, onSaved, onChanged, onClosed, onRefused, refusal = null, onHeld, testid }) {
  const recorded = Boolean(item.recorded_at);
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => {   // an open form is counted, so the panel does not say a refusal a second time above it
    if (!open || !onHeld) return undefined;
    onHeld(1);
    return () => onHeld(-1);
  }, [open, onHeld]);
  const send = async (event) => {
    event.preventDefault();
    if (!value || busy || refusal) return;
    const current = scope.capture();
    const startedAt = latest.current;
    const save = ++saves.current;
    setBusy(true); setError(null);
    try {
      const { data } = await api.post(
        `/horses/${encodeURIComponent(horseId)}/visit-prep/${encodeURIComponent(list.id)}/items/${encodeURIComponent(item.key)}`,
        { value, note: note.trim() || null, expected_recorded_at: item.recorded_at || null }, scope.requestConfig);
      if (!current()) return;
      setOpen(false); setValue(""); setNote("");
      if (data?.id === list.id) onSaved(data, startedAt, save); else onChanged();
    } catch (err) {
      if (!current()) return;
      const status = err?.response?.status;
      if (status === 403 && onRefused) { onRefused(detailText(err, "You cannot answer this.")); return; }   // this form stays open
      if (!err?.response || (status >= 500 && !detailText(err, ""))) {   // it may have been saved: a new read of the list is started
        setError(err?.response ? ERRORED : LOST);
        onChanged();
        return;
      }
      if (status === 409 && err?.response?.data?.detail === VISIT_PREP_CLOSED) { onClosed(list.id); return; }
      setError(detailText(err, "This could not be saved. Try again."));
      if (status === 409) onChanged();   // a change meanwhile: a new read of the list is started
    } finally {
      if (current()) setBusy(false);
    }
  };
  if (!open) {
    if (refusal) return null;
    const words = recorded ? "Change" : choices === OUTCOMES ? "Record what happened" : "Answer";
    return (
      <button type="button" className="btn-secondary text-[12px] mt-1" onClick={() => setOpen(true)} aria-label={`${words}: ${item.label}`}
        data-testid={`${testid}-open`}>
        {words}
      </button>
    );
  }
  const said = refusal || error;
  return (
    <form onSubmit={send} className="mt-2 grid gap-2" data-testid={testid}>
      <fieldset className="flex flex-wrap gap-3">
        <legend className="sr-only">{item.label}</legend>
        {choices.map(([key, label]) => (
          <label key={key} className="inline-flex items-center gap-1.5 text-[13px] text-equine-ink">
            <input type="radio" name={`${testid}-value`} value={key} checked={value === key} onChange={() => setValue(key)} />
            {label}
          </label>
        ))}
      </fieldset>
      <label className="text-[12.5px] text-equine-inkMuted">
        A note (optional)
        <input className="input w-full mt-1" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>
      {said ? <p role="alert" className="text-[12.5px] text-equine-ink" data-testid={`${testid}-error`}>{said}</p> : null}
      <div className="flex gap-2">
        <button type="submit" className="btn-primary text-[12px]" disabled={!value || busy || Boolean(refusal)} data-testid={`${testid}-save`}>
          {busy ? "Saving…" : "Save"}
        </button>
        <button type="button" className="btn-secondary text-[12px]" onClick={() => { setOpen(false); setError(null); }} disabled={busy}>
          Cancel
        </button>
      </div>
    </form>
  );
}
