import React, { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import focusIfLost from "../lib/focusIfLost";
import { readFailure } from "../lib/readFailure";
import { refusalWords } from "../lib/refusalWords";
import useCareRead from "../hooks/useCareRead";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import SignInAgain from "../components/SignInAgain";

const WHY_NOT = {
  minor: "A temporary request can't be made from an account for someone under 18. Ask the barn about what your horse needs.",
  age_unknown: "A temporary request can't be made here, because we can't confirm your age. Ask the barn about what your horse needs.",
};
const choices = (items, label) => Array.isArray(items)
  && items.every(item => typeof item?.id === "string" && item.id && typeof item[label] === "string");

export default function OwnerTemporaryRequestSubmission(props) {
  const { user } = useAuth() || {};
  if (!user?.id) return null;
  return <RequestOptions key={JSON.stringify([user.id, activeBarn.get(), props.horseId])} {...props} />;
}

// The server says whether a request would be taken from this person, and which providers and documents it could name,
// by the tests the request itself meets. So the form shows exactly where it can be used, and says why where it can't.
function RequestOptions({ horseId, path, refreshHistory }) {
  const [options, setOptions] = useState({ state: "loading" });
  const sequence = useRef(0);
  const read = useCareRead(() => { sequence.current += 1; setOptions({ state: "refused" }); }, horseId);
  const load = useCallback(async () => {
    const attempt = ++sequence.current;
    let next;
    try {
      const { data } = await read(`${path}/options`);
      next = data?.horse_id === horseId && typeof data.may_ask === "boolean"
        && choices(data.providers, "name") && choices(data.documents, "title")
        ? { state: "ready", ...data } : { state: "failed" };
    } catch (error) {
      next = { state: readFailure(error) };
    }
    if (attempt !== sequence.current) return;
    // A failed re-read keeps the choices already shown, and what is typed beside them.
    setOptions(last => (next.state === "failed" && last.state === "ready" ? last : next));
  }, [read, path, horseId]);
  useEffect(() => {
    load();
    return () => { sequence.current += 1; };
  }, [load]);
  if (options.state === "loading") return <p role="status">Loading the request form…</p>;
  if (options.state === "signedOut") return <SignInAgain testid="owner-service-options" />;
  if (options.state === "refused") return <p role="status">Request submission is unavailable.</p>;
  if (options.state === "failed") {
    return <div><p role="alert">The request form could not be loaded.</p>
      <button type="button" className="btn-secondary" onClick={() => { setOptions({ state: "loading" }); load(); }}>Load the form again</button></div>;
  }
  if (!options.may_ask) return <p role="status">{WHY_NOT[options.why_not] || "Request submission is unavailable."}</p>;
  return <RequestForm horseId={horseId} path={path} refreshHistory={refreshHistory} options={options} refreshOptions={load} />;
}

function RequestForm({ horseId, path, refreshHistory, options, refreshOptions }) {
  const { capture, requestConfig, locked } = useOperationalContext();
  const [version] = useState(() => sessionIdentity.version());
  const [phase, setPhase] = useState("draft");
  const [message, setMessage] = useState("");
  const [mode, setMode] = useState("");
  const [kind, setKind] = useState("service");
  const isCareChange = kind === "care_change";
  const [requestId, setRequestId] = useState(null);
  const [sent, setSent] = useState(null);   // what the last request said, to compare with the list if its answer is lost
  const [compare, setCompare] = useState(false);
  const busy = useRef(false);
  const issued = useRef(false);
  const alive = useRef(true);
  const title = useRef(null);
  const submitButton = useRef(null);
  const focusNext = useRef(null);   // the button pressed goes away or is disabled, so this says where the keyboard goes
  useEffect(() => {
    if (phase !== "draft") return;
    focusIfLost(focusNext.current?.current);
    focusNext.current = null;
  }, [phase]);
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
    setCompare(!id && Array.isArray(rows));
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
    const provider = isCareChange ? null : values.get("provider_user_id");
    const documents = values.getAll("document_ids");
    if (!requested || !start || !end || end < start || !["arrangement", "staff_review"].includes(mode)
        || (mode === "arrangement" && !arrangement)) {
      setMessage("Describe the request, enter a valid date range and choose what should happen afterward.");
      return;
    }
    if (documents.length > options.max_documents) {
      setMessage(`Attach at most ${options.max_documents} documents.`);
      return;
    }
    busy.current = true;
    issued.current = true;
    setSent({ requested, start, end, instructions, arrangement, provider, documents });
    setCompare(false);
    setPhase("sending");
    setMessage("");
    const body = { kind, requested, start_date: start, end_date: end,
      ...(instructions ? { instructions } : {}), ...(provider ? { provider_user_id: provider } : {}),
      ...(documents.length ? { document_ids: documents } : {}),
      afterward: mode === "arrangement" ? { mode, arrangement } : { mode } };
    try {
      // This write has no command key: after a 401 the client renews the session but does not send it again.
      const { status, data } = await api.post(path, body, { ...requestConfig, _expectedSessionVersion: version, _renewOnly: true });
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
      if (error?.renewed) {   // refused before anything was written, and the session is renewed: the same press sends it
        issued.current = false;
        focusNext.current = submitButton;
        setPhase("draft");
        setMessage("Your sign-in was renewed and the request was not submitted. Select Submit request again.");
      } else if (status === 401) setPhase("signedOut");
      else if (status === 403 || status === 404) setPhase("refused");
      else if (status === 422) {
        issued.current = false;
        focusNext.current = submitButton;
        setPhase("draft");
        setMessage(refusalWords(error, "Check the request description, dates and afterward choice."));
        refreshOptions();   // a provider or document that has since gone is the usual reason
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
  function startAgain(keep) {
    issued.current = false;
    setRequestId(null);
    setCompare(false);
    setMessage("");
    if (!keep) { setSent(null); setKind("service"); setMode(""); }
    focusNext.current = title;
    setPhase("draft");
  }
  if (locked || phase === "refused") return <p role="status">Request submission is unavailable.</p>;
  if (phase === "signedOut") return <SignInAgain testid="owner-service-submission" />;
  if (phase === "confirmed" || phase === "carePending") {
    return <div><p role="status">{phase === "carePending"
      ? "Care-change request recorded. It awaits review. Submitting this request did not change care instructions, tasks or medication."
      : "Request confirmed in history."}</p>
      <button type="button" className="btn-secondary" onClick={() => startAgain(false)}>Start another request</button></div>;
  }
  if (phase === "uncertain" || phase === "checking") {
    return <div className="space-y-2"><p role="status">{phase === "checking" ? "Checking request history…" : requestId
      ? "The submitted request could not be confirmed in history."
      : "We could not confirm whether the request was recorded."}</p>
      {phase === "uncertain" && compare && sent && <p className="whitespace-pre-line break-words">
        Look for it in the list above: {sent.requested}, {sent.start} to {sent.end}. An earlier request can read the same, so check when it was asked.</p>}
      {phase === "uncertain" && <div className="flex flex-wrap gap-3">
        <button type="button" className="btn-secondary" onClick={refresh}>Refresh request history</button>
        {compare && <button type="button" className="btn-secondary" onClick={() => startAgain(false)}>It's in the list</button>}
        {compare && <button type="button" className="btn-secondary" onClick={() => startAgain(true)}>It isn't in the list</button>}
      </div>}
    </div>;
  }
  const offered = (items, id) => items.some(item => item.id === id);
  const gone = Boolean(sent) && ((sent.provider && !offered(options.providers, sent.provider))
    || sent.documents.some(id => !offered(options.documents, id)));
  return (
    <form aria-labelledby="owner-service-form-title" className="space-y-3" onSubmit={submit}>
      <h3 id="owner-service-form-title" ref={title} tabIndex={-1} className="font-display text-xl">{isCareChange ? "Request a temporary care change" : "Request a temporary service"}</h3>
      <label className="grid gap-1">Request type
        <select className="input" value={kind} disabled={phase === "sending"} onChange={event => {
          setKind(event.target.value); setMode(""); setMessage(""); setSent(null);
        }}>
          <option value="service">Temporary service</option>
          <option value="care_change">Care change</option>
        </select>
      </label>
      <fieldset key={kind} className="grid gap-3" disabled={phase === "sending"}>
        {isCareChange && <p>Staff will review your request. Your horse’s care instructions, tasks and medication stay as they are when you submit.</p>}
        <label className="grid gap-1">{isCareChange ? "Requested care change" : "Requested service"}<input className="input" name="requested" required maxLength={300} defaultValue={sent?.requested} /></label>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="grid gap-1">Start date<input className="input" type="date" name="start_date" required defaultValue={sent?.start} /></label>
          <label className="grid gap-1">End date<input className="input" type="date" name="end_date" required defaultValue={sent?.end} /></label>
        </div>
        <label className="grid gap-1">Instructions (optional)<textarea className="input" name="instructions" maxLength={2000} defaultValue={sent?.instructions} /></label>
        {!isCareChange && (options.providers.length ? <div className="grid gap-1">
          <label className="grid gap-1">Provider (optional)
            <select className="input" name="provider_user_id" defaultValue={sent?.provider || ""} aria-describedby="owner-service-provider-note">
              <option value="">No one in particular</option>
              {options.providers.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          <span id="owner-service-provider-note" className="text-sm text-equine-inkMuted">If the request is approved, they can read it, its instructions and the approved arrangement while they have access to this horse.{options.documents.length > 0 && " Attaching a document here doesn't share it with them."}</span>
        </div> : <p className="text-sm text-equine-inkMuted">There's no provider a request for this horse can name now.</p>)}
        {options.documents.length > 0 && <fieldset className="grid gap-1">
          <legend>Documents to attach (optional, at most {options.max_documents})</legend>
          {options.documents.map(item => <label key={item.id} className="flex min-h-[44px] items-center gap-2">
            <input type="checkbox" name="document_ids" value={item.id} defaultChecked={sent?.documents.includes(item.id)} />
            <span className="break-words">{item.title}</span>
          </label>)}
          {options.more_documents === true && <p className="text-sm text-equine-inkMuted">Older documents aren't listed here.</p>}
        </fieldset>}
        {gone && <p role="status">Something you chose is no longer listed here, so it isn't selected now. Check your choices before you submit.</p>}
        <label className="grid gap-1">Afterward
          <select className="input" value={mode} required onChange={event => setMode(event.target.value)}>
            <option value="">Choose what happens afterward</option>
            <option value="arrangement">Describe the arrangement</option>
            <option value="staff_review">Ask staff to review</option>
          </select>
        </label>
        {mode === "arrangement" && <label className="grid gap-1">Arrangement afterward
          <textarea className="input" name="arrangement" required maxLength={1000} defaultValue={sent?.arrangement} /></label>}
        <button type="submit" ref={submitButton} className="btn-primary justify-self-start">{phase === "sending" ? "Submitting…" : "Submit request"}</button>
      </fieldset>
      {message && <p role="alert">{message}</p>}
    </form>
  );
}
