import React, { useEffect, useId, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { eventMoney } from "../lib/eventMoney";
import { newOperationId } from "../lib/providerVisits";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import useWidgetRead from "../hooks/useWidgetRead";

const assignments = "/event-estimate-designations";
const statuses = {
  pending: "Awaiting acceptance", active: "Accepted for planning", disputed: "Nominations disagree",
  unavailable: "Assignment needs review", ended: "Designation ended", unassigned: "No reviewer named",
};
const decisions = { shared: "Awaiting response", reviewed_for_planning: "Reviewed for planning", declined: "Declined" };
const isText = value => typeof value === "string" && value.length > 0;
const rowsWith = valid => data => Array.isArray(data?.items) && data.items.every(row => row && valid(row)) ? data.items : null;
const names = row => [row.barn_name, row.event_title, row.rider_name].every(isText);
const assignmentsList = rowsWith(row => names(row) && isText(row.id) && Number.isInteger(row.version) &&
  ["pending", "active"].includes(row.status));
const subjectsList = rowsWith(row => names(row) && isText(row.event_id) && isText(row.rider_id));
const selections = rowsWith(row => isText(row.display_name) && isText(row.choice_id));
const choices = data => selections(data) && Number.isInteger(data.version) &&
  (data.estimate_expired_at === undefined || dated(data.estimate_expired_at)) ? data : null;
const labelKey = value => value.normalize("NFKC").replace(/\p{Cf}/gu, "").trim().replace(/\s+/g, " ").toUpperCase().toLowerCase();
const partyLabel = row => [row.barn_name, row.event_title, row.rider_name, row.start_date].filter(Boolean).join(" · ");
function repeatedLabels(rows, label) {
  const seen = new Set();
  const repeated = new Set();
  for (const row of rows) {
    const key = labelKey(label(row));
    if (seen.has(key)) repeated.add(key);
    seen.add(key);
  }
  return repeated;
}
const dated = value => isText(value) && Number.isFinite(Date.parse(value));
const snapshot = row => row && isText(row.estimate_version) && Object.hasOwn(decisions, row.state) &&
  dated(row.shared_at) && (row.state === "shared" ? row.responded_at === null : dated(row.responded_at)) &&
  (row.expired_at === undefined || (row.state === "shared" && dated(row.expired_at))) &&
  Number.isSafeInteger(row.total_cents) && Array.isArray(row.lines) && row.lines.every(line =>
    line && typeof line.label === "string" && typeof line.method === "string" && Number.isSafeInteger(line.cents) &&
    Number.isSafeInteger(line.inputs?.amount_cents));
const review = data => data && (data.current === null || snapshot(data.current)) && Array.isArray(data.history) && data.history.every(snapshot) ? data : null;

function useCommand(scope, refresh) {
  const working = useRef(false);
  const ids = useRef(new Map());
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  async function send(path, fields, success) {
    if (working.current || scope.locked) return;
    working.current = true;
    const current = scope.capture();
    const key = JSON.stringify([path, fields]);
    if (!ids.current.has(key)) ids.current.set(key, newOperationId());
    setBusy(true);
    setMessage("");
    try {
      await api.post(path, { ...fields, request_id: ids.current.get(key) }, scope.requestConfig);
      if (current()) {
        ids.current.delete(key);
        setMessage(success);
        refresh();
      }
    } catch (error) {
      if (!current()) return;
      const status = error.response?.status;
      if (status === 401) scope.lock();
      if ([403, 404, 409, 422].includes(status)) {
        ids.current.delete(key);
        setMessage("The assignment or estimate changed. Check its current status.");
        refresh();
      } else {
        setMessage("The change could not be confirmed. Check the current status or retry the same action.");
      }
    } finally {
      if (current()) { working.current = false; setBusy(false); }
    }
  }
  return { busy, message, send };
}

function ReadStatus({ state, retry }) {
  return <p role="status">{state === "loading" ? "Loading…" : "Estimate review is unavailable."}
    {state !== "loading" && <button className="btn-secondary ml-2" onClick={retry}>Check again</button>}</p>;
}

export function Nomination({ eventId, riderId, scope, onChange }) {
  const path = "/training-events/" + encodeURIComponent(eventId) + "/estimate/" + encodeURIComponent(riderId) + "/designations";
  const [read, refresh] = useWidgetRead(path + "/choices", choices, scope.requestConfig);
  const [email, setEmail] = useState("");
  const [found, setFound] = useState(null);
  const [lookupMessage, setLookupMessage] = useState("");
  const [looking, setLooking] = useState(false);
  const generation = useRef(0);
  const command = useCommand(scope, () => {
    generation.current++;
    setFound(null); setEmail(""); setLooking(false); setLookupMessage(""); refresh();
    onChange?.();
    window.dispatchEvent(new Event("estimate-review-changed"));
  });
  async function lookup(e) {
    e.preventDefault();
    const mine = ++generation.current;
    const current = scope.capture();
    setFound(null); setLookupMessage(""); setLooking(true);
    try {
      const { data } = await api.post(path + "/lookup", { email: email.trim() }, scope.requestConfig);
      if (current() && mine === generation.current && data?.choice_id && data?.display_name) setFound(data);
    } catch (error) {
      if (current() && mine === generation.current) {
        if (error.response?.status === 401) scope.lock();
        setLookupMessage(error.response?.status === 429 ? "Too many lookups. Try again later." : "This adult could not be selected.");
      }
    } finally {
      if (current() && mine === generation.current) setLooking(false);
    }
  }
  if (scope.locked || read.status !== "answered") return <ReadStatus state={read.status} retry={refresh} />;
  const data = read.rows;
  const collisions = repeatedLabels(data.items, person => person.display_name);
  const offered = data.items.filter(person => !collisions.has(labelKey(person.display_name)));
  const sameAsSelf = data.can_address && found && offered.some(person => labelKey(person.display_name) === labelKey(found.display_name));
  return <fieldset disabled={command.busy} className="space-y-2 mt-3"><legend>Planning reviewer</legend>
    <p>{statuses[data.status]}</p>
    {data.own_nominee_name && <p>Your nomination · {data.own_nominee_name}</p>}
    {data.estimate_expired_at && <>
      <p>The estimate expired <time dateTime={data.estimate_expired_at}>{new Date(data.estimate_expired_at).toLocaleString()}</time> with
        no answer. You can send it again.</p>
      <button className="btn-secondary" onClick={() => command.send(path + "/send-again", { version: data.version },
        "Estimate sent again.")}>Send Again</button>
    </>}
    {data.can_address && <form onSubmit={lookup}>
      <label>Adult’s email<input type="email" maxLength={320} required value={email} autoComplete="off"
        onChange={e => { generation.current++; setEmail(e.target.value); setLooking(false); setFound(null); setLookupMessage(""); }} /></label>
      <button className="btn-secondary" disabled={looking || !email.trim()}>Find adult</button>
    </form>}
    {lookupMessage && <p role="status">{lookupMessage}</p>}
    {(data.ambiguous_choices || collisions.size > 0) && <p role="status">Some eligible guardians have the same display name.
      Ask the barn to clarify their names before choosing one of them.</p>}
    {offered.map(person => <button className="btn-secondary" key={person.choice_id}
      onClick={() => command.send(path, { choice_id: person.choice_id }, "Nomination recorded.")}>
      {sameAsSelf ? "Nominate myself · " : "Nominate "}{person.display_name}</button>)}
    {found && <button className="btn-secondary" onClick={() => command.send(path, { choice_id: found.choice_id }, "Nomination recorded.")}>
      Nominate {found.display_name}{sameAsSelf ? " · Adult found by email" : ""}</button>}
    {data.own_nomination && <button className="btn-secondary" onClick={() => command.send(path + "/withdraw",
      { version: data.version }, "Your nomination was withdrawn.")}>Withdraw my nomination</button>}
    {command.message && <p role="status">{command.message}</p>}
  </fieldset>;
}

function Snapshot({ value, previous }) {
  return <section className="space-y-1">
    <h4>{value.expired_at ? "Expired Estimate" : previous ? "Superseded Estimate" : "Current Estimate"} · {eventMoney(value.total_cents)}</h4>
    <p>Shared <time dateTime={value.shared_at}>{new Date(value.shared_at).toLocaleString()}</time></p>
    <ul>{value.lines.map((line, i) => <li key={i}>{line.label} · {eventMoney(line.cents)}<br />
      {line.method} · Base amount {eventMoney(line.inputs.amount_cents)}</li>)}</ul>
    <p>{value.expired_at ? <>Expired with no response · <time dateTime={value.expired_at}>{new Date(value.expired_at).toLocaleString()}</time></>
      : previous && value.state === "shared" ? "Superseded before response" : decisions[value.state]}{value.responded_at &&
      <> · <time dateTime={value.responded_at}>{new Date(value.responded_at).toLocaleString()}</time></>}</p>
  </section>;
}

function Review({ path, assignment, scope, refreshList }) {
  const [read, refresh] = useWidgetRead(path, review, scope.requestConfig);
  const [hidden, setHidden] = useState(false);
  function check() {
    setHidden(true);
    refreshList();
    refresh().then(() => setHidden(false));
  }
  useEffect(() => {
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refresh]);
  const command = useCommand(scope, check);
  if (read.status !== "answered" || hidden) return <ReadStatus state={hidden ? "loading" : read.status} retry={refresh} />;
  const { current, history } = read.rows;
  const earlier = history.filter(row => row.estimate_version !== current?.estimate_version);
  const prior = earlier[earlier.length - 1];
  const difference = current && prior && current.total_cents - prior.total_cents;
  return <fieldset className="space-y-3" disabled={command.busy}>
    <p>Estimate only: not an invoice, a charge or a promised price.</p>
    {current ? <Snapshot value={current} /> : read.rows.can_recover_current === true ? <>
      <p>The estimate needs to be shared again before you can respond.</p>
      <button className="btn-secondary" onClick={() => command.send(path + "/recover-current", {
        designation_version: assignment.version, previous_estimate_version: prior?.estimate_version ?? null,
      }, "Current estimate shared.")}>Share current estimate</button>
    </> : history[history.length - 1]?.expired_at ? <p>This estimate expired after 30 days with no answer. The family can send
      it again.</p> : <p>There are no current shared estimate lines.</p>}
    {current && prior && <p>Previous estimate {eventMoney(prior.total_cents)} · {difference === 0 ? "Same total, revised lines"
      : (difference > 0 ? "Increase " : "Decrease ") + eventMoney(Math.abs(difference))}</p>}
    {current?.state === "shared" && ["reviewed_for_planning", "declined"].map(decision =>
      <button className="btn-secondary" key={decision} onClick={() => command.send(path, { decision,
        designation_version: assignment.version, estimate_version: current.estimate_version }, "Planning response recorded.")}>
        {decision === "declined" ? "Decline estimate" : "Reviewed for planning"}</button>)}
    {earlier.map(row =>
      <Snapshot key={row.estimate_version} value={row} previous />)}
    <button className="btn-secondary" onClick={check}>Refresh estimate</button>
    {command.message && <p role="status">{command.message}</p>}
  </fieldset>;
}

function PartyCard({ row, collisions, children }) {
  const heading = useId();
  const label = partyLabel(row);
  return <section className="space-y-2 rounded-xl border p-4">
    <h2 id={heading}>{label}</h2>
    {collisions.has(labelKey(label))
      ? <p>More than one event has these same details. Ask the barn to clarify the event title or date.</p>
      : children(heading)}
  </section>;
}

function MyAssignments() {
  const scope = useOperationalContext();
  const [read, refresh] = useWidgetRead(assignments, assignmentsList, scope.requestConfig);
  const [subjects, refreshSubjects] = useWidgetRead(assignments + "/subjects", subjectsList, scope.requestConfig);
  const [editing, setEditing] = useState(null);
  const [open, setOpen] = useState(null);
  const command = useCommand(scope, () => { setOpen(null); refresh(); window.dispatchEvent(new Event("estimate-review-changed")); });
  if (scope.locked) return <p role="status">Sign in again to see your assignments.</p>;
  const assignmentCollisions = repeatedLabels(read.rows || [], partyLabel);
  const subjectCollisions = repeatedLabels(subjects.rows || [], partyLabel);
  return <main className="max-w-3xl space-y-4"><h1 className="font-display text-2xl">Estimate Reviews</h1>
    {read.status !== "answered" ? <ReadStatus state={read.status} retry={refresh} /> : <>
      {read.rows.length === 0 && <p>No current estimate review assignments.</p>}
      {read.rows.map(row => {
        const path = assignments + "/" + encodeURIComponent(row.id);
        return <PartyCard row={row} collisions={assignmentCollisions} key={row.id + row.version}>{heading => <>
          <p>{statuses[row.status]}</p>
          {row.status === "pending" && <button className="btn-primary" aria-describedby={heading} disabled={command.busy}
            onClick={() => command.send(path + "/accept", { version: row.version, accept: true }, "Assignment accepted.")}>
            Accept planning review</button>}
          {row.status === "active" && <button className="btn-secondary" aria-describedby={heading} onClick={() => setOpen(row.id)}>View estimate</button>}
          <button className="btn-secondary" aria-describedby={heading} disabled={command.busy} onClick={() => command.send(path + "/end",
            { version: row.version }, "Assignment ended.")}>{row.status === "active" ? "End my designation" : "Decline designation"}</button>
          {open === row.id && row.status === "active" && <Review path={path + "/review"} assignment={row} scope={scope} refreshList={refresh} />}
        </>}</PartyCard>;
      })}
    </>}
    {command.message && <p role="status">{command.message}</p>}
    {subjects.status === "answered" ? subjects.rows.map(subject => {
      const key = JSON.stringify([subject.event_id, subject.rider_id]);
      return <PartyCard row={subject} collisions={subjectCollisions} key={key}>{heading => <>
        <button className="btn-secondary" aria-describedby={heading} aria-expanded={editing === key}
          onClick={() => setEditing(editing === key ? null : key)}>Manage nomination</button>
        {editing === key && <Nomination eventId={subject.event_id} riderId={subject.rider_id} scope={scope} onChange={refresh} />}
      </>}</PartyCard>;
    }) : subjects.status === "failed" && <ReadStatus state={subjects.status} retry={refreshSubjects} />}
  </main>;
}

export default function EventEstimateReviews() {
  const { user } = useAuth();
  return <MyAssignments key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id, user?.role, user?.minor_status])} />;
}

export function useEstimateReviewLink(user, locationKey) {
  const barn = activeBarn?.get?.() || user?.barn_id;
  const uid = user?.id;
  const identity = JSON.stringify([uid, barn, user?.role, user?.minor_status]);
  const [answer, setAnswer] = useState(null);
  useEffect(() => {
    let current = true;
    let sequence = 0;
    if (!uid || !barn) return undefined;
    const check = async () => {
      const attempt = ++sequence;
      try {
        const response = await api.get(assignments + "/capabilities", { _expectedUser: uid, _expectedBarn: barn });
        if (current && attempt === sequence) setAnswer(response?.data?.available === true ? identity : null);
      } catch {
        if (current && attempt === sequence) setAnswer(null);
      }
    };
    check();
    window.addEventListener("focus", check);
    window.addEventListener("estimate-review-changed", check);
    return () => { current = false; window.removeEventListener("focus", check); window.removeEventListener("estimate-review-changed", check); };
  }, [uid, barn, identity, locationKey]);
  return answer === identity;
}
