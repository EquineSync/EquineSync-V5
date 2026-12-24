import AccessStudentSelection from "./AccessStudentSelection";
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Card, StatusPill } from "./Primitives";

/**
 * A guardian's stop-contact requests (FD-2026-09-20-02). The guardian lists
 * their own restrictions, records a new one for a student they actively
 * guard (one adult, or the whole barn), and withdraws one. The reason is
 * shown only here, to the guardian; admins and the restricted adult never
 * see it. Emergency communication is not built in pilot, and the copy says
 * where an emergency goes instead.
 */
export default function GuardianContactRestrictions({ className = "" }) {
  return <AccessStudentSelection name="access_contact_selection">{(studentId, onSelect) => <ContactRestrictionEditor key={studentId || "selection"} className={className} studentId={studentId} onSelect={onSelect} />}</AccessStudentSelection>;
}
function ContactRestrictionEditor({ className, studentId, onSelect }) {
  const [data, setData] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [form, setForm] = useState({ student_profile_id: studentId, scope: "adult", adult_user_id: "", reason: "" });
  const [busy, setBusy] = useState(false);
  const editor = useCareEditor({ name: "access_contact", subjectId: studentId, enabled: Boolean(studentId),
    form: { scope: form.scope, adult_user_id: form.adult_user_id, reason: form.reason },
    setForm: saved => setForm({ student_profile_id: studentId, scope: "adult", adult_user_id: "", reason: "", ...saved }),
    label: "Guardian contact restriction", holdsInput: saved => saved.scope !== "adult" || Boolean(saved.adult_user_id || saved.reason),
    onSuccess: (_result, action) => {
      if (action === "create") setForm({ student_profile_id: studentId, scope: "adult", adult_user_id: "", reason: "" });
      return load();
    }, onLock: () => { setData(null); setHidden(true); } });
  const read = editor.read;

  const load = useCallback(() => read("/minor-contact-restrictions")
    .then((r) => { setData(r.data); setHidden(r.data?.role !== "guardian"); })
    .catch((e) => { if (e?.response?.status === 403 || e?.response?.status === 404) setHidden(true); }), [read]);
  useEffect(() => { load(); }, [load]);

  if (hidden || !data) return null;
  const students = data.students || [];
  const adults = data.adults || [];
  const active = (data.items || []).filter((r) => r.status === "active");
  const withdrawn = (data.items || []).filter((r) => r.status !== "active");
  const nameOf = (id) => students.find((s) => s.id === id)?.full_name || id;
  const adultName = (id) => adults.find((a) => a.id === id)?.full_name || id;

  const submit = async (e) => {
    e.preventDefault(); if (editor.disabled) return;
    if (!form.student_profile_id) { toast.error("Choose the student"); return; }
    if (form.scope === "adult" && !form.adult_user_id) { toast.error("Choose the adult"); return; }
    setBusy(true);
    try {
      if (!await editor.execute("create", {
        student_profile_id: form.student_profile_id, scope: form.scope,
        adult_user_id: form.scope === "adult" ? form.adult_user_id : null, reason: form.reason || null,
      })) return;
      toast.success("Recorded. The platform will refuse their electronic contact until you withdraw this.");
    } catch (err) {
      const d = err?.response?.data?.detail;
      toast.error(typeof d === "string" ? d : d?.message || "Could not record the request");
    } finally { setBusy(false); }
  };

  const withdraw = async (id) => {
    if (editor.disabled) return;
    if (!window.confirm("Withdraw this request? Electronic contact will be allowed again.")) return;
    try { if (!await editor.execute("withdraw", { restriction_id: id })) return; toast.success("Withdrawn"); }
    catch { toast.error("Could not withdraw"); }
  };

  const input = "w-full bg-equine-card border border-equine-graphite/60 rounded-lg px-3 py-2 text-sm text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none";

  return (
    <Card hover={false} className={`mb-10 ${className}`} data-testid="guardian-contact-restrictions">
      <CareEditorStatus editor={editor} /><div className="label-eyebrow mb-1">Stop electronic contact</div>
      <div className="text-sm text-equine-inkMuted mb-4">
        As a guardian you can ask that a named adult, or the whole barn, not contact your minor electronically. EquineSync refuses their messages until you withdraw the request. System notices and your own messages are unaffected. In an emergency, an adult reaches you or the Barn Admin off-platform.
      </div>
      {/* Founder answer 13 (9 Nov 2026): a child under 13 with a guardian linked cannot sign in themselves. */}
      {students.filter((s) => s.login_state === "guardian_managed").map((s) => (
        <div key={s.id} className="text-sm text-equine-ink mb-3" data-testid={`guardian-login-state-${s.id}`}>
          {s.full_name}: login managed by you (signing in is turned off)
        </div>
      ))}
      <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-5">
        <select disabled={editor.busy || editor.pending || editor.locked} className={input} value={form.student_profile_id} data-testid="restriction-student"
                onChange={(e) => onSelect(e.target.value)}>
          <option value="">Student…</option>
          {students.map((s) => <option key={s.id} value={s.id}>{s.full_name}</option>)}
        </select>
        <select disabled={editor.busy || editor.pending || editor.locked} className={input} value={form.scope} data-testid="restriction-scope"
                onChange={(e) => setForm({ ...form, scope: e.target.value })}>
          <option value="adult">One adult</option>
          <option value="organization">The whole barn</option>
        </select>
        {form.scope === "adult" && (
          <select disabled={editor.busy || editor.pending || editor.locked} className={input} value={form.adult_user_id} data-testid="restriction-adult"
                  onChange={(e) => setForm({ ...form, adult_user_id: e.target.value })}>
            <option value="">Adult…</option>
            {adults.map((a) => <option key={a.id} value={a.id}>{a.full_name} ({(a.role || "").replace("_", " ")})</option>)}
          </select>
        )}
        <textarea disabled={editor.busy || editor.pending || editor.locked} className={`${input} md:col-span-2`} rows={2} placeholder="Reason (optional; only you see it)"
                  value={form.reason} data-testid="restriction-reason"
                  onChange={(e) => setForm({ ...form, reason: e.target.value })} />
        <div className="md:col-span-2">
          <button disabled={busy || editor.disabled} className="btn-primary text-sm disabled:opacity-50" data-testid="restriction-submit">
            {busy ? "Recording…" : "Record request"}
          </button>
        </div>
      </form>
      <div className="label-eyebrow mb-2">Active · {active.length}</div>
      {active.length === 0 && <div className="text-sm text-equine-inkMuted mb-3">No active requests.</div>}
      {active.map((r) => (
        <div key={r.id} className="flex items-center justify-between py-2 border-t border-equine-graphite/30 text-sm" data-testid={`restriction-${r.id}`}>
          <div>
            <span className="text-equine-ivory">{nameOf(r.student_profile_id)}</span>
            {" · "}{r.scope === "adult" ? `no contact from ${adultName(r.adult_user_id)}` : "no contact from the barn"}
            {r.reason && <div className="text-sm text-equine-inkMuted">{r.reason}</div>}
          </div>
          <div className="flex items-center gap-2">
            <StatusPill tone="warning">active</StatusPill>
            <button type="button" className="text-sm underline" disabled={editor.disabled || r.student_profile_id !== studentId} onClick={() => withdraw(r.id)} data-testid={`restriction-withdraw-${r.id}`}>Withdraw</button>
          </div>
        </div>
      ))}
      {withdrawn.length > 0 && (
        <div className="mt-3 text-sm text-equine-inkMuted" data-testid="restrictions-withdrawn">
          {withdrawn.length} withdrawn request{withdrawn.length > 1 ? "s" : ""} kept on record.
        </div>
      )}
    </Card>
  );
}
