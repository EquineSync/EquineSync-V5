import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

const readable = value => String(value || "Not recorded").replaceAll("_", " ");
const time = value => {
  if (typeof value !== "number") return value || "Not recorded";
  const date = new Date(value * 1000); return Number.isFinite(date.valueOf()) ? date.toISOString() : "Not recorded";
};
const amount = (cents, currency) => Number.isSafeInteger(cents) ? `${(cents / 100).toFixed(2)} ${currency || "USD"}` : "Not recorded";
const missing = "Historical authority or source details were not recorded. Current account information has not been substituted.";

function Proof({ evidence }) {
  if (!evidence?.available) return <p>{missing}</p>;
  return <>
    <p>{!evidence.actor?.id && evidence.provider?.authenticity ? "Attribution: Provider event or response" : `Role at action: ${readable(evidence.actor?.role)}`} · Amount: {amount(evidence.amount_cents, evidence.currency)}</p>
    {evidence.record?.status && <p>Invoice state at action: {readable(evidence.record.status)}{evidence.record.invoice_number ? ` · ${evidence.record.invoice_number}` : ""}</p>}
    <p>Source time: {time(evidence.times?.source_at)} · Effective or receipt date: {time(evidence.times?.effective_at)} · Recorded: {time(evidence.times?.recorded_at)}</p>
    {!!evidence.missing?.length && <p>Some attribution or reviewed-source details were not recorded.</p>}
    <details><summary>Attribution and source references</summary><dl>
      <dt>Actor reference</dt><dd>{evidence.actor?.id || "Not recorded"}</dd>
      <dt>Facility / payer references</dt><dd>{evidence.authority?.barn_id || "Not recorded"} / {evidence.authority?.owner_id || "Not recorded"}</dd>
      <dt>Operation reference</dt><dd>{evidence.operation_id || "Not recorded"}</dd>
      <dt>Reviewed base</dt><dd>{evidence.source?.reviewed_base_version || "Not recorded"}</dd>
      <dt>Source record version</dt><dd>{evidence.source?.record_version || "Not recorded"}</dd>
    </dl></details>
  </>;
}

