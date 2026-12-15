import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import { isMinorAccount } from "../lib/billingAccess";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import SignInAgain from "../components/SignInAgain";

export default function OwnerTemporaryRequestSubmission(props) {
  const { user } = useAuth() || {};
  const adult = user?.minor_status?.toString().trim().toLowerCase() === "adult" || Boolean(user?.birthdate?.trim?.());
  if (!user?.id || !adult || isMinorAccount(user)) return null;
  return <RequestForm key={JSON.stringify([user.id, activeBarn.get(), props.horseId])} {...props} />;
}

function RequestForm({ horseId, path, refreshHistory }) {
  const { capture, requestConfig, locked } = useOperationalContext();
  const [version] = useState(() => sessionIdentity.version());
  const [phase, setPhase] = useState("draft");
  const [message, setMessage] = useState("");
  const [mode, setMode] = useState("");
  const [kind, setKind] = useState("service");
  const isCareChange = kind === "care_change";
  const [requestId, setRequestId] = useState(null);
  const busy = useRef(false);
  const issued = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  const current = () => {
    const identity = sessionIdentity.get();
    return alive.current && !locked && sessionIdentity.version() === version && sessionIdentity.credentialsCurrent()
      && identity?.userId === requestConfig._expectedUser
      && (activeBarn.get() || identity.barnId) === requestConfig._expectedBarn;
  };
  async function checkHistory(id, stillCurrent) {
    setPhase("checking");
    const rows = await refreshHistory();
    if (!stillCurrent() || !current()) return;
    const row = id && rows?.find(item => item.id === id);
    if (row && isCareChange && row.status === "pending") setPhase("carePending");
    else setPhase(row ? "confirmed" : "uncertain");
  }
  async function submit(event) {
    event.preventDefault();
    if (busy.current || issued.current || phase !== "draft") return;
    const stillCurrent = capture();
    if (!current() || !stillCurrent()) { setPhase("refused"); return; }
    const values = new FormData(event.currentTarget);
    const requested = values.get("requested")?.trim();
    const start = values.get("start_date");
    const end = values.get("end_date");
    const instructions = values.get("instructions")?.trim();
    const arrangement = values.get("arrangement")?.trim();
    if (!requested || !start || !end || end < start || !["arrangement", "staff_review"].includes(mode)
        || (mode === "arrangement" && !arrangement)) {
      setMessage("Describe the request, enter a valid date range and choose what should happen afterward.");
      return;
    }
    busy.current = true;
    issued.current = true;
    setPhase("sending");
    setMessage("");
    const body = { kind, requested, start_date: start, end_date: end,
      ...(instructions ? { instructions } : {}), afterward: mode === "arrangement" ? { mode, arrangement } : { mode } };
    try {
      // This write has no command key. Suppress the client's automatic replay after a 401.
      const { status, data } = await api.post(path, body, { ...requestConfig, _expectedSessionVersion: version, _retried: true });
      if (!stillCurrent() || !current()) return;
      if (status !== 201 || typeof data?.id !== "string" || !data.id || data.horse_id !== horseId
          || data.requested_by !== requestConfig._expectedUser || data.kind !== kind || data.status !== "pending") {
        setPhase("uncertain");
        return;
      }
      setRequestId(data.id);
      await checkHistory(data.id, stillCurrent);
    } catch (error) {
      if (!stillCurrent() || !current()) return;
      const status = error?.response?.status;
      if (status === 401) setPhase("signedOut");
      else if (status === 403 || status === 404) setPhase("refused");
      else if (status === 422) {
        issued.current = false;
        setPhase("draft");
        setMessage("Check the request description, dates and afterward choice.");
      } else setPhase("uncertain");
    } finally {
      busy.current = false;
    }
  }
  async function refresh() {
    if (busy.current || !current()) return;
    busy.current = true;
    try { await checkHistory(requestId, capture()); }
    finally { busy.current = false; }
  }
  if (locked || phase === "refused") return <p role="status">Request submission is unavailable.</p>;
  if (phase === "signedOut") return <SignInAgain testid="owner-service-submission" />;
  if (phase === "confirmed" || phase === "carePending") {
    return <div><p role="status">{phase === "carePending"
      ? "Care-change request recorded. It awaits review. Submitting this request did not change care instructions, tasks or medication."
      : "Request confirmed in history."}</p>
      <button type="button" className="btn-secondary" onClick={() => {
        issued.current = false; setRequestId(null); setKind("service"); setMode(""); setPhase("draft");
      }}>Start another request</button></div>;
  }
  if (phase === "uncertain" || phase === "checking") {
    return <div><p role="status">{phase === "checking" ? "Checking request history…" : requestId
      ? "The submitted request could not be confirmed in history."
      : "We could not confirm whether the request was recorded."}</p>
      {phase === "uncertain" && <button type="button" className="btn-secondary" onClick={refresh}>Refresh request history</button>}
    </div>;
  }
  return (
    <form aria-labelledby="owner-service-form-title" className="space-y-3" onSubmit={submit}>
      <h3 id="owner-service-form-title" className="font-display text-xl">{isCareChange ? "Request a temporary care change" : "Request a temporary service"}</h3>
      <label className="grid gap-1">Request type
        <select className="input" value={kind} disabled={phase === "sending"} onChange={event => {
          setKind(event.target.value); setMode(""); setMessage("");
        }}>
          <option value="service">Temporary service</option>
          <option value="care_change">Care change</option>
        </select>
      </label>
      <fieldset key={kind} className="grid gap-3" disabled={phase === "sending"}>
        {isCareChange && <p>Staff will review your request. Your horse’s care instructions, tasks and medication stay as they are when you submit.</p>}
        <label className="grid gap-1">{isCareChange ? "Requested care change" : "Requested service"}<input className="input" name="requested" required maxLength={300} /></label>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="grid gap-1">Start date<input className="input" type="date" name="start_date" required /></label>
          <label className="grid gap-1">End date<input className="input" type="date" name="end_date" required /></label>
        </div>
        <label className="grid gap-1">Instructions (optional)<textarea className="input" name="instructions" maxLength={2000} /></label>
        <label className="grid gap-1">Afterward
          <select className="input" value={mode} required onChange={event => setMode(event.target.value)}>
            <option value="">Choose what happens afterward</option>
            <option value="arrangement">Describe the arrangement</option>
            <option value="staff_review">Ask staff to review</option>
          </select>
        </label>
        {mode === "arrangement" && <label className="grid gap-1">Arrangement afterward
          <textarea className="input" name="arrangement" required maxLength={1000} /></label>}
        <button type="submit" className="btn-primary justify-self-start">{phase === "sending" ? "Submitting…" : "Submit request"}</button>
      </fieldset>
      {message && <p role="alert">{message}</p>}
    </form>
  );
}
