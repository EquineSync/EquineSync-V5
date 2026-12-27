import React, { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { activeBarn, api, sessionIdentity, subscribeAuthorityChanges } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import focusIfLost from "../lib/focusIfLost";
import { refusalWords } from "../lib/refusalWords";

const KINDS = ["service", "care_change"];
// What currentIssuer reads outside React, as one value: it changes whenever the session, the barn or the credentials do.
const issuerStanding = () => `${sessionIdentity.version()}|${activeBarn.get() || ""}|${sessionIdentity.credentialsCurrent()}`;

function decidesFor(user, barnId, horse) {
  if (!user?.id || !barnId || horse?.barn_id !== barnId) return false;
  return ["admin", "barn_owner", "barn_manager"].includes(user.role)
    || (user.role === "trainer" && [horse.trainer_id, horse.trainer_user_id].includes(user.id));
}

export function mayDecide(user, barnId, horse, row) {
  return decidesFor(user, barnId, horse) && row?.horse_id === horse.id && row.barn_id === barnId
    && KINDS.includes(row.kind) && row.status === "pending" && typeof row.requested_by === "string"
    && Boolean(row.requested_by.trim()) && row.requested_by !== user.id;
}

// `kind` is what the request was when it was opened: the same id answered as another kind is not this request.
function RecordedDecision({ row, kind, userId }) {
  if (!row || row.kind !== kind) return <p>Decision status is unavailable.</p>;
  if (row.status === "pending") return <p>This request is still pending.</p>;
  if (row.status === "withdrawn") return <p>The request is withdrawn.</p>;
  const decision = row.decision;
  const byAnother = decision?.by && decision.by !== userId && <p>Another staff member recorded this decision.</p>;
  if (decision?.by && row.status === "declined" && decision.reason) {
    return <><p>Recorded decision: Declined</p><p>{decision.reason}</p>{byAnother}</>;
  }
  if (decision?.by && kind === "care_change" && row.status === "care_approval_needed") {
    return <><p>Referral recorded for care-plan review.</p>{byAnother}
      <p>The horse's care instructions, tasks and medication are as they were. If the change is approved, make it in the horse's care plan.</p></>;
  }
  const dates = decision?.approved_dates;
  if (decision?.by && kind === "service" && row.status === "approved" && decision.approved_arrangement && dates?.start_date && dates?.end_date) {
    return <>
      <p>Recorded decision: Approved</p>{byAnother}
      <p>{decision.approved_arrangement}</p>
      <p>Approved dates{" "}<time dateTime={dates.start_date}>{dates.start_date}</time>{" to "}
        <time dateTime={dates.end_date}>{dates.end_date}</time></p>
    </>;
  }
  return <p>Decision status is unavailable.</p>;
}

export default function StaffTemporaryRequestDecision({ horse, requestId, row, readState, refresh, close, onSendingChange }) {
  const { user, barnId, capture, locked, requestConfig } = useOperationalContext();
  const [version] = useState(() => sessionIdentity.version());
  // The session can move on with nothing above this rendering (a re-check that gets no answer keeps the same user
  // object), so this re-reads who the sender is at each authority change: a held horse choice is let go at once.
  useSyncExternalStore(subscribeAuthorityChanges, issuerStanding);
  const [phase, setPhase] = useState("draft");
  const [choice, setChoice] = useState("");
  const [notice, setNotice] = useState("");
  const [kind] = useState(row?.kind);
  const isCareChange = kind === "care_change";
  const busy = useRef(false);
  const issued = useRef(false);
  const title = useRef(null);
  const submitButton = useRef(null);
  const focusNext = useRef(title);   // the button that opened this goes away; after a refusal, go back to sending
  useEffect(() => {
    if (phase !== "draft") return;
    focusIfLost(focusNext.current?.current);
    focusNext.current = null;
  }, [phase]);
  const currentIssuer = () => {
    const identity = sessionIdentity.get();
    return !locked && identity?.userId === user?.id && user?.id && sessionIdentity.credentialsCurrent()
      && version === sessionIdentity.version() && (activeBarn.get() || identity.barnId) === barnId;
  };
  // While the decision is on its way and its readback runs, the list keeps this horse chosen: choosing another would
  // take the answer out of sight. Let go once this account is no longer the sender, and when this closes.
  const holding = (phase === "sending" || phase === "checking") && currentIssuer();
  useEffect(() => {
    if (!onSendingChange) return undefined;
    onSendingChange(holding);
    return () => onSendingChange(false);
  }, [holding, onSendingChange]);

  async function check(current) {
    setPhase("checking");
    await refresh();
    if (current() && currentIssuer()) setPhase("observed");
  }

  async function submit(event) {
    event.preventDefault();
    const current = capture();
    if (busy.current || issued.current || phase !== "draft" || !current() || !currentIssuer()
        || !mayDecide(user, barnId, horse, row) || row.id !== requestId || row.kind !== kind) return;
    const values = new FormData(event.currentTarget);
    const body = { decision: choice };
    if (choice === "approve") {
      const arrangement = values.get("arrangement")?.trim();
      const start = values.get("start");
      const end = values.get("end");
      const effectiveStart = start || row.requested_dates?.start_date;
      const effectiveEnd = end || row.requested_dates?.end_date;
      if (!arrangement || !effectiveStart || !effectiveEnd || effectiveStart > effectiveEnd
          || !event.currentTarget.checkValidity()) {
        setNotice("Enter the approved arrangement and a valid date range.");
        return;
      }
      body.approved_arrangement = arrangement;
      if (start) body.start_date = start;
      if (end) body.end_date = end;
    } else if (choice === "decline") {
      const reason = values.get("reason")?.trim();
      if (!reason) { setNotice("Enter the reason for declining."); return; }
      body.reason = reason;
    } else if (choice !== "send_to_care_approval") { setNotice("Choose a decision."); return; }

    busy.current = true;
    issued.current = true;
    setNotice("");
    setPhase("sending");
    try {
      try {
        await api.post(`/horses/${encodeURIComponent(horse.id)}/temporary-requests/${encodeURIComponent(requestId)}/decision`, body,
          { ...requestConfig, _expectedSessionVersion: version, _renewOnly: true });   // renewed after a 401, never sent again
      } catch (error) {
        if (!current() || !currentIssuer()) return;
        const status = error?.response?.status;
        if (error?.renewed) {   // refused before anything was recorded, and the session is renewed: the same press records it
          issued.current = false;
          focusNext.current = submitButton;
          setPhase("draft");
          setNotice("Your sign-in was renewed and the decision was not recorded. Select Record Decision again.");
          return;
        }
        if (status === 422) {   // nothing was recorded: say what to put right, and keep what was typed
          issued.current = false;
          focusNext.current = submitButton;
          setPhase("draft");
          setNotice(refusalWords(error, "Check what you entered and try again."));
          return;
        }
        if (status === 409) setNotice("The request changed before this decision could be recorded.");
        else if ([401, 403, 404].includes(status)) setNotice("The decision was refused.");
        else {
          setNotice("The decision response could not be confirmed.");
          setPhase("uncertain");
          return;
        }
      }
      if (current() && currentIssuer()) await check(current);
    } finally { busy.current = false; }
  }

  async function recheck() {
    const current = capture();
    if (busy.current || !current() || !currentIssuer()) return;
    busy.current = true;
    try { await check(current); }
    finally { busy.current = false; }
  }

  if (!currentIssuer() || !decidesFor(user, barnId, horse)) return null;
  const sending = phase === "sending";
  if (phase !== "draft" && !sending) {
    return <div className="space-y-2" aria-live="polite">
      {notice && <p>{notice}</p>}
      {phase === "checking" && <p>Checking the recorded decision…</p>}
      {phase === "observed" && <RecordedDecision row={row} kind={kind} userId={user.id} />}
      {(phase === "uncertain" || (phase === "observed" && (!row || readState !== "ready"))) && (
        <button type="button" className="btn-secondary" onClick={recheck}>Check Decision Status</button>
      )}
      {phase === "observed" && <button type="button" className="btn-secondary" onClick={close}>Close Decision</button>}
    </div>;
  }
  if (!mayDecide(user, barnId, horse, row) || row.kind !== kind) return null;
  const titles = (Array.isArray(row.documents) ? row.documents : []).map(item => item?.title || "a document that isn't available to you");
  return (
    <form aria-label={isCareChange ? "Decide temporary care change" : "Decide temporary service request"} onSubmit={submit}>
      <fieldset disabled={sending} className="grid gap-3">
        <h3 ref={title} tabIndex={-1} className="font-semibold">Decision for {row.requested}</h3>
        {row.requested_dates?.start_date && row.requested_dates?.end_date
          && <p>Requested dates · {row.requested_dates.start_date} to {row.requested_dates.end_date}</p>}
        {row.instructions && <p>Instructions · {row.instructions}</p>}
        {row.provider_user_id && <p>Provider asked for · {row.provider_name || "no longer available"}</p>}
        {titles.length > 0 && <p>Documents attached · {titles.join("; ")}</p>}
        {row.afterward_requested?.mode === "arrangement" && <p>Requested afterward · {row.afterward_requested.arrangement}</p>}
        {row.afterward_requested?.mode === "staff_review" && <p>Staff review requested afterward.</p>}
        <label className="grid gap-1">Decision
          <select className="input" required value={choice} onChange={event => { setChoice(event.target.value); setNotice(""); }}>
            <option value="">Choose a decision</option>
            {isCareChange ? <option value="send_to_care_approval">Send for care approval</option> : <option value="approve">Approve</option>}
            <option value="decline">Decline</option>
          </select>
        </label>
        {choice === "approve" && <>
          <label className="grid gap-1">Approved arrangement<textarea className="input" required maxLength={1000} name="arrangement" /></label>
          <p>Leave dates blank to use the requested dates.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="grid gap-1">Approved start date (optional)<input className="input" type="date" name="start" /></label>
            <label className="grid gap-1">Approved end date (optional)<input className="input" type="date" name="end" /></label>
          </div>
        </>}
        {choice === "send_to_care_approval" && <p>This records that the change needs care approval. It doesn't change the horse's care instructions, tasks or medication.</p>}
        {choice === "decline" && <label className="grid gap-1">Reason for declining
          <textarea className="input" name="reason" maxLength={1000} required /></label>}
        {notice && <p role="alert">{notice}</p>}
        <div className="flex gap-2">
          <button ref={submitButton} className="btn-primary" type="submit">Record Decision</button>
          <button className="btn-secondary" type="button" onClick={close}>Cancel</button>
        </div>
      </fieldset>
      <p role="status">{sending ? "Sending decision…" : ""}</p>
    </form>
  );
}
