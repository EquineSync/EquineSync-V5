// G1 WS-E (HLF-115): a protected safeguarding report. Anyone in the barn can
// raise a concern about an adult; only the barn's safeguarding leads who are
// not its subject read it; it is never copied to a guardian; and while it is
// open and names a student, that guardian is not copied on messages to the
// student. Staff may name the person from the student's guardians.
import React, { useEffect, useState } from "react";
import { ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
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
  const [closing, setClosing] = useState(null);
  const [outcome, setOutcome] = useState("referred_externally");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = () => api.get("/safeguarding/reports").then((r) => setReports(r.data)).catch(() => setReports(null));
  useEffect(() => { load(); if (isStaff) api.get("/student-profiles").then((r) => setStudents(Array.isArray(r.data) ? r.data : [])).catch(() => setStudents([])); }, [isStaff]);
  useEffect(() => { setGuardianId(""); if (studentId) api.get(`/student-profiles/${studentId}/guardian-links`).then((r) => setGuardians((r.data?.links || []).filter((l) => l.status === "active"))).catch(() => setGuardians([])); else setGuardians([]); }, [studentId]);

  const submit = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      await api.post("/safeguarding/reports", { details: details.trim(), about_user_id: guardianId || undefined, about_description: about.trim() || undefined, student_profile_id: studentId || undefined, anonymous });
      toast.success("Report opened. Only the barn's safeguarding leads can read it.");
      setDetails(""); setAbout(""); setStudentId(""); setGuardianId(""); setAnonymous(false); setOpen(false); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not open the report."); }
    finally { setBusy(false); }
  };
  const close = async (r) => {
    setBusy(true);
    try { await api.post(`/safeguarding/reports/${r.id}/close`, { outcome, note: note.trim() }); toast.success("Report closed"); setClosing(null); setNote(""); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not close the report."); }
    finally { setBusy(false); }
  };

  return (
    <Card hover={false} className={className} data-testid="protected-report-card">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="label-eyebrow mb-1 flex items-center gap-2"><ShieldAlert className="w-3.5 h-3.5 text-equine-clay" /> Protected reporting</div>
          <div className="text-[13px] text-equine-platinum/70 max-w-2xl">A concern about an adult at the barn. Only the barn's safeguarding leads read it, never the person it is about and never a guardian. While it is open, that guardian is not copied on messages to the student.</div>
        </div>
        {!open && <button type="button" onClick={() => setOpen(true)} data-testid="protected-report-open" className="btn-secondary text-[12px] !py-2 !px-3">Report a concern</button>}
      </div>
      {open && (
        <form onSubmit={submit} className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-3" data-testid="protected-report-form">
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">What happened (required)</div><textarea rows={3} value={details} onChange={(e) => setDetails(e.target.value)} data-testid="protected-report-details" className={input} /></label>
          {isStaff && (
            <label className="block"><div className="label-eyebrow mb-1.5">Student concerned (optional)</div>
              <select value={studentId} onChange={(e) => setStudentId(e.target.value)} data-testid="protected-report-student" className={input}><option value="">None</option>{students.map((s) => <option key={s.id} value={s.id}>{s.full_name}</option>)}</select></label>
          )}
          {isStaff && guardians.length > 0 && (
            <label className="block"><div className="label-eyebrow mb-1.5">About this guardian</div>
              <select value={guardianId} onChange={(e) => setGuardianId(e.target.value)} data-testid="protected-report-guardian" className={input}><option value="">Not a guardian</option>{guardians.map((g) => <option key={g.id} value={g.guardian_user_id}>{g.guardian_name || g.guardian_user_id}</option>)}</select></label>
          )}
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Who it is about (name or description)</div><input value={about} onChange={(e) => setAbout(e.target.value)} data-testid="protected-report-about" className={input} /></label>
          <label className="flex items-center gap-2 text-[12.5px] text-equine-platinum/70"><input type="checkbox" checked={anonymous} onChange={(e) => setAnonymous(e.target.checked)} data-testid="protected-report-anonymous" /> Keep my name off the report the leads see</label>
          <div className="flex justify-end gap-2"><button type="button" onClick={() => setOpen(false)} className="btn-secondary text-[12px]">Cancel</button><button type="submit" disabled={details.trim().length < 10 || busy} data-testid="protected-report-submit" className="btn-primary text-[12px] disabled:opacity-40">Open protected report</button></div>
        </form>
      )}
      {reports && reports.mine.length > 0 && (
        <div className="mt-3" data-testid="protected-report-mine">
          <div className="label-eyebrow mb-1.5">Reports you opened</div>
          {reports.mine.map((r) => <div key={r.id} className="py-1.5 hairline text-[12.5px] text-equine-platinum/70 flex justify-between gap-3"><span>{fmtDate(r.created_at)}{r.about_description ? ` · ${r.about_description}` : ""}</span><StatusPill tone={r.status === "open" ? "warning" : "neutral"}>{r.status}{r.outcome ? ` · ${String(r.outcome).replace(/_/g, " ")}` : ""}</StatusPill></div>)}
        </div>
      )}
      {isLead && reports && (
        <div className="mt-4" data-testid="protected-report-leads">
          <div className="label-eyebrow mb-1.5">Open reports (safeguarding leads)</div>
          {reports.reports.length === 0 ? <div className="text-[12.5px] text-equine-platinum/55">None open.</div> : reports.reports.map((r) => (
            <div key={r.id} className="py-2 hairline" data-testid={`protected-report-${r.id}`}>
              <div className="text-[13px] text-equine-ivory">{r.details}</div>
              <div className="text-[12px] text-equine-platinum/55">{fmtDate(r.created_at)} · {r.anonymous ? "reporter withheld" : `by ${r.reported_by_name}`}{r.about_description ? ` · about ${r.about_description}` : r.about_role ? ` · about a ${String(r.about_role).replace(/_/g, " ")}` : ""}{r.guardian_notice_exception ? " · guardian-notice exception in force" : ""}</div>
              {closing !== r.id ? (
                <button type="button" onClick={() => { setClosing(r.id); setNote(""); }} data-testid={`protected-report-close-${r.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3 mt-2">Close with outcome</button>
              ) : (
                <div className="mt-2 grid grid-cols-1 md:grid-cols-3 gap-2">
                  <select value={outcome} onChange={(e) => setOutcome(e.target.value)} data-testid={`protected-report-outcome-${r.id}`} className={input}><option value="substantiated">Substantiated</option><option value="unsubstantiated">Unsubstantiated</option><option value="referred_externally">Referred externally</option><option value="withdrawn">Withdrawn</option></select>
                  <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Closing note (required)" data-testid={`protected-report-note-${r.id}`} className={`${input} md:col-span-2`} />
                  <div className="md:col-span-3 flex gap-2"><button type="button" disabled={!note.trim() || busy} onClick={() => close(r)} data-testid={`protected-report-confirm-${r.id}`} className="btn-primary text-[12px] !py-1.5 !px-3 disabled:opacity-40">Close report</button><button type="button" onClick={() => setClosing(null)} className="btn-secondary text-[12px] !py-1.5 !px-3">Keep open</button></div>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
