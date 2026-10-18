import React, { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";

const ROOT = "/billing/import-observations";
const PROTOCOL = "financial-import-observation-v1";
const notice = "Unverified source evidence only. This is not a recorded payment or processor confirmation. It does not change invoices, balances, inventory or subscription access.";

function Allowed({ job, children }) {
  const user = useAuth()?.user;
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  if (!user?.id || !barn || !["admin", "barn_owner", "barn_manager"].includes(user.role) || isMinorAccount(user) ||
      user.disabled || [user.status, user.account_status].some(v => ["disabled", "suspended", "deleted"].includes(String(v || "").toLowerCase()))) return null;
  const key = JSON.stringify([user.id, barn, user.role, user.session_version, job?.id, job?.output_version]);
  return <Workspace key={key} barn={barn} job={job}>{children}</Workspace>;
}

function Workspace({ barn, job }) {
  const epoch = useRef(0), inFlight = useRef(false);
  const [locked, setLocked] = useState(false);
  const [state, setState] = useState({});
  useEffect(() => {
    const dispose = registerRecoveryLifecycle({ seal: async () => {
      epoch.current += 1; inFlight.current = false; setState({}); setLocked(true); return true;
    } });
    return () => { epoch.current += 1; dispose(); };
  }, []);
  const config = { headers: { "X-Active-Barn": barn } };
  const run = async action => {
    if (locked || inFlight.current || state.denied) return;
    inFlight.current = true;
    const sequence = ++epoch.current;
    setState(value => ({ ...value, busy: true, message: "" }));
    try {
      let data;
      if (action === "keep") {
        ({ data } = await api.post(ROOT, { job_id: job.id, output_version: job.output_version, confirm_unverified: true }, config));
        if (data?.protocol !== PROTOCOL || data.job_id !== job.id || data.output_version !== job.output_version || data.state !== "unverified") throw new Error("Unexpected receipt");
        if (epoch.current === sequence) setState({ saved: true, message: "Kept privately in your financial import review. No payment was recorded." });
      } else if (action === "receipt") {
        ({ data } = await api.get(`${ROOT}/receipt/${encodeURIComponent(job.id)}/${encodeURIComponent(job.output_version)}`, config));
        if (data?.protocol !== PROTOCOL || (data.observation && (data.observation.job_id !== job.id || data.observation.output_version !== job.output_version || data.observation.state !== "unverified"))) throw new Error("Unexpected receipt");
        if (epoch.current === sequence) setState({ saved: Boolean(data.observation), message: data.observation ? "This observation is already kept privately for financial review." : "No observation has been kept for this exact source version." });
      } else {
        ({ data } = await api.get(ROOT, config));
        if (data?.protocol !== PROTOCOL || !Array.isArray(data.observations) || data.observations.length > 100 || data.observations.some(row => row.protocol !== PROTOCOL || row.state !== "unverified")) throw new Error("Unexpected review list");
        if (epoch.current === sequence) setState({ data });
      }
    } catch (error) {
      if (epoch.current === sequence) setState({ unknown: action === "keep", denied: [401, 403, 404].includes(error?.response?.status),
        message: action === "keep" ? "The save outcome is not confirmed. Check this exact observation before retrying." : "Financial review is unavailable. Reopen the workspace to check current access." });
    } finally { if (epoch.current === sequence) inFlight.current = false; }
  };
  if (locked) return <p role="status">Private financial review is locked. Reopen this page after signing in.</p>;
  return <section className="rounded-xl border border-equine-hairline p-4 my-4" aria-label={job ? "Financial observation handoff" : "Financial import review"}>
    <h2 className="font-display text-xl">{job ? "Keep this source for financial review" : "Financial import review"}</h2>
    <p className="text-sm my-2">{notice}</p>
    {job ? <>
      <p className="text-sm my-2">Review the source claim and its basis above. Keeping it here records your review handoff and makes the evidence available only to you in Billing.</p>
      <p className="text-sm my-2">This separate review copy follows the seven-year financial consent and audit retention rule, or longer while on hold. Deleting the original AI draft does not delete this copy.</p>
      <button type="button" className="btn-secondary" disabled={state.busy || state.saved || state.unknown || state.denied} onClick={() => run("keep")}>Keep unverified observation</button>{" "}
      <button type="button" className="btn-secondary" disabled={state.busy || state.denied} onClick={() => run("receipt")}>Check saved observation</button>
      {state.saved && <Link to="/billing#financial-import-review" className="btn-secondary inline-block mt-2">Open financial import review</Link>}
    </> : <>
      <p className="text-sm my-2">These are your confirmed import handoffs. Compare each source with current financial records. Record any verified external payment separately on the correct invoice using its existing review controls.</p>
      <button type="button" className="btn-secondary" disabled={state.busy || state.denied} onClick={() => run("list")}>Load my import observations</button>
      {state.data && <>
        {state.data.limited && <p role="status">Showing the latest 100 observations.</p>}
        {!state.data.observations.length && <p>No import observations have been kept.</p>}
        <ul>{state.data.observations.map(row => <li key={row.id} className="border-t py-3">
          <strong>Unverified observation</strong>
          {row.observation?.source_claim && <p>Source claim (not verified): {row.observation.source_claim}</p>}
          <ul>{(row.observation?.basis || []).map((value, i) => <li key={i}>{value}</li>)}</ul>
          {(row.observation?.questions || []).map((value, i) => <p key={i}>{value}</p>)}
          <details><summary>Source references</summary><p className="break-all">AI draft {row.job_id} · Version {row.output_version}</p><p>Kept {row.created_at}</p></details>
        </li>)}</ul>
        <Link to="/ai-automation" className="btn-secondary inline-block">Review original AI drafts</Link>
      </>}
    </>}
    {state.busy && <p role="status">Checking financial review…</p>}
    {state.message && <p role="status">{state.message}</p>}
  </section>;
}

export function FinancialObservationHandoff({ job }) {
  if (!job?.id || !/^[a-f0-9]{64}$/.test(job.output_version || "") || !["invoice", "service_invoice"].includes(job.source_type)) return null;
  return <Allowed job={job} />;
}

export default function FinancialImportObservations() { return <div id="financial-import-review"><Allowed /></div>; }