// Explicit reads only. Download rechecks current access; no cached export or mutation.
export default function InvoiceFinancialEvidence({ invoiceId, contextKey, capture, requestConfig, locked = false }) {
  const scope = JSON.stringify([invoiceId, contextKey, locked]);
  const currentScope = useRef(scope); currentScope.current = scope;
  const generation = useRef(0), pending = useRef(false);
  const [view, setView] = useState(null);
  useEffect(() => {
    generation.current += 1; pending.current = false; setView(null);
    return () => { generation.current += 1; pending.current = false; };
  }, [scope]);
  const currentView = view?.scope === scope ? view : null;
  const close = () => { generation.current += 1; pending.current = false; setView(null); };
  const read = async download => {
    if (locked || pending.current || currentView?.denied) return;
    const epoch = ++generation.current, identity = scope, authorized = capture();
    const current = () => generation.current === epoch && currentScope.current === identity && authorized();
    pending.current = true; setView({ scope, busy: true });
    try {
      const { data } = await api.get(`/invoices/${encodeURIComponent(invoiceId)}/financial-evidence`, requestConfig);
      if (!current()) return;
      const lists = ["allocations", "commands", "registered_commands", "sends", "provider_events", "audit_events"];
      if (data?.invoice_id !== invoiceId || data?.evidence_version !== "invoice-evidence-v1" || !lists.every(key => Array.isArray(data[key]) && data[key].length <= 500)) throw new Error("Evidence unavailable");
      setView({ scope, data });
      if (download) {
        const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
        try {
          const link = document.createElement("a"); link.href = url; link.download = "invoice-audit-evidence.json";
          document.body.appendChild(link); link.click(); link.remove();
        } finally { URL.revokeObjectURL(url); }
      }
    } catch (error) {
      if (current()) setView({ scope, denied: [401, 403, 404].includes(error?.response?.status), message: "Invoice evidence is unavailable. Reopen the invoice to check current access and records." });
    } finally { if (current()) pending.current = false; }
  };
  const data = currentView?.data;
  if (locked) return null;
  return <section className="border rounded p-3 my-3 break-words" aria-label="Invoice audit evidence">
    <h4>Invoice audit evidence</h4>
    <p>Review recorded actions and their source references. Historical gaps remain visible; processor confirmation and externally recorded payments retain their separate evidence.</p>
    <button type="button" disabled={pending.current || currentView?.denied} onClick={() => read(false)}>Load invoice evidence</button>{" "}
    <button type="button" disabled={pending.current || currentView?.denied} onClick={() => read(true)}>Download audit evidence</button>
    {currentView && <button type="button" onClick={close}>Close evidence</button>}
    {currentView?.busy && <p role="status">Loading evidence…</p>}
    {currentView?.message && <p role="status">{currentView.message}</p>}
    {data && <>
      <p>{data.historical_notice}</p>{data.limited && <p role="status">This view has reached its record limit. The download contains the same bounded view.</p>}
      <h5>Original invoice creation</h5><Proof evidence={data.creation} />
      <h5>Recorded allocations</h5>{data.allocations.length ? <ul>{data.allocations.map((row, i) => <li key={row.id || i}><strong>{readable(row.kind)} · {amount(row.amount_cents, row.currency)}</strong>{Number.isSafeInteger(row.charged_refund_cents) && <p>Payer refund: {amount(row.charged_refund_cents, row.currency)} · Fee portion: {amount(row.fee_refund_cents, row.currency)}</p>}<Proof evidence={row.evidence} /></li>)}</ul> : <p>No allocation entries recorded.</p>}
      <h5>Financial commands</h5><ul>{data.commands.map((row, i) => <li key={row.id || i}>{readable(row.kind)} · {readable(row.state)}<Proof evidence={row.evidence} /></li>)}</ul>
      <h5>Send attempts</h5><ul>{data.sends.map((row, i) => <li key={row.request_id || i}>{readable(row.status)} · Email: {readable(row.delivery?.email?.status)} · Inbox: {readable(row.delivery?.in_app?.status)}<Proof evidence={row.evidence} /></li>)}</ul>
      <h5>First payer view</h5><Proof evidence={data.first_view} />
      <h5>Latest processor outcome</h5><Proof evidence={data.latest_processor_outcome} />
      <h5>Provider events</h5><ul>{data.provider_events.map((row, i) => <li key={row.id || i}>{readable(row.type)} · {readable(row.processing_status)}
        <p>Verification: {readable(row.first_delivery?.authenticity)} · Provider-created: {time(row.first_delivery?.source_created)} · First received: {time(row.first_delivery?.received_at)}</p>
        {row.historical_integrity_unavailable && <p>Original provider integrity evidence was not recorded.</p>}
        {row.last_delivery_matches_first === false && <p>Latest delivery content differs from the original recorded content.</p>}
        <details><summary>Event and integrity references</summary><p>{row.id} · {row.object_id}</p><p>{row.first_delivery?.raw_sha256 || "Original digest not recorded"}</p></details>
      </li>)}</ul>
      <h5>Recorded action history</h5><ul>{data.audit_events.map((row, i) => <li key={row.id || i}>{readable(row.action)} · {readable(row.outcome)} · {readable(row.actor_role)} · {time(row.ts)}</li>)}</ul>
      <details><summary>Registered review references</summary><ul>{data.registered_commands.map((row, i) => <li key={row.request_id || i}>{readable(row.action)} · {readable(row.state)} · Role at action: {readable(row.actor?.role)}<p>Request: {row.request_id} · Reviewed base: {row.base_version || "Not recorded"}</p></li>)}</ul></details>
    </>}
  </section>;
}
