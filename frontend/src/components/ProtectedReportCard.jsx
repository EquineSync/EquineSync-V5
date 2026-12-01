import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
// G1 WS-E (HLF-115): a protected safeguarding report. Anyone in the barn can
// raise a concern about an adult; only the barn's safeguarding leads who are
// not its subject read it; it is never copied to a guardian; and while it is
// open and names a student, that guardian is not copied on messages to the
// student. Staff may name the person from the student's guardians. Founder
// C48: after a substantiated or referred close the guardian stays withheld
// until a safeguarding lead lets them back in here.
import React, { useCallback, useEffect, useState } from "react";
import { ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13.5px]";
const STAFF = ["admin", "barn_manager", "trainer", "groom", "working_student"];
const LEADS = ["admin", "barn_manager"];

export default function ProtectedReportCard({ className = "" }) {
  const { user } = useAuth();
  const isStaff = STAFF.includes(user?.role);
  const isLead = LEADS.includes(user?.role);
  const [open, setOpen] = useState(false);
  const [details, setDetails] = useState("");
  const [about, setAbout] = useState("");
  const [studentId, setStudentId] = useState("");
  const [guardianId, setGuardianId] = useState("");
  const [anonymous, setAnonymous] = useState(false);
  const [students, setStudents] = useState([]);
  const [guardians, setGuardians] = useState([]);
  const [reports, setReports] = useState(null);
  const [closing, setClosing] = useState(() => new URLSearchParams(window.location.search).get("report") || null);
  const [busy, setBusy] = useState(false);
  const editor = useCareEditor({ name: "access_report", subjectId: null, form: { details, about, studentId, guardianId, anonymous },
    setForm: saved => { setDetails(saved.details || ""); setAbout(saved.about || ""); setStudentId(saved.studentId || ""); setGuardianId(saved.guardianId || ""); setAnonymous(!!saved.anonymous); },
    label: "Private safeguarding concern", onRestore: () => setOpen(true), onSuccess: () => load(), onLock: () => { setReports(null); setStudents([]); setGuardians([]); } });
  const read = editor.read;

  const load = useCallback(() => read("/safeguarding/reports").then((r) => setReports(r.data)).catch(() => setReports(null)), [read]);
  useEffect(() => { load(); if (isStaff) read("/student-profiles").then((r) => setStudents(Array.isArray(r.data) ? r.data : [])).catch(() => setStudents([])); }, [isStaff, read, load]);
  useEffect(() => { let current = true; setGuardians([]); if (studentId) read(`/student-profiles/${studentId}/guardian-links`).then((r) => { if (current) setGuardians((r.data?.links || []).filter((l) => l.status === "active")); }).catch(() => { if (current) setGuardians([]); }); return () => { current = false; }; }, [studentId, read]);

  const submit = async (e) => {
    e.preventDefault(); if (editor.disabled) return; setBusy(true);
    try {
      if (!await editor.execute("create", { details: details.trim(), about_user_id: guardianId || undefined, about_description: about.trim() || undefined, student_profile_id: studentId || undefined, anonymous })) return;
      toast.success("Report opened. Only the barn's safeguarding leads can read it.");
      setDetails(""); setAbout(""); setStudentId(""); setGuardianId(""); setAnonymous(false); setOpen(false); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not open the report."); }
    finally { setBusy(false); }
  };


  return (
    <Card hover={false} className={className} data-testid="protected-report-card">
      <CareEditorStatus editor={editor} />
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="label-eyebrow mb-1 flex items-center gap-2"><ShieldAlert className="w-3.5 h-3.5 text-equine-clay" /> Protected reporting</div>
          <div className="text-[13px] text-equine-inkMuted max-w-2xl">A concern about an adult at the barn. Only the barn's safeguarding leads read it, never the person it is about and never a guardian. A report about a current guardian withholds messages and notices about the student. If the person becomes the guardian later, it withholds rider profile link notices. After a substantiated or referred close, a safeguarding lead must restore the affected notices.</div>
        </div>
        {!open && <button type="button" onClick={() => setOpen(true)} data-testid="protected-report-open" className="btn-secondary text-[12px] !py-2 !px-3">Report a concern</button>}
      </div>
      {open && (
        <form onSubmit={submit} className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-3" data-testid="protected-report-form">
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">What happened (required)</div><textarea disabled={editor.busy || editor.pending || editor.locked} rows={3} value={details} onChange={(e) => setDetails(e.target.value)} data-testid="protected-report-details" className={input} /></label>
          {isStaff && (
            <label className="block"><div className="label-eyebrow mb-1.5">Student concerned (optional)</div>
              <select disabled={editor.busy || editor.pending || editor.locked} value={studentId} onChange={(e) => { setGuardianId(""); setStudentId(e.target.value); }} data-testid="protected-report-student" className={input}><option value="">None</option>{students.map((s) => <option key={s.id} value={s.id}>{s.full_name}</option>)}</select></label>
          )}
          {isStaff && guardians.length > 0 && (
            <label className="block"><div className="label-eyebrow mb-1.5">About this guardian</div>
              <select disabled={editor.busy || editor.pending || editor.locked} value={guardianId} onChange={(e) => setGuardianId(e.target.value)} data-testid="protected-report-guardian" className={input}><option value="">Not a guardian</option>{guardians.map((g) => <option key={g.id} value={g.guardian_user_id}>{g.guardian_name || g.guardian_user_id}</option>)}</select></label>
          )}
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Who it is about (name or description)</div><input disabled={editor.busy || editor.pending || editor.locked} value={about} onChange={(e) => setAbout(e.target.value)} data-testid="protected-report-about" className={input} /></label>
          <label className="flex items-center gap-2 text-[12.5px] text-equine-inkMuted"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={anonymous} onChange={(e) => setAnonymous(e.target.checked)} data-testid="protected-report-anonymous" /> Keep my name off the report the leads see</label>
          <div className="flex justify-end gap-2"><button type="button" onClick={() => editor.guardLeave(() => setOpen(false))} className="btn-secondary text-[12px]">Cancel</button><button type="submit" disabled={details.trim().length < 10 || busy || editor.disabled} data-testid="protected-report-submit" className="btn-primary text-[12px] disabled:opacity-40">Open protected report</button></div>
        </form>
      )}
      {reports && reports.mine.length > 0 && (
        <div className="mt-3" data-testid="protected-report-mine">
          <div className="label-eyebrow mb-1.5">Reports you opened</div>
          {reports.mine.map((r) => <div key={r.id} className="py-1.5 hairline text-[12.5px] text-equine-inkMuted flex justify-between gap-3"><span>{fmtDate(r.created_at)}{r.about_description ? ` · ${r.about_description}` : ""}</span><StatusPill tone={r.status === "open" ? "warning" : "neutral"}>{r.status}{r.outcome ? ` · ${String(r.outcome).replace(/_/g, " ")}` : ""}</StatusPill></div>)}
        </div>
      )}
      {isLead && reports && (
        <div className="mt-4" data-testid="protected-report-leads">
          <div className="label-eyebrow mb-1.5">Open reports (safeguarding leads)</div>
          {reports.reports.length === 0 ? <div className="text-[12.5px] text-equine-inkMuted">None open.</div> : reports.reports.map((r) => (
            <div key={r.id} className="py-2 hairline" data-testid={`protected-report-${r.id}`}>
              <div className="text-[13px] text-equine-ivory">{r.details}</div>
              <div className="text-[12px] text-equine-inkMuted">{fmtDate(r.created_at)} · {r.anonymous ? "reporter withheld" : `by ${r.reported_by_name}`}{r.about_description ? ` · about ${r.about_description}` : r.about_role ? ` · about a ${String(r.about_role).replace(/_/g, " ")}` : ""}{!(r.reported_by_user_id && r.reported_by_user_id === user?.id) && (r.guardian_notice_scope === "rider_link"
                ? " · rider profile link notices withheld" : (r.guardian_notice_scope === "all" || r.guardian_notice_exception) ? " · guardian-notice exception in force" : "")}</div>
              {r.reported_by_user_id && r.reported_by_user_id === user?.id ? (
                <div className="text-[12px] text-equine-inkMuted mt-2" data-testid={`protected-report-own-${r.id}`}>You filed this report, so another safeguarding lead closes it.</div>
              ) : closing !== r.id ? (
                <button type="button" onClick={() => { setClosing(r.id); }} data-testid={`protected-report-close-${r.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3 mt-2">Close with outcome</button>
              ) : (
                <ProtectedReportCloseForm key={r.id} report={r} onSaved={() => { setClosing(null); load(); }} onClose={() => setClosing(null)} />
              )}
            </div>
          ))}
          {(reports.withholding || []).length > 0 && (
            <div className="mt-4" data-testid="protected-report-withholding">
              <div className="label-eyebrow mb-1.5">Closed, guardian still withheld</div>
              {reports.withholding.map((r) => (
                <div key={r.id} className="py-2 hairline" data-testid={`protected-report-withheld-${r.id}`}>
                  <div className="text-[13px] text-equine-ivory">{r.guardian_name}, guardian of {r.student_name}</div>
                  <div className="text-[12px] text-equine-inkMuted">{fmtDate(r.closed_at)} · closed {String(r.outcome).replace(/_/g, " ")}{r.closed_by_name ? ` by ${r.closed_by_name}` : ""}{r.about_description ? ` · about ${r.about_description}` : ""}</div>
                  <div className="text-[12.5px] text-equine-inkMuted">{r.guardian_notice_scope === "rider_link"
                    ? `${r.guardian_name} does not receive rider profile link notices about ${r.student_name} until a safeguarding lead restores them.`
                    : `${r.guardian_name} gets no messages or notices about ${r.student_name} until a safeguarding lead lets them back in.`}</div>
                  <ProtectedReportRestore report={r} onSaved={load} />
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

function ProtectedReportCloseForm({ report, onSaved, onClose }) {
  const [form, setForm] = useState({ outcome: "referred_externally", note: "" });
  const editor = useCareEditor({ name: "access_report_close", subjectId: report.id, form, setForm, label: "Protected report outcome", onSuccess: onSaved });
  const submit = async () => { if (!form.note.trim() || editor.disabled) return; if (await editor.execute("close", { outcome: form.outcome, note: form.note.trim() })) toast.success("Report closed"); };
  return <div className="mt-2 grid grid-cols-1 md:grid-cols-3 gap-2"><CareEditorStatus editor={editor} />
    <select disabled={editor.busy || editor.pending || editor.locked} value={form.outcome} onChange={e => setForm({ ...form, outcome: e.target.value })} data-testid={`protected-report-outcome-${report.id}`} className={input}><option value="substantiated">Substantiated</option><option value="unsubstantiated">Unsubstantiated</option><option value="referred_externally">Referred externally</option><option value="withdrawn">Withdrawn</option></select>
    <input disabled={editor.busy || editor.pending || editor.locked} value={form.note} onChange={e => setForm({ ...form, note: e.target.value })} placeholder="Closing note (required)" data-testid={`protected-report-note-${report.id}`} className={`${input} md:col-span-2`} />
    <div className="md:col-span-3 flex gap-2"><button type="button" disabled={!form.note.trim() || editor.disabled} onClick={submit} data-testid={`protected-report-confirm-${report.id}`} className="btn-primary">Close report</button><button type="button" onClick={() => editor.guardLeave(onClose)} className="btn-secondary">Keep open</button></div>
  </div>;
}

function restoredNoticeMessage(result, report) {
  switch (result?.guardian_notice_scope) {
    case "rider_link":
      return "Another report still withholds rider profile link notices.";
    case "all":
      return "Another report still keeps this guardian off the student's messages and notices.";
    case "none":
      return report.guardian_notice_scope === "rider_link" ? "Rider profile link notices are restored for this guardian."
        : "The guardian is back on the student's messages and notices";
    default:
      return result?.guardian_withheld === true
        ? "Restored on this report. Another report still keeps this guardian off some notices. Check the current safeguarding list."
        : "Restored on this report. Check the current safeguarding list for any remaining holds.";
  }
}

function ProtectedReportRestore({ report, onSaved }) {
  const [confirming, setConfirming] = useState(false);
  const editor = useCareEditor({ name: "access_report_close", subjectId: report.id, form: {}, setForm: () => {},
    label: "Let the guardian back in", onSuccess: (receipt, action) => {
      // A confirmed save or receipt check can remove this row when the list reloads.
      if (action === "restore") toast.success(restoredNoticeMessage(receipt?.result ?? receipt, report));
      if (action === "close") toast.success("Report closed");
      return onSaved();
    } });
  const restore = () => { if (!editor.disabled) return editor.execute("restore", {}); };
  return <div className="mt-2 flex flex-wrap gap-2 items-center"><CareEditorStatus editor={editor} />
    {!confirming
      ? <button type="button" onClick={() => setConfirming(true)} data-testid={`protected-report-restore-${report.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3">Let the guardian back in</button>
      : <><button type="button" disabled={editor.disabled} onClick={restore} data-testid={`protected-report-restore-confirm-${report.id}`} className="btn-primary text-[12px]">Confirm: let them back in</button>
          <button type="button" onClick={() => setConfirming(false)} className="btn-secondary text-[12px]">Keep withheld</button></>}
  </div>;
}
