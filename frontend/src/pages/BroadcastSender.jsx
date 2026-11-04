import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, Empty, PageHeader } from "../components/Primitives";
import { BROADCAST_SENDER_ROLES, loadFailure, newRequestId, refusal } from "./Broadcasts";

// FF-28-R004 to R007, the sender's side: review an audience, send to it, save it, read replies, change who handles them.
// Every route answers 404 unless COMMS_FEATURES names broadcasts. The backend recomputes the audience on every review
// and every send, so what this page holds is only ever what the sender last looked at.
const MANAGEMENT_ROLES = ["admin", "barn_owner", "barn_manager"];
const MAX_SUBJECT = 160;
const MAX_BODY = 5000;
const MAX_NAME = 120;
const MAX_REASON = 300;

const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const displayName = name => name || "Name not recorded";
const listed = (peopleById, id) => (id in peopleById ? displayName(peopleById[id]) : "Someone no longer listed");
const stillDelivering = row => ["delivering", "recovering"].includes(row.delivery_state);
// What the send really did: a retry can return an earlier send, or one whose delivery stopped part way.
const sendOutcome = row => {
  if (stillDelivering(row)) return "Your broadcast is still being delivered.";
  if (row.delivery_state !== "delivered" || row.dropped_count > 0) return `Your broadcast reached ${row.delivered_count} of ${row.recipient_count} people. The rest did not receive it.`;
  return `Your broadcast was sent to ${count(row.recipient_count, "person", "people")}.`;
};

function ReviewNotes({ review }) {
  const rule = review.minor_rule || {};
  const notes = [
    rule.guardian_copies > 0 && `${count(rule.guardian_copies, "guardian", "guardians")} added because of minors in this audience.`,
    rule.held > 0 && `${count(rule.held, "minor does", "minors do")} not receive this directly. Their guardians do, where they have one who can.`,
    rule.through_guardians > 0 && `${count(rule.through_guardians, "minor is", "minors are")} reached through their guardians instead, under your barn's rule for messaging minors.`,
    review.held_by_guardian_restriction > 0 && `${count(review.held_by_guardian_restriction, "minor is", "minors are")} left out because a guardian asked for contact to stop.`,
  ].filter(Boolean);
  return (
    <ul className="text-sm mt-3 space-y-1" data-testid="broadcast-review-notes">
      {notes.map(note => <li key={note}>{note}</li>)}
      <li>Sent in the app only. Email and text are not sent yet.</li>
      <li>Recipients do not see each other, and their replies are private.</li>
    </ul>
  );
}

function ReviewPanel({ review, peopleById }) {
  const named = ids => ids.map(id => listed(peopleById, id)).join(", ");
  const left = review.not_eligible_user_ids || [];
  const removed = review.removed_user_ids || [];
  const added = (review.added_user_ids || []).map(id => (review.recipients.find(r => r.user_id === id) || {}).name);
  return (
    <div className="border rounded-lg p-4 mt-4" data-testid="broadcast-review">
      <p className="font-semibold">{count(review.count, "person", "people")} will receive this</p>
      {review.recipients.length > 0 && (
        <ul className="text-sm mt-2 max-h-48 overflow-y-auto break-words" data-testid="broadcast-review-recipients">
          {review.recipients.map(r => <li key={r.user_id}>{displayName(r.name)}</li>)}
        </ul>
      )}
      {added.length > 0 && <p className="text-sm mt-3">Added since your last review: {added.map(displayName).join(", ")}</p>}
      {removed.length > 0 && <p className="text-sm mt-3">No longer in this audience: {named(removed)}</p>}
      {left.length > 0 && <p className="text-sm mt-3">Left out, because you cannot reach them: {named(left)}</p>}
      <ReviewNotes review={review} />
    </div>
  );
}

