import React, { useState, useRef } from "react";
import useRegisteredEditor from "../../hooks/useRegisteredEditor";
import { RecoveryStatus } from "../../context/InputRecoveryContext";
import { toast } from "sonner";
import { api } from "../../lib/api";

// FD-2026-09-09-31 — Assist: an EquineSync employee (a platform "Admin",
// distinct from a client's "Barn Admin") reaches any account, any horse, or
// any facility to help a user. Every read needs a stated reason and is
// audited (admin.assist.read.*) with the operator, the reason, the target,
// and whether the record holds a minor's data. Read-only.

const KINDS = [
  { key: "accounts", label: "Account", placeholder: "User id" },
  { key: "horses", label: "Horse", placeholder: "Horse id" },
  { key: "facilities", label: "Facility", placeholder: "Facility (barn) id" },
];

const Pretty = ({ value }) => (
  <pre className="text-[11.5px] leading-relaxed text-slate-700 bg-slate-50 border border-slate-200 rounded-lg p-3 overflow-x-auto max-h-96" data-testid="assist-json">
    {JSON.stringify(value, null, 2)}
  </pre>
);

const Section = ({ title, children, testId }) => (
  <section className="rounded-xl border border-slate-200 bg-white p-4" data-testid={testId}>
    <div className="text-[11px] tracking-[0.2em] uppercase text-slate-500 mb-2">{title}</div>
    {children}
  </section>
);

// The reason and the reference go in headers, percent-encoded, never in the URL:
// a URL lands in access logs, and a reason often names a person.
function assistHeaders(reason, caseRef) {
  const headers = { "X-Assist-Reason": encodeURIComponent(reason.trim()) };
  if (caseRef.trim()) headers["X-Assist-Case-Ref"] = encodeURIComponent(caseRef.trim());
  return headers;
}

