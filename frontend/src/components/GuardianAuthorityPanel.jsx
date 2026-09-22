// G1 WS-E (HLF-114): restricted or disputed guardian authority. A student
// manager narrows what a guardian may decide (by scope), marks the authority
// disputed, or lifts a restriction, always with a reason and, where there is
// one, the order's reference. The platform's guardian gate honours it at once.
import React, { useCallback, useEffect, useState } from "react";
import { Scale } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13.5px]";
const humanize = (v) => String(v || "").replace(/_/g, " ").toLowerCase();

export default function GuardianAuthorityPanel({ className = "" }) {
  const [students, setStudents] = useState(null);
  const [studentId, setStudentId] = useState("");
  const [links, setLinks] = useState([]);
  const [scopes, setScopes] = useState([]);
  const [editing, setEditing] = useState(null);
  const [picked, setPicked] = useState([]);
  const [disputed, setDisputed] = useState(false);
  const [reason, setReason] = useState("");
  const [evidence, setEvidence] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { api.get("/student-profiles").then((r) => setStudents(Array.isArray(r.data) ? r.data : [])).catch(() => setStudents(null)); }, []);
  const loadLinks = useCallback(() => { if (!studentId) { setLinks([]); return; } api.get(`/student-profiles/${studentId}/guardian-links`).then((r) => { setLinks(r.data?.links || []); setScopes(r.data?.authority_scopes || []); }).catch(() => setLinks([])); }, [studentId]);
  useEffect(() => { loadLinks(); }, [loadLinks]);
  if (!students) return null;

  const restrict = async (link) => {
    setBusy(true);
    try {
      await api.post(`/student-profiles/${studentId}/guardian-links/${link.id}/restrict`, { restricted_scopes: picked, disputed, reason: reason.trim(), evidence_reference: evidence.trim() || undefined });
      toast.success("Guardian authority restricted; the gate applies it now"); setEditing(null); setPicked([]); setDisputed(false); setReason(""); setEvidence(""); loadLinks();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not restrict"); }
    finally { setBusy(false); }
  };
  const lift = async (link) => {
    const why = window.prompt("Why is the restriction lifted?");
    if (!why || !why.trim()) return;
    try { await api.post(`/student-profiles/${studentId}/guardian-links/${link.id}/restrict/lift`, { reason: why.trim() }); toast.success("Restriction lifted"); loadLinks(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not lift"); }
  };
  const restricted = (l) => (l.restricted_scopes || []).length > 0 || (l.restricted_workflows || []).length > 0 || l.disputed;

  return (
    <Card className={className} data-testid="guardian-authority-panel">
      <div className="label-eyebrow mb-1">Guardians</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Scale className="w-5 h-5 text-equine-lilac" /> Guardian authority</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">When a court order, agreement or dispute limits what a guardian may decide, record it here with the reason. Lessons, messages, waivers and payments that need that authority are refused until it is lifted.</p>
      <select value={studentId} onChange={(e) => setStudentId(e.target.value)} data-testid="guardian-authority-student" className={`${input} mt-3`}><option value="">Choose a student…</option>{students.map((s) => <option key={s.id} value={s.id}>{s.full_name}</option>)}</select>
      {studentId && links.length === 0 && <div className="text-[13px] text-equine-platinum/60 mt-3">No guardian relationships on file.</div>}
      {links.map((l) => (
        <div key={l.id} className="py-3 hairline" data-testid={`guardian-link-${l.id}`}>
          <div className="flex items-start justify-between gap-3 flex-wrap">
            <div>
              <div className="text-equine-ivory">{l.guardian_name || l.guardian_user_id} <span className="text-equine-platinum/50 text-[12px]">{humanize(l.relationship)}{l.is_primary ? " · primary" : ""}</span></div>
              {restricted(l) ? (
                <div className="text-[12.5px] text-equine-clay mt-0.5" data-testid={`guardian-link-restriction-${l.id}`}>
                  {l.disputed ? "Authority disputed. " : ""}{(l.restricted_scopes || []).length ? `Restricted: ${l.restricted_scopes.map(humanize).join(", ")}. ` : ""}{l.restriction?.reason ? `Reason: ${l.restriction.reason}` : ""}{l.restriction?.evidence_reference ? ` (${l.restriction.evidence_reference})` : ""}{l.restriction?.set_at ? ` · ${fmtDate(l.restriction.set_at)}` : ""}
                </div>
              ) : <div className="text-[12.5px] text-equine-platinum/55 mt-0.5">Full authority</div>}
            </div>
            <div className="flex gap-2">
              <StatusPill tone={l.status === "active" ? (restricted(l) ? "warning" : "success") : "neutral"}>{l.status}</StatusPill>
              {l.status === "active" && editing !== l.id && <button type="button" onClick={() => { setEditing(l.id); setPicked(l.restricted_scopes || []); setDisputed(!!l.disputed); setReason(""); setEvidence(""); }} data-testid={`guardian-link-restrict-${l.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3">Restrict</button>}
              {restricted(l) && <button type="button" onClick={() => lift(l)} data-testid={`guardian-link-lift-${l.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3">Lift</button>}
            </div>
          </div>
          {editing === l.id && (
            <div className="mt-3 space-y-2" data-testid={`guardian-link-restrict-form-${l.id}`}>
              <div className="flex flex-wrap gap-3">
                {scopes.map((s) => <label key={s} className="flex items-center gap-1.5 text-[12.5px] text-equine-platinum/80"><input type="checkbox" checked={picked.includes(s)} onChange={(e) => setPicked(e.target.checked ? [...picked, s] : picked.filter((x) => x !== s))} data-testid={`guardian-scope-${s}`} /> {humanize(s)}</label>)}
              </div>
              <label className="flex items-center gap-2 text-[12.5px] text-equine-platinum/80"><input type="checkbox" checked={disputed} onChange={(e) => setDisputed(e.target.checked)} data-testid={`guardian-link-disputed-${l.id}`} /> Authority is disputed between guardians</label>
              <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason (required)" data-testid={`guardian-link-reason-${l.id}`} className={input} />
              <input value={evidence} onChange={(e) => setEvidence(e.target.value)} placeholder="Order or agreement reference (optional)" data-testid={`guardian-link-evidence-${l.id}`} className={input} />
              <div className="flex gap-2"><button type="button" disabled={!reason.trim() || (!picked.length && !disputed) || busy} onClick={() => restrict(l)} data-testid={`guardian-link-restrict-confirm-${l.id}`} className="btn-primary text-[12px] !py-1.5 !px-3 disabled:opacity-40">Apply restriction</button><button type="button" onClick={() => setEditing(null)} className="btn-secondary text-[12px] !py-1.5 !px-3">Cancel</button></div>
            </div>
          )}
        </div>
      ))}
    </Card>
  );
}