function Compose({ people, peopleById, onSent }) {
  const [saved, setSaved] = useState([]);
  const [choice, setChoice] = useState("all"); // "all", "named" or a saved audience's id
  const [named, setNamed] = useState([]);
  const [filter, setFilter] = useState("");
  const [review, setReview] = useState(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [saveName, setSaveName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  // One id for each set of words, until it's known to have gone: a send whose answer was lost is found again rather than
  // sent twice, even after the audience changed or other words were tried in between.
  const requestIds = useRef({});

  const loadSaved = useCallback(async () => {
    const { data } = await api.get("/broadcast-audiences");
    setSaved(data?.audiences || []);
  }, []);
  useEffect(() => {
    loadSaved().catch(err => setError(refusal(err, "Saved audiences could not be loaded.")));
  }, [loadSaved]);

  const savedChoice = saved.find(row => row.id === choice);
  const criteria = () => {
    if (savedChoice) return savedChoice.criteria;
    if (choice === "named") return { kind: "named", user_ids: named };
    return { kind: people.scope === "facility" ? "facility_clients" : "program_clients" };
  };
  const reset = () => { setReview(null); setError(null); setNotice(null); };
  const choose = value => { setChoice(value); reset(); };
  const toggle = id => { setNamed(list => (list.includes(id) ? list.filter(v => v !== id) : [...list, id])); reset(); };

  const reviewAudience = async () => {
    const { data } = savedChoice
      ? await api.get(`/broadcast-audiences/${savedChoice.id}/review`)
      : await api.post("/broadcasts/audience-review", { criteria: criteria() });
    setReview(data);
  };
  const run = async (action, fallback) => {
    if (busy) return;
    setBusy(true); setError(null); setNotice(null);
    try {
      await action();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (detail?.code === "audience_changed") {
        // Nothing was sent. The sender looks at the new list and chooses again.
        setNotice(detail.message);
        setReview(detail.review && !savedChoice ? detail.review : null);
        if (savedChoice) await reviewAudience().catch(() => {});
      } else {
        setError(refusal(err, fallback));
      }
    } finally {
      setBusy(false);
    }
  };
  // Sends and saves name the criteria the review came back with: its token is bound to them, not to what is on screen.
  const send = () => run(async () => {
    const words = JSON.stringify([subject.trim(), body.trim(), review.criteria]);
    requestIds.current[words] = requestIds.current[words] || newRequestId();
    let data;
    try {
      ({ data } = await api.post("/broadcasts", { subject: subject.trim(), body: body.trim(), criteria: review.criteria, review_token: review.review_token, request_id: requestIds.current[words] }));
    } catch (err) {
      // No answer, or a fault after the write: it may have gone out. "Not sent" would invite an edited second broadcast.
      if (err?.response && err.response.status < 500) throw err;
      setError("We could not confirm this went out. Check Sent below before you change it or send it again.");
      onSent();
      return;
    }
    delete requestIds.current[words];
    setSubject(""); setBody(""); setReview(null);
    setNotice(sendOutcome(data));
    onSent();
  }, "Your broadcast was not sent. Try again.");
  const save = () => run(async () => {
    const { data } = await api.post("/broadcast-audiences", { name: saveName.trim(), criteria: review.criteria, review_token: review.review_token });
    setSaveName("");
    setNotice(`Saved as ${data.name}.`);
    await loadSaved().catch(() => {});
  }, "This audience was not saved. Try again.");
  const accept = () => run(async () => {
    await api.post(`/broadcast-audiences/${savedChoice.id}/confirm-review`, { review_token: review.review_token });
    setReview(null);
    await loadSaved().catch(() => {});
    await reviewAudience().catch(() => setNotice("Accepted. Review the audience again to send."));
  }, "This audience was not accepted. Try again.");
  const archive = () => {
    if (!window.confirm(`Remove the saved audience ${savedChoice.name}? Broadcasts already sent to it are kept.`)) return;
    run(async () => {
      await api.post(`/broadcast-audiences/${savedChoice.id}/archive`);
      setChoice("all"); setReview(null);
      await loadSaved().catch(() => {});
    }, "This audience was not removed. Try again.");
  };

  const shown = people.clients.filter(row => displayName(row.name).toLowerCase().includes(filter.trim().toLowerCase()));
  const chosen = choice !== "named" || named.length > 0;
  const needsAccepting = Boolean(review?.review_required);
  const ready = review && review.count > 0 && !needsAccepting && subject.trim() && body.trim();
  const radio = (value, label) => (
    <label className="min-h-11 flex items-center gap-2">
      <input type="radio" name="broadcast-audience" checked={value === "saved" ? Boolean(savedChoice) : choice === value}
        onChange={() => choose(value === "saved" ? saved[0].id : value)} />
      {label}
    </label>
  );
  return (
    <Card>
      <h2 className="font-semibold">Send a broadcast</h2>
      <fieldset className="mt-3" disabled={busy} data-testid="broadcast-audience">
        <legend className="text-sm font-semibold">Who should receive it</legend>
        {radio("all", people.scope === "facility" ? "Every client of the barn" : "Every client in your training program")}
        {radio("named", "People you choose")}
        {saved.length > 0 && radio("saved", "A saved audience")}
      </fieldset>
      {savedChoice && (
        <div className="mt-2">
          <label className="block text-sm font-semibold" htmlFor="broadcast-saved">Saved audience</label>
          <select id="broadcast-saved" className="input-field w-full mt-1 min-h-11" disabled={busy} value={choice} onChange={e => choose(e.target.value)}>
            {saved.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
          </select>
          <p className="text-xs mt-1">{count(savedChoice.reviewed_count, "person", "people")} when you last reviewed it, on {fmtDate(savedChoice.reviewed_at)}.</p>
          <button type="button" className="underline min-h-11" disabled={busy} onClick={archive}>Remove this saved audience</button>
        </div>
      )}
      {choice === "named" && (
        <div className="mt-2">
          <label className="block text-sm font-semibold" htmlFor="broadcast-filter">Find a person</label>
          <input id="broadcast-filter" className="input-field w-full mt-1" value={filter} onChange={e => setFilter(e.target.value)} />
          {!people.clients.length && <p className="text-sm mt-2">You have no clients to choose from.</p>}
          <div className="max-h-64 overflow-y-auto mt-2" data-testid="broadcast-people">
            {shown.map(row => (
              <label key={row.user_id} className="min-h-11 flex items-center gap-2">
                <input type="checkbox" disabled={busy} checked={named.includes(row.user_id)} onChange={() => toggle(row.user_id)} />
                <span>{displayName(row.name)}</span>
              </label>
            ))}
          </div>
          <p className="text-xs mt-1">{count(named.length, "person", "people")} chosen.</p>
        </div>
      )}
      <button type="button" className="btn-primary min-h-11 mt-3" disabled={busy || !chosen}
        onClick={() => run(reviewAudience, "This audience could not be reviewed. Try again.")}>Review audience</button>
      {review && <ReviewPanel review={review} peopleById={peopleById} />}
      {needsAccepting && (
        <div className="mt-3">
          <p className="text-sm">This audience changed since you last reviewed it. Accept it to send.</p>
          <button type="button" className="btn-primary min-h-11 mt-2" disabled={busy} onClick={accept}>Accept this audience</button>
        </div>
      )}
      {review && !savedChoice && (
        <div className="mt-4">
          <label className="block text-sm font-semibold" htmlFor="broadcast-save-name">Save this audience (optional)</label>
          <input id="broadcast-save-name" className="input-field w-full mt-1" maxLength={MAX_NAME} value={saveName} onChange={e => setSaveName(e.target.value)} />
          <p className="text-xs mt-1">It is rebuilt each time you use it, so you always review who it reaches now.</p>
          <button type="button" className="underline min-h-11" disabled={busy || !saveName.trim()} onClick={save}>Save audience</button>
        </div>
      )}
      <label className="block text-sm font-semibold mt-4" htmlFor="broadcast-subject">Subject</label>
      <input id="broadcast-subject" className="input-field w-full mt-1" maxLength={MAX_SUBJECT} value={subject} readOnly={busy} onChange={e => setSubject(e.target.value)} />
      <label className="block text-sm font-semibold mt-3" htmlFor="broadcast-body">Message</label>
      <textarea id="broadcast-body" className="input-field w-full mt-1" rows={5} maxLength={MAX_BODY} value={body} readOnly={busy} onChange={e => setBody(e.target.value)} />
      {!review && <p className="text-sm mt-2">Review the audience before you send.</p>}
      {review && review.count === 0 && <p className="text-sm mt-2">No one is in this audience.</p>}
      {error && <p role="alert" className="text-sm mt-2">{error}</p>}
      {notice && <p role="status" className="text-sm mt-2">{notice}</p>}
      <button type="button" className="btn-primary min-h-11 mt-3" disabled={busy || !ready} onClick={send}>{busy ? "Working" : "Send broadcast"}</button>
    </Card>
  );
}

function Handlers({ row, canChange, staff, peopleById, onChanged }) {
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const handlers = row.handler_user_ids || [];
  const change = async (user_id, action) => {
    if (busy) return;
    setBusy(true); setError(null);
    try {
      const { data } = await api.post(`/broadcasts/${row.id}/handlers`, { user_id, action, reason: reason.trim() });
      setTarget(""); setReason("");
      onChanged(data);
    } catch (err) {
      setError(refusal(err, "Who handles replies was not changed. Try again."));
    } finally {
      setBusy(false);
    }
  };
  const addable = staff.filter(person => !handlers.includes(person.user_id));
  // Names come from the sender's people list. Other staff who handle replies don't get one.
  if (!staff.length) return <p className="text-sm mt-4" data-testid="broadcast-handlers">{count(handlers.length, "person handles", "people handle")} replies to this.</p>;
  return (
    <div className="mt-4" data-testid="broadcast-handlers">
      <h3 className="text-sm font-semibold">Who handles replies</h3>
      <ul className="mt-1">
        {handlers.map(id => (
          <li key={id} className="min-h-11 flex items-center gap-3">
            <span>{listed(peopleById, id)}</span>
            {canChange && handlers.length > 1 && (
              <button type="button" className="underline min-h-11 shrink-0" disabled={busy || !reason.trim()} onClick={() => change(id, "remove")}>Remove</button>
            )}
          </li>
        ))}
      </ul>
      {canChange && (
        <div className="mt-2">
          <label className="block text-sm font-semibold" htmlFor={`handler-reason-${row.id}`}>Reason for the change</label>
          <input id={`handler-reason-${row.id}`} className="input-field w-full mt-1" maxLength={MAX_REASON} value={reason} onChange={e => setReason(e.target.value)} />
          <label className="block text-sm font-semibold mt-2" htmlFor={`handler-add-${row.id}`}>Add someone</label>
          <select id={`handler-add-${row.id}`} className="input-field w-full mt-1 min-h-11" value={target} onChange={e => setTarget(e.target.value)}>
            <option value="">Choose a person</option>
            {addable.map(person => <option key={person.user_id} value={person.user_id}>{displayName(person.name)}</option>)}
          </select>
          <button type="button" className="btn-primary min-h-11 mt-2" disabled={busy || !target || !reason.trim()} onClick={() => change(target, "add")}>Add</button>
        </div>
      )}
      {error && <p role="alert" className="text-sm mt-2">{error}</p>}
      <ul className="text-xs mt-3 space-y-1" data-testid="broadcast-handler-history">
        {(row.handler_history || []).slice(1).map(entry => (
          <li key={`${entry.at}-${entry.user_id}`}>
            {listed(peopleById, entry.by)} {entry.action === "add" ? "added" : "removed"} {listed(peopleById, entry.user_id)} on {fmtDate(entry.at)}: {entry.reason}
          </li>
        ))}
      </ul>
    </div>
  );
}

function SentRow({ row, people, peopleById, onChanged }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [threads, setThreads] = useState(null);
  const [error, setError] = useState(null);
  const toggle = async () => {
    setOpen(!open);
    if (open || threads) return;
    setError(null);
    try {
      const { data } = await api.get("/broadcast-threads", { params: { broadcast_id: row.id } });
      setThreads(data?.threads || []);
    } catch (err) {
      setError(refusal(err, "Replies could not be loaded. Try again later."));
    }
  };
  const mine = row.sender_user_id === user?.id;
  const canChange = mine || MANAGEMENT_ROLES.includes(user?.role);
  return (
    <li>
      <Card>
        <button type="button" className="font-semibold underline min-h-11 text-left" aria-expanded={open} onClick={toggle}>{row.subject}</button>
        <div className="text-xs mt-1">
          {mine ? "" : `From ${row.sender_name || "someone at your barn"} · `}{fmtDate(row.sent_at)} · {stillDelivering(row) ? "Still being delivered" : `Delivered to ${row.delivered_count} of ${row.recipient_count}`} · Read by {row.read_count} · {count(row.thread_count, "reply", "replies")}
        </div>
        {open && (
          <div className="mt-3">
            <p className="whitespace-pre-wrap break-words">{row.body}</p>
            <ReviewNotes review={row} />
            <h3 className="text-sm font-semibold mt-4">Replies</h3>
            {error && <p role="alert" className="text-sm mt-1">{error}</p>}
            {threads && !threads.length && <p className="text-sm mt-1">No replies yet.</p>}
            {threads && threads.length > 0 && (
              <ul data-testid="broadcast-sent-threads">
                {threads.map(thread => (
                  <li key={thread.id}>
                    <Link className="underline min-h-11 inline-flex items-center" to={`/broadcast-threads/${thread.id}`}>
                      {peopleById[thread.client_user_id] || "A client"} · {fmtDate(thread.updated_at)}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
            <Handlers row={row} canChange={canChange} staff={people?.staff || []} peopleById={peopleById} onChanged={onChanged} />
          </div>
        )}
      </Card>
    </li>
  );
}

export default function BroadcastSender() {
  const { user } = useAuth();
  const mayCompose = BROADCAST_SENDER_ROLES.includes(user?.role);
  const [sent, setSent] = useState(null);
  const [people, setPeople] = useState(null);
  const [error, setError] = useState(null);
  const [peopleError, setPeopleError] = useState(null);
  const [stale, setStale] = useState(false);
  const live = useRef(true);
  const loaded = useRef(false);
  const loadSent = useCallback(async () => {
    try {
      const { data } = await api.get("/broadcasts/sent");
      if (!live.current) return;
      loaded.current = true;
      setSent(data?.broadcasts || []);
      setStale(false);
    } catch (err) {
      if (!live.current) return;
      // Once the page is up, a failed refresh only dates the list: it never takes the composer away.
      if (loaded.current) setStale(true);
      else setError(loadFailure(err, "Broadcasts could not be loaded. Try again later."));
    }
  }, []);
  useEffect(() => {
    live.current = true;
    loadSent();
    if (mayCompose) {
      api.get("/broadcasts/people").then(r => { if (live.current) setPeople(r.data); })
        .catch(err => { if (live.current) setPeopleError(loadFailure(err, "Your audiences could not be loaded. Try again later.")); });
    }
    return () => { live.current = false; };
  }, [loadSent, mayCompose]);
  const merge = changed => setSent(rows => rows.map(row => (row.id === changed.id ? { ...row, ...changed } : row)));
  const peopleById = {};
  [...(people?.clients || []), ...(people?.staff || [])].forEach(row => { peopleById[row.user_id] = row.name; });
  if (error) return <div><PageHeader eyebrow="Messages" title="Broadcasts" /><p role="alert">{error}</p></div>;
  if (!sent) return <p>Loading…</p>;
  return (
    <div className="space-y-6 break-words [overflow-wrap:anywhere]">
      <PageHeader eyebrow="Messages" title="Broadcasts" subtitle="One message to many clients. Each reply is a private conversation with your barn." />
      {peopleError && <p role="alert">{peopleError}</p>}
      {people && <Compose people={people} peopleById={peopleById} onSent={loadSent} />}
      <section>
        <h2 className="font-semibold mb-3">{mayCompose ? "Sent or handled by you" : "Broadcasts you handle"}</h2>
        {stale && <p role="alert" className="text-sm mb-3">This list could not be refreshed, so it may not show your latest broadcast.</p>}
        {!sent.length && <Empty>No broadcasts yet.</Empty>}
        {sent.length > 0 && (
          <ul className="space-y-3" data-testid="broadcasts-sent">
            {sent.map(row => <SentRow key={row.id} row={row} people={people} peopleById={peopleById} onChanged={merge} />)}
          </ul>
        )}
      </section>
    </div>
  );
}