export default function AdminAssist() {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const [kind, setKind] = useState("accounts");
  const [targetId, setTargetId] = useState("");
  const [reason, setReason] = useState("");
  const [caseRef, setCaseRef] = useState("");
  const [view, setView] = useState(null);
  const [busy, setBusy] = useState(false);
  const generation=useRef(0);
  const editor=useRegisteredEditor({adapter:"admin_assist_editor",subjectId:"assist",form:{kind,targetId,reason,caseRef},setForm:v=>{setKind(v.kind||"accounts");setTargetId(v.targetId||"");setReason(v.reason||"");setCaseRef(v.caseRef||"");},label:"Assistance request context",onLock:()=>{generation.current+=1;setView(null);setResults(null);setReason("");setCaseRef("");setTargetId("");}});

  const search = async (e) => {
    e.preventDefault();
    if (query.trim().length < 2) { toast.error("Type at least two characters."); return; }
    if(editor.locked)return;
    const current=editor.capture(),attempt=++generation.current;
    setBusy(true);
    try {
      const r = await api.get("/admin/portal/assist/search", { ...editor.requestConfig, params: { q: query.trim() } });
      if(current() && attempt===generation.current)setResults(r.data.items || []);
    } catch (err) {
      if(!current() || attempt!==generation.current)return;
      toast.error(err?.response?.data?.detail?.message || err?.response?.data?.detail || "Search failed.");
    } finally {
      if(current() && attempt===generation.current)setBusy(false);
    }
  };

  const open = async (e) => {
    e?.preventDefault();
    if (!targetId.trim()) { toast.error("Enter the id to open."); return; }
    if (reason.trim().length < 5) { toast.error("State why you are opening this record."); return; }
    if(editor.locked)return;
    const current=editor.capture(),attempt=++generation.current;
    setBusy(true);
    try {
      const r = await api.get(`/admin/portal/assist/${kind}/${encodeURIComponent(targetId.trim())}`, { ...editor.requestConfig, headers: assistHeaders(reason, caseRef) });
      if(current() && attempt===generation.current)setView({ kind, id: targetId.trim(), data: r.data });
    } catch (err) {
      if(!current() || attempt!==generation.current)return;
      const detail = err?.response?.data?.detail;
      toast.error((detail && detail.message) || detail || "Could not open that record.");
    } finally {
      if(current() && attempt===generation.current)setBusy(false);
    }
  };

  const pick = (row) => { setKind("accounts"); setTargetId(row.id); };

  return (
    <div className="space-y-4" data-testid="admin-assist-page">
      <RecoveryStatus recovery={editor.recovery} />
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Assist</h1>
        <p className="text-[13px] text-slate-600 mt-1 max-w-3xl">
          Reach any account, horse, or facility to help a user. You are acting as an EquineSync Admin; a client&apos;s
          facility administrator is a Barn Admin. Every read here is audited with your reason, the record you opened,
          and whether it holds a minor&apos;s data. Nothing on this page changes a record.
        </p>
      </div>

      <Section title="Find an account" testId="assist-search">
        <form onSubmit={search} className="flex flex-col sm:flex-row gap-2">
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Email, name, or user id" className="flex-1 border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="assist-search-input" />
          <button type="submit" disabled={busy || editor.locked} className="rounded-lg bg-slate-900 text-white px-4 py-2 text-[13px] disabled:opacity-50" data-testid="assist-search-submit">Search</button>
        </form>
        {results && (
          <ul className="mt-3 divide-y divide-slate-100" data-testid="assist-search-results">
            {results.length === 0 && <li className="py-2 text-[13px] text-slate-500">No accounts match.</li>}
            {results.map((row) => (
              <li key={row.id} className="py-2 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1 text-[13px]">
                <span className="text-slate-800">{row.full_name || "—"} <span className="text-slate-500">· {row.email}</span></span>
                <span className="text-slate-500">
                  {row.role}{row.role === "admin" ? " (Barn Admin)" : ""}{row.platform_role ? ` · Admin (EquineSync): ${row.platform_role}` : ""}
                  {" "}
                  <button type="button" className="underline text-slate-700" onClick={() => pick(row)} data-testid={`assist-pick-${row.id}`}>open</button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Open a record" testId="assist-open">
        <form onSubmit={open} className="grid grid-cols-1 sm:grid-cols-5 gap-2">
          <select value={kind} onChange={(e) => setKind(e.target.value)} className="border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="assist-kind">
            {KINDS.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}
          </select>
          <input value={targetId} onChange={(e) => setTargetId(e.target.value)} placeholder={KINDS.find((k) => k.key === kind)?.placeholder} className="border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="assist-target-id" />
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why you are opening it (audited)" className="border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="assist-reason" />
          <input value={caseRef} onChange={(e) => setCaseRef(e.target.value)} maxLength={120} placeholder="Ticket or incident ID (not a person's name)" aria-label="Ticket or incident ID, optional, not a person's name" className="border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="assist-case-ref" />
          <button type="submit" disabled={busy || editor.locked} className="rounded-lg bg-slate-900 text-white px-4 py-2 text-[13px] disabled:opacity-50" data-testid="assist-open-submit">Open</button>
        </form>
      </Section>

      {view && (
        <div className="space-y-3" data-testid="assist-view">
          <div className="flex flex-wrap items-center gap-2 text-[12px] text-slate-600">
            <span className="rounded-full bg-slate-100 px-2 py-0.5">{KINDS.find((k) => k.key === view.kind)?.label} · {view.id}</span>
            {view.data.includes_minor_data && <span className="rounded-full bg-amber-100 text-amber-800 px-2 py-0.5" data-testid="assist-minor-flag">Holds a minor&apos;s data — minimum necessary use</span>}
            <span className="rounded-full bg-slate-100 px-2 py-0.5">Audited with your reason</span>
          </div>
          {view.kind === "accounts" && (
            <>
              <Section title="Account" testId="assist-account"><Pretty value={view.data.user} /></Section>
              <Section title="Facility and memberships"><Pretty value={{ barn: view.data.barn, memberships: view.data.memberships }} /></Section>
              <Section title="Horses (owned and followed)"><Pretty value={view.data.horses} /></Section>
              <Section title="Ledger access grants held and issued"><Pretty value={view.data.grants} /></Section>
              <Section title="Invoices"><Pretty value={view.data.invoices} /></Section>
              <Section title="Support tickets"><Pretty value={view.data.support_tickets} /></Section>
              <Section title="Recent audit trail"><Pretty value={view.data.recent_audit} /></Section>
            </>
          )}
          {view.kind === "horses" && (
            <>
              <Section title="Horse, owner, trainer, facility" testId="assist-horse"><Pretty value={{ horse: view.data.horse, owner: view.data.owner, trainer: view.data.trainer, barn: view.data.barn }} /></Section>
              <Section title="Full ledger (no redaction)"><Pretty value={view.data.ledger} /></Section>
              <Section title="Grants and custodian removals"><Pretty value={{ grants: view.data.grants, custodian_removals: view.data.custodian_removals }} /></Section>
              <Section title="Service requests"><Pretty value={view.data.service_requests} /></Section>
            </>
          )}
          {view.kind === "facilities" && (
            <>
              <Section title="Facility" testId="assist-facility"><Pretty value={view.data.facility} /></Section>
              <Section title={`Barn Admins and members (${view.data.member_count})`}><Pretty value={{ barn_admins: view.data.barn_admins, members: view.data.members }} /></Section>
              <Section title={`Horses (${view.data.horse_count})`}><Pretty value={view.data.horses} /></Section>
              <Section title="Subscription and open support"><Pretty value={{ subscription: view.data.subscription, support_tickets_open: view.data.support_tickets_open }} /></Section>
            </>
          )}
        </div>
      )}
    </div>
  );
}
