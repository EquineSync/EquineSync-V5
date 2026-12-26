import AccessStudentSelection from "./AccessStudentSelection";
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
// G1 WS-E (HLF-114): restricted or disputed guardian authority. A student
// manager narrows what a guardian may decide (by scope), marks the authority
// disputed, or lifts a restriction, always with a reason and, where there is
// one, the order's reference. The platform's guardian gate honours it at once.
import { profileLabel } from "../lib/studentProfileLabel";
import React, { useCallback, useEffect, useState } from "react";
import { Scale } from "lucide-react";
import { toast } from "sonner";
import { fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[15px]";
const humanize = (v) => String(v || "").replace(/_/g, " ").toLowerCase();

export default function GuardianAuthorityPanel({ className = "" }) {
  return <AccessStudentSelection name="access_guardian_selection">{(studentId, onSelect) => <GuardianAuthorityEditor key={studentId || "selection"} className={className} studentId={studentId} onSelect={onSelect} />}</AccessStudentSelection>;
}
function GuardianAuthorityEditor({ className, studentId, onSelect }) {
  const [students, setStudents] = useState(null);
  const [links, setLinks] = useState([]);
  const [scopes, setScopes] = useState([]);
  const [loginState, setLoginState] = useState(null);
  const [editing, setEditing] = useState(null);
  const [picked, setPicked] = useState([]);
  const [disputed, setDisputed] = useState(false);
  const [reason, setReason] = useState("");
  const [evidence, setEvidence] = useState("");
  const [busy, setBusy] = useState(false);
  const [liftId, setLiftId] = useState(""); const [liftReason, setLiftReason] = useState("");
  const editor = useCareEditor({ name: "access_guardian", subjectId: studentId, enabled: Boolean(studentId),
    form: { editing, picked, disputed, reason, evidence, liftId, liftReason }, setForm: saved => { setEditing(saved.editing || null); setPicked(saved.picked || []); setDisputed(!!saved.disputed); setReason(saved.reason || ""); setEvidence(saved.evidence || ""); setLiftId(saved.liftId || ""); setLiftReason(saved.liftReason || ""); },
    label: "Guardian authority", holdsInput: saved => Boolean(saved.editing || saved.picked?.length || saved.disputed || saved.reason || saved.evidence || saved.liftId || saved.liftReason),
    onSuccess: (_result, action) => {
      if (action === "restrict") { setEditing(null); setPicked([]); setDisputed(false); setReason(""); setEvidence(""); }
      if (action === "lift") { setLiftId(""); setLiftReason(""); }
      return loadLinks();
    }, onLock: () => { setStudents(null); setLinks([]); } });
  const read = editor.read;

  useEffect(() => { read("/student-profiles").then((r) => setStudents(Array.isArray(r.data) ? r.data : [])).catch(() => setStudents(null)); }, [read]);
  const loadLinks = useCallback(() => { if (!studentId) { setLinks([]); return; } read(`/student-profiles/${studentId}/guardian-links`).then((r) => { setLinks(r.data?.links || []); setScopes(r.data?.authority_scopes || []); setLoginState(r.data?.login_state || null); }).catch(() => { setLinks([]); setLoginState(null); }); }, [studentId, read]);
  useEffect(() => { loadLinks(); }, [loadLinks]);
  if (!students) return null;

  const restrict = async (link) => {
    if (editor.disabled) return; setBusy(true);
    try {
      if (!await editor.execute("restrict", { link_id: link.id, ... { restricted_scopes: picked, disputed, reason: reason.trim(), evidence_reference: evidence.trim() || undefined } })) return;
      toast.success("Guardian authority restricted; the gate applies it now");
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not restrict"); }
    finally { setBusy(false); }
  };
  const lift = async (link) => {
    if (!liftReason.trim() || editor.disabled) return;
    try { if (!await editor.execute("lift", { link_id: link.id, reason: liftReason.trim() })) return; toast.success("Restriction lifted"); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not lift"); }
  };
  const restricted = (l) => (l.restricted_scopes || []).length > 0 || (l.restricted_workflows || []).length > 0 || l.disputed;

  return (
    <Card className={className} data-testid="guardian-authority-panel">
      <CareEditorStatus editor={editor} /><div className="label-eyebrow mb-1">Guardians</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Scale className="w-5 h-5 text-equine-lilac" /> Guardian Authority</h3>
      <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">When a court order, agreement or dispute limits what a guardian may decide, record it here with the reason. Lessons, messages, waivers and payments that need that authority are refused until it is lifted.</p>
      <select disabled={editor.busy || editor.pending || editor.locked} value={studentId} onChange={(e) => onSelect(e.target.value)} data-testid="guardian-authority-student" className={`${input} mt-3`}><option value="">Choose a student…</option>{students.map((s) => <option key={s.id} value={s.id}>{profileLabel(s)}</option>)}</select>
      {/* Founder answer 13 (9 Nov 2026): a child under 13 whose guardian is linked cannot sign in themselves. */}
      {studentId && loginState === "guardian_managed" && <div className="text-sm text-equine-ink mt-3" data-testid="guardian-authority-login-state">Login: managed by their guardian (signing in is turned off)</div>}
      {studentId && links.length === 0 && <div className="text-sm text-equine-inkMuted mt-3">No guardian relationships on file.</div>}
      {links.map((l) => (
        <div key={l.id} className="py-3 hairline" data-testid={`guardian-link-${l.id}`}>
          <div className="flex items-start justify-between gap-3 flex-wrap">
            <div>
              <div className="text-equine-ivory">{l.guardian_name || l.guardian_user_id} <span className="text-equine-inkMuted text-sm">{humanize(l.relationship)}{l.is_primary ? " · primary" : ""}</span></div>
              {restricted(l) ? (
                <div className="text-sm text-equine-clay mt-0.5" data-testid={`guardian-link-restriction-${l.id}`}>
                  {l.disputed ? "Authority disputed. " : ""}{(l.restricted_scopes || []).length ? `Restricted: ${l.restricted_scopes.map(humanize).join(", ")}. ` : ""}{l.restriction?.reason ? `Reason: ${l.restriction.reason}` : ""}{l.restriction?.evidence_reference ? ` (${l.restriction.evidence_reference})` : ""}{l.restriction?.set_at ? ` · ${fmtDate(l.restriction.set_at)}` : ""}
                </div>
              ) : <div className="text-sm text-equine-inkMuted mt-0.5">Full authority</div>}
            </div>
            <div className="flex gap-2">
              <StatusPill tone={l.status === "active" ? (restricted(l) ? "warning" : "success") : "neutral"}>{l.status}</StatusPill>
              {l.status === "active" && editing !== l.id && <button type="button" onClick={() => { setEditing(l.id); setPicked(l.restricted_scopes || []); setDisputed(!!l.disputed); setReason(""); setEvidence(""); }} data-testid={`guardian-link-restrict-${l.id}`} className="btn-secondary text-sm !py-1.5 !px-3">Restrict</button>}
              {restricted(l) && <button type="button" onClick={() => { setLiftId(l.id); setLiftReason(""); }} data-testid={`guardian-link-lift-${l.id}`} className="btn-secondary text-sm !py-1.5 !px-3">Lift</button>}
            </div>
          </div>
          {liftId === l.id && <div className="mt-3"><input disabled={editor.busy || editor.pending || editor.locked} aria-label="Reason for lifting restriction" value={liftReason} onChange={e => setLiftReason(e.target.value)} className={input} /><button type="button" className="btn-secondary" disabled={!liftReason.trim() || editor.disabled} onClick={() => lift(l)}>Confirm Lift</button><button type="button" onClick={() => editor.guardLeave(() => setLiftId(""))}>Cancel</button></div>}
          {editing === l.id && (
            <div className="mt-3 space-y-2" data-testid={`guardian-link-restrict-form-${l.id}`}>
              <div className="flex flex-wrap gap-3">
                {scopes.map((s) => <label key={s} className="flex items-center gap-1.5 text-sm text-equine-inkMuted"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={picked.includes(s)} onChange={(e) => setPicked(e.target.checked ? [...picked, s] : picked.filter((x) => x !== s))} data-testid={`guardian-scope-${s}`} /> {humanize(s)}</label>)}
              </div>
              <label className="flex items-center gap-2 text-sm text-equine-inkMuted"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={disputed} onChange={(e) => setDisputed(e.target.checked)} data-testid={`guardian-link-disputed-${l.id}`} /> Authority is disputed between guardians</label>
              <input disabled={editor.busy || editor.pending || editor.locked} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason (required)" data-testid={`guardian-link-reason-${l.id}`} className={input} />
              <input disabled={editor.busy || editor.pending || editor.locked} value={evidence} onChange={(e) => setEvidence(e.target.value)} placeholder="Order or agreement reference (optional)" data-testid={`guardian-link-evidence-${l.id}`} className={input} />
              <div className="flex gap-2"><button type="button" disabled={!reason.trim() || (!picked.length && !disputed) || busy || editor.disabled} onClick={() => restrict(l)} data-testid={`guardian-link-restrict-confirm-${l.id}`} className="btn-primary text-sm !py-1.5 !px-3 disabled:opacity-40">Apply Restriction</button><button type="button" onClick={() => editor.guardLeave(() => setEditing(null))} className="btn-secondary text-sm !py-1.5 !px-3">Cancel</button></div>
            </div>
          )}
        </div>
      ))}
    </Card>
  );
}
