import React, { useState, useRef } from "react";
import { Link } from "react-router-dom";
import useRegisteredEditor from "../../hooks/useRegisteredEditor";
import { RecoveryStatus } from "../../context/InputRecoveryContext";
import { toast } from "sonner";
import { api } from "../../lib/api";
import { READ_WORDS, adminReadError, detailText } from "../../lib/adminErrorText";
import { useAuth } from "../../context/AuthContext";
import { canSeeAdminSection } from "../../lib/permissions";
import { useSupportSubject } from "./SupportSessionBanner";

// FD-2026-09-09-31 — Assist: an EquineSync employee (a platform "Admin",
// distinct from a client's "Barn Admin") reaches any account, any horse, or
// any facility to help a user. Every read needs a stated reason and is
// audited (admin.assist.read.*) with the operator, the reason, the target,
// and whether the record holds a minor's data. Read-only.
//
// FF-42-R006 — with IDENTITY_FEATURES=break_glass on, the server (routes/admin_portal/assist.py, core/break_glass.py)
// opens a horse's or a facility's records only on the reader's own open grant for that barn, and an account lookup
// lists horses and invoices without their records. This page does not ask whether that switch is on. It learns it from
// two answers only (a 403 whose detail has the code below, and an account view marked break_glass_limited), and says
// nothing about emergency access until one of them arrives.

const KINDS = [
  { key: "accounts", label: "Account", placeholder: "User id" },
  { key: "horses", label: "Horse", placeholder: "Horse id" },
  { key: "facilities", label: "Facility", placeholder: "Facility (barn) id" },
];

const EMERGENCY_NEEDED = "break_glass_required";
const EMERGENCY_ROUTE = "/admin/portal/emergency-access";
// A grant matches its operator and the privileged session that opened it (core/break_glass.active_grant_for), and only
// a super admin can hold one (OPERATOR_ROLE): a grant never opens anything for another person, or after signing in again.
const GRANT_YOURS = "A grant opens one barn's horse and facility records for you alone, on the sign-in that opened it, until it expires or you close it.";
// One open grant for each operator, whatever the barn: a second open is refused while one is open
// (core/break_glass.open_grant). A grant changes the Horse and Facility reads only. An account view's horses and
// invoices are cut to summary fields whenever the switch is on (routes/admin_portal/assist.py,
// core/break_glass.limit_account_view), grant or no grant; the rest of that view comes whole.
const GRANT_USE = "You can have one grant open at a time, whichever barn it is for. With it open, read that barn's records under Horse or Facility in Open a record; an account lookup lists horses and invoices in brief either way.";
// Shown where the refusal has the code and no sentence of its own. The server sends one today (core/break_glass.require_grant).
const NEEDS_GRANT = "These records need an open emergency access grant.";
// A grant is opened for a barn, and a refused horse read does not say which barn the horse is in. The account view does.
const HORSE_BARN = "A grant is opened for the horse's barn. An account lookup lists each of that account's horses with its barn id.";
const GRANT_NOT_YOURS = "Only a super admin can open emergency access, and a grant opens a barn's horse and facility records for that super admin alone.";

function EmergencyRule({ mayOpen }) {
  if (!mayOpen) return <span data-testid="assist-emergency-others">{GRANT_NOT_YOURS}</span>;
  return (
    <span data-testid="assist-emergency-yours">
      {GRANT_YOURS} {GRANT_USE} Open a grant, or close the one you have, in <Link to={EMERGENCY_ROUTE} className="underline" data-testid="assist-emergency-link">Emergency access</Link>.
    </span>
  );
}

const Pretty = ({ value }) => (
  <pre className="text-[14px] leading-relaxed text-equinesync-graphite/85 bg-equinesync-frost border border-equinesync-graphite/15 rounded-lg p-3 overflow-x-auto max-h-96" data-testid="assist-json">
    {JSON.stringify(value, null, 2)}
  </pre>
);

