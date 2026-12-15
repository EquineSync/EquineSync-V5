import React, { useRef, useState } from "react";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

export function mayDecideService(user, barnId, horse, row) {
  if (!user?.id || !barnId || horse?.barn_id !== barnId || row?.horse_id !== horse.id || row.barn_id !== barnId
      || row.kind !== "service" || row.status !== "pending" || typeof row.requested_by !== "string"
      || !row.requested_by.trim() || row.requested_by === user.id) return false;
  return ["admin", "barn_owner", "barn_manager"].includes(user.role)
    || (user.role === "trainer" && [horse.trainer_id, horse.trainer_user_id].includes(user.id));
}

function RecordedDecision({ row }) {
  if (row?.kind !== "service") return <p>Decision status is unavailable.</p>;
  if (row.status === "pending") return <p>This request is still pending.</p>;
  if (row.status === "withdrawn") return <p>The request is withdrawn.</p>;
  const decision = row.decision;
  if (decision?.by && row.status === "declined" && decision.reason) {
    return <><p>Recorded decision: Declined</p><p>{decision.reason}</p></>;
  }
  const dates = decision?.approved_dates;
  if (decision?.by && row.status === "approved" && decision.approved_arrangement && dates?.start_date && dates?.end_date) {
    return <>
      <p>Recorded decision: Approved</p>
      <p>{decision.approved_arrangement}</p>
      <p>Approved dates{" "}<time dateTime={dates.start_date}>{dates.start_date}</time>{" to "}
        <time dateTime={dates.end_date}>{dates.end_date}</time></p>
    </>;
  }
  return <p>Decision status is unavailable.</p>;
}

export default function StaffTemporaryRequestDecision({ horse, requestId, row, readState, refresh, close }) {
  const { user, barnId, capture, locked, requestConfig } = useOperationalContext();
  const [version] = useState(() => sessionIdentity.version());
  const [phase, setPhase] = useState("draft");
  const [choice, setChoice] = useState("");
  const [notice, setNotice] = useState("");
  const busy = useRef(false);
  const issued = useRef(false);
  const currentIssuer = () => {
    const identity = sessionIdentity.get();
    return !locked && identity?.userId === user?.id && user?.id && sessionIdentity.credentialsCurrent()
      && version === sessionIdentity.version() && (activeBarn.get() || identity.barnId) === barnId;
  };

  async function check(current) {
    setPhase("checking");
    await refresh();
    if (current() && currentIssuer()) setPhase("observed");
  }

  async function submit(event) {
    event.preventDefault();
    const current = capture();
    if (busy.current || issued.current || phase !== "draft" || !current() || !currentIssuer()
        || !mayDecideService(user, barnId, horse, row) || row.id !== requestId) return;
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
    } else { setNotice("Choose a decision."); return; }

    busy.current = true;
    issued.current = true;
    setNotice("");
    setPhase("sending");
    try {
      try {
        await api.post(`/horses/${encodeURIComponent(horse.id)}/temporary-requests/${encodeURIComponent(requestId)}/decision`, body,
          { ...requestConfig, _expectedSessionVersion: version, _retried: true });
      } catch (error) {
        if (!current() || !currentIssuer()) return;
        const status = error?.response?.status;
        if (status === 409) setNotice("The request changed before this decision could be recorded.");
        else if ([401, 403, 404, 422].includes(status)) setNotice("The decision was refused.");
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

  if (!currentIssuer()) return null;
  if (phase !== "draft") {
    return <div className="space-y-2" aria-live="polite">
      {notice && <p>{notice}</p>}
      {phase === "sending" && <p>Sending decision…</p>}
      {phase === "checking" && <p>Checking the recorded decision…</p>}
      {phase === "observed" && <RecordedDecision row={row} />}
      {(phase === "uncertain" || (phase === "observed" && (!row || readState !== "ready"))) && (
        <button type="button" className="btn-secondary" onClick={recheck}>Check decision status</button>
      )}
      {phase === "observed" && <button type="button" className="btn-secondary" onClick={close}>Close decision</button>}
    </div>;
  }
  if (!mayDecideService(user, barnId, horse, row)) return null;
  return (
    <form aria-label="Decide temporary service request" onSubmit={submit} className="grid gap-3">
      <h3 className="font-semibold">Decision for {row.requested}</h3>
      {row.instructions && <p>Instructions · {row.instructions}</p>}
      {row.afterward_requested?.mode === "arrangement" && <p>Requested afterward · {row.afterward_requested.arrangement}</p>}
      {row.afterward_requested?.mode === "staff_review" && <p>Staff review requested afterward.</p>}
      <label className="grid gap-1">Decision
        <select className="input" required value={choice} onChange={event => { setChoice(event.target.value); setNotice(""); }}>
          <option value="">Choose a decision</option><option value="approve">Approve</option><option value="decline">Decline</option>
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
      {choice === "decline" && <label className="grid gap-1">Reason for declining
        <textarea className="input" name="reason" maxLength={1000} required /></label>}
      {notice && <p role="alert">{notice}</p>}
      <div className="flex gap-2">
        <button className="btn-primary" type="submit">Record decision</button>
        <button className="btn-secondary" type="button" onClick={close}>Cancel</button>
      </div>
    </form>
  );
}