const Section = ({ title, children, testId }) => (
  <section className="rounded-xl border border-equinesync-graphite/15 bg-equine-surface p-4" data-testid={testId}>
    <div className="text-[14px] tracking-[0.2em] uppercase text-equinesync-graphite/75 mb-2">{title}</div>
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
  const { user } = useAuth();
  const mayOpenEmergency = canSeeAdminSection(user, "emergency_access");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const [kind, setKind] = useState("accounts");
  const [targetId, setTargetId] = useState("");
  const [reason, setReason] = useState("");
  const [caseRef, setCaseRef] = useState("");
  const [view, setView] = useState(null);
  const [needed, setNeeded] = useState(null);   // the read the server refused for want of a grant, in its words
  const [busy, setBusy] = useState(false);
  const generation=useRef(0);
  const editor=useRegisteredEditor({adapter:"admin_assist_editor",subjectId:"assist",form:{kind,targetId,reason,caseRef},setForm:v=>{setKind(v.kind||"accounts");setTargetId(v.targetId||"");setReason(v.reason||"");setCaseRef(v.caseRef||"");},label:"Assistance request context",onLock:()=>{generation.current+=1;setView(null);setNeeded(null);setResults(null);setReason("");setCaseRef("");setTargetId("");}});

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
      toast.error(adminReadError(err, "Search failed."));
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
    setNeeded(null);
    try {
      const r = await api.get(`/admin/portal/assist/${kind}/${encodeURIComponent(targetId.trim())}`, { ...editor.requestConfig, headers: assistHeaders(reason, caseRef) });
      // The reason and reference sent with this read stay with it: the support banner names them, and a later
      // edit to the boxes is not what this read was opened for.
      if(current() && attempt===generation.current)setView({ kind, id: targetId.trim(), data: r.data, reason: reason.trim(), caseRef: caseRef.trim() });
    } catch (err) {
      if(!current() || attempt!==generation.current)return;
      const detail = err?.response?.data?.detail;
      if (detail?.code === EMERGENCY_NEEDED) {
        // It stays on the page beside the form, with who can open a grant: a toast would be gone before that is read.
        const said = typeof detail.message === "string" && detail.message.trim() ? detail.message : NEEDS_GRANT;
        setNeeded({ kind, id: targetId.trim(), message: said });
        // What an earlier read of this same record put on the page is not the reader's to see now, so it goes.
        // A view of any other record, an account's among them, was read in its own right and stays.
        setView((shown) => (shown && shown.kind === kind && shown.id === targetId.trim() ? null : shown));
        return;
      }
      toast.error(detailText(detail, "Could not open that record.", READ_WORDS));
    } finally {
      if(current() && attempt===generation.current)setBusy(false);
    }
  };

  const pick = (row) => { setKind("accounts"); setTargetId(row.id); };

  // FF-42-R004: an account opened here is one person, so the support banner names them and the reason given.
  const person = view && view.kind === "accounts" ? (view.data?.user || {}) : null;
  useSupportSubject(person ? { name: person.full_name || person.email || view.id, reason: view.reason, caseRef: view.caseRef } : null);

  return (
    <div className="space-y-4" data-testid="admin-assist-page">
      <RecoveryStatus recovery={editor.recovery} />
      <div>
        <h1 className="text-xl font-semibold text-equinesync-graphite">Assist</h1>
        <p className="text-[14px] text-equinesync-graphite/75 mt-1 max-w-3xl">
          Look up an account, a horse or a facility to help a user. You are acting as an EquineSync Admin; a client&apos;s
          facility administrator is a Barn Admin. Every read here is audited with your reason, the record you opened,
          and whether it holds a minor&apos;s data. Nothing on this page changes a record.
        </p>
      </div>

      <Section title="Find an account" testId="assist-search">
        <form onSubmit={search} className="flex flex-col sm:flex-row gap-2">
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Email, name, or user id" className="flex-1 border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="assist-search-input" />
          <button type="submit" disabled={busy || editor.locked} className="rounded-lg bg-equinesync-action text-equinesync-onAction px-4 py-2 text-[14px] disabled:opacity-50" data-testid="assist-search-submit">Search</button>
        </form>
        {results && (
          <ul className="mt-3 divide-y divide-equinesync-graphite/10" data-testid="assist-search-results">
            {results.length === 0 && <li className="py-2 text-[14px] text-equinesync-graphite/75">No accounts match.</li>}
            {results.map((row) => (
              <li key={row.id} className="py-2 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1 text-[14px]">
                <span className="text-equinesync-graphite">{row.full_name || "—"} <span className="text-equinesync-graphite/75">· {row.email}</span></span>
                <span className="text-equinesync-graphite/75">
                  {row.role}{row.role === "admin" ? " (Barn Admin)" : ""}{row.platform_role ? ` · Admin (EquineSync): ${row.platform_role}` : ""}
                  {" "}
                  <button type="button" className="underline text-equinesync-graphite/85" onClick={() => pick(row)} data-testid={`assist-pick-${row.id}`}>open</button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Open a record" testId="assist-open">
        <form onSubmit={open} className="grid grid-cols-1 sm:grid-cols-5 gap-2">
          <select value={kind} onChange={(e) => setKind(e.target.value)} className="border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="assist-kind">
            {KINDS.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}
          </select>
          <input value={targetId} onChange={(e) => setTargetId(e.target.value)} placeholder={KINDS.find((k) => k.key === kind)?.placeholder} className="border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="assist-target-id" />
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why you are opening it (audited)" className="border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="assist-reason" />
          <input value={caseRef} onChange={(e) => setCaseRef(e.target.value)} maxLength={120} placeholder="Ticket or incident ID (not a person's name)" aria-label="Ticket or incident ID, optional, not a person's name" className="border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="assist-case-ref" />
          <button type="submit" disabled={busy || editor.locked} className="rounded-lg bg-equinesync-action text-equinesync-onAction px-4 py-2 text-[14px] disabled:opacity-50" data-testid="assist-open-submit">Open</button>
        </form>
        {needed && (
          <div role="alert" className="mt-3 border-l-2 border-equinesync-slate pl-3 text-[14px] text-equinesync-graphite space-y-1" data-testid="assist-emergency-needed">
            <p><span className="font-medium">Not opened: {KINDS.find((k) => k.key === needed.kind)?.label} · {needed.id}.</span> {needed.message}</p>
            <p><EmergencyRule mayOpen={mayOpenEmergency} /></p>
            {needed.kind === "horses" && mayOpenEmergency && <p data-testid="assist-emergency-barn">{HORSE_BARN}</p>}
          </div>
        )}
      </Section>

      {view && (
        <div className="space-y-3" data-testid="assist-view">
          <div className="flex flex-wrap items-center gap-2 text-[14px] text-equinesync-graphite/75">
            <span className="rounded-full bg-equinesync-graphite/5 px-2 py-0.5">{KINDS.find((k) => k.key === view.kind)?.label} · {view.id}</span>
            {view.data.includes_minor_data && <span className="rounded-full bg-equinesync-lilac/40 text-equinesync-graphite px-2 py-0.5" data-testid="assist-minor-flag">Holds a minor&apos;s data — minimum necessary use</span>}
            <span className="rounded-full bg-equinesync-graphite/5 px-2 py-0.5">Audited with your reason</span>
          </div>
          {view.kind === "accounts" && (
            <>
              {view.data.break_glass_limited && (
                <p className="text-[14px] text-equinesync-graphite" data-testid="assist-account-limited">
                  Emergency access is switched on, so this lookup lists the account&apos;s horses and invoices in brief, without their records.{" "}
                  {!needed && <EmergencyRule mayOpen={mayOpenEmergency} />}
                </p>
              )}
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
