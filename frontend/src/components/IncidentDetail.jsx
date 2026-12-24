// G1 WS-E incidents and welfare (ES-FEAT-INCIDENT-011, -012, -013): on one
// incident, who to call now, the escalation steps taken, and the evidence
// (append-only, hashed, sealable). Staff escalate and add evidence; a
// manager or trainer resolves and preserves.
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import { Phone, ShieldCheck, ArrowUpRight, CheckCircle2, Paperclip, Ban } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate, fmtTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { StatusPill } from "./Primitives";
import { can } from "../lib/permissions";
import { VET_LISTS, authorizationSummary, effectiveAuthorization, vetLine as listedVet } from "./EmergencyVetAuthorizationCard";
import SpecialistReportsPanel from "./SpecialistReportsPanel";
import VetDisclaimerGate from "./VetDisclaimerGate";
import { ProceduresView } from "./EmergencyProcedures";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[15px]";
const when = (iso) => (iso ? `${fmtDate(iso)} ${fmtTime(iso)}` : "");
const humanize = (v) => String(v || "").replace(/_/g, " ");
// backend/core/barn_scope.BARN_STAFF_ROLES
const BARN_STAFF_ROLES = new Set(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"]);

// The owner's emergency vet instructions, read where the vet decision is made.
const vetLine = (authorization) => (
  <div className={`text-sm mb-2 rounded-lg px-2.5 py-2 ${authorization.authorized ? "bg-equine-sage/10 text-equine-ivory" : "bg-equine-clay/10 text-equine-ivory"}`} data-testid="incident-vet-authorization">
    <span className="text-equine-inkMuted">Authorization Record: </span>{authorizationSummary(authorization)}{authorization.preferred_vet ? ` · ${authorization.preferred_vet}${authorization.preferred_vet_phone ? ` ${authorization.preferred_vet_phone}` : ""}` : ""}
  </div>
);
// #1588: the owner's approved vets, and the vets never to call, whenever stored. They are part of the instructions in
// force, so they show behind the same disclaimer as the line above.
const vetLists = (authorization) => VET_LISTS.map((l) => (authorization[l.key]?.length ? (
  <div key={l.key} className={`text-sm mb-2 rounded-lg px-2.5 py-2 text-equine-ivory ${l.id === "excluded" ? "bg-equine-clay/10" : "bg-equine-soft"}`}
    data-testid={`incident-${l.id}-vets`}>
    <span className="text-equine-inkMuted">{l.staff}: </span>{authorization[l.key].map(listedVet).join("; ")}
  </div>
) : null));
// #1588: instructions on file and in force. The authorization is read through effectiveAuthorization, which reads a
// lapsed one as not set.
export const instructionsInForce = (authorization) => Boolean(authorization?.set);

export default function IncidentDetail({ incidentId, onChanged }) {
  const { user } = useAuth();
  // Only actions the server allows are offered (a barn owner reads incidents but neither escalates nor adds evidence).
  // Every incident editor action also needs incident:evidence (core/recovery_care_editors authorize).
  const canEvidence = can(user, "incident:evidence");
  const canEscalate = canEvidence && can(user, "incident:escalate");
  const canResolve = canEvidence && can(user, "incident:resolve");
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [level, setLevel] = useState("manager");
  const [note, setNote] = useState("");
  const [resolution, setResolution] = useState("");
  const [evKind, setEvKind] = useState("statement");
  const [evText, setEvText] = useState("");
  const [busy, setBusy] = useState("");
  const [authorization, setAuthorization] = useState(null);
  // FF-41-R002: the care this incident stopped, recorded as not done. There is no way to say it was done here.
  const [exTaskId, setExTaskId] = useState("");
  const [exReason, setExReason] = useState("");
  const [exSubstitute, setExSubstitute] = useState("");
  const [openTasks, setOpenTasks] = useState([]);
  const [tasksRead, setTasksRead] = useState(0);
  // The task board is barn staff's: someone delegated incident:evidence isn't offered it (the API refuses them).
  const isBarnStaff = BARN_STAFF_ROLES.has(user?.role);

  const editor = useCareEditor({ name: "incident", subjectId: incidentId,
    form: { level, note, resolution, evKind, evText, exTaskId, exReason, exSubstitute },
    setForm: saved => { setLevel(saved.level || "manager"); setNote(saved.note || ""); setResolution(saved.resolution || ""); setEvKind(saved.evKind || "statement"); setEvText(saved.evText || ""); setExTaskId(saved.exTaskId || ""); setExReason(saved.exReason || ""); setExSubstitute(saved.exSubstitute || ""); },
    label: "Incident actions and evidence",
    holdsInput: saved => [saved.note, saved.resolution, saved.evText, saved.exTaskId, saved.exReason, saved.exSubstitute].some(text => text?.trim()),
    onSuccess: async (_result, action) => {
      if (action === "escalate") setNote(""); if (action === "resolve") setResolution(""); if (action === "evidence") setEvText("");
      if (action === "care_exception") { setExTaskId(""); setExReason(""); setExSubstitute(""); setTasksRead((n) => n + 1); }
      await load(); onChanged?.();
    }, onLock: () => { setData(null); setAuthorization(null); } });
  const read = editor.read;
  const load = useCallback(() => read(`/incidents/${incidentId}`).then((r) => { setData(r.data); setError(null); })
    .catch((err) => setError(err?.response?.data?.detail || "Could not load the incident.")), [incidentId, read]);
  useEffect(() => { load(); }, [load]);
  // G1 WS-E (HLF-116): the owner's emergency vet authorization, read here where the vet decision is made
  useEffect(() => { if (data?.horse_id) read(`/horses/${data.horse_id}/emergency-authorization`).then((r) => setAuthorization(effectiveAuthorization(r.data))).catch(() => setAuthorization(null)); }, [data?.horse_id, read]);

  // Open care on the incident's horse, for staff to say what the incident stopped. Turnout stays on its board.
  useEffect(() => {
    if (!canEvidence || !isBarnStaff || !data?.horse_id || data.status === "resolved") { setOpenTasks([]); return; }
    // The day either side of the incident: the list is oldest first, so a horse's history would crowd out today's care.
    const at = Date.parse(data.occurred_at) || Date.now();
    const day = 24 * 60 * 60 * 1000;
    read("/tasks", { params: { horse_id: data.horse_id, start: new Date(at - day).toISOString(), end: new Date(at + day).toISOString(), limit: 200 } })
      .then((r) => setOpenTasks((r.data?.items || r.data || []).filter((t) =>
        !["completed", "skipped", "cancelled"].includes(t.status) && !String(t.category || "").startsWith("turnout"))))
      .catch(() => setOpenTasks([]));
  }, [canEvidence, isBarnStaff, data?.horse_id, data?.status, data?.occurred_at, read, tasksRead]);

  const act = async (key, fn, okText) => {
    if (editor.disabled) return;
    setBusy(key);
    try { if (!await fn()) return; toast.success(okText); await load(); onChanged?.(); }
    catch (err) { toast.error(err?.response?.data?.detail || "That did not go through."); }
    finally { setBusy(""); }
  };

  if (error) return <div className="mt-3 text-sm text-equine-inkMuted" data-testid="incident-detail-error">{error}</div>;
  if (!data) return <div className="mt-3 text-sm text-equine-inkMuted">Loading…</div>;
  const resolved = data.status === "resolved";
  const preservedIds = new Set(data.preserved_evidence_ids || []);

  return (
    <div className="mt-4 grid grid-cols-1 lg:grid-cols-3 gap-4" data-testid={`incident-detail-${incidentId}`}>
      <div className="lg:col-span-3"><CareEditorStatus editor={editor} /></div>
      <section className="rounded-xl border border-equine-hairline bg-equine-soft/40 p-4" data-testid="incident-emergency-contacts">
        <div className="label-eyebrow mb-2 flex items-center gap-2"><Phone className="w-3.5 h-3.5" /> Who to call</div>
        {/* #1588: instructions in force show once the person has agreed to the Authorization Record's disclaimer. Here,
            where people look for a number to ring, the pop-up opens only from its button. With none in force (none on
            file, or lapsed) the line is a safety direction, reach the owner, and shows without asking. */}
        {data.horse_id && authorization && (instructionsInForce(authorization) ? (
          <VetDisclaimerGate testid="incident-vet-disclaimer" auto={false}
            frame={(inner) => <div className="text-sm mb-2 rounded-lg px-2.5 py-2 bg-equine-soft/60" data-testid="incident-vet-authorization-gated">{inner}</div>}>
            {vetLine(authorization)}
            {vetLists(authorization)}
            {/* #1588: the owner's procedure approvals and instructions, in the card's own words, where staff act. They
                show whatever CARE_EMERGENCY_PROCEDURES_ENABLED says; a lapsed or earlier owner's never do (set is false). */}
            <ProceduresView data={authorization} testid="incident-vet-procedures" className="text-sm mb-2" />
          </VetDisclaimerGate>
        ) : vetLine(authorization))}
        {data.emergency_contacts.length === 0 ? (
          <div className="text-sm text-equine-inkMuted">No emergency contacts recorded for this barn. Add them under Communication → Emergency Contacts.</div>
        ) : data.emergency_contacts.map((c) => (
          <div key={c.id} className="py-2 hairline flex items-center justify-between gap-3" data-testid={`incident-contact-${c.id}`}>
            <div className="min-w-0">
              <div className="text-equine-ivory text-[15px] break-words">{c.person_name} <span className="text-equine-inkMuted text-sm">{c.relationship || ""}</span></div>
              <div className="text-sm text-equine-inkMuted">{c.scope === "horse" ? `${data.horse_name}'s contact` : "Barn contact"}{c.notes ? ` · ${c.notes}` : ""}</div>
            </div>
            {c.phone && <a href={`tel:${c.phone}`} className="btn-secondary text-sm !py-1.5 !px-3 whitespace-nowrap" data-testid={`incident-call-${c.id}`}>Call {c.phone}</a>}
          </div>
        ))}
      </section>

      <section className="rounded-xl border border-equine-hairline bg-equine-soft/40 p-4" data-testid="incident-escalation">
        <div className="label-eyebrow mb-2 flex items-center gap-2"><ArrowUpRight className="w-3.5 h-3.5" /> Escalation</div>
        {(data.escalations || []).length === 0 ? <div className="text-sm text-equine-inkMuted mb-2">Not escalated.</div>
          : (data.escalations || []).map((s) => (
            <div key={s.id} className="py-1.5 hairline text-sm" data-testid={`incident-escalation-${s.id}`}>
              <span className="text-equine-ivory">To {humanize(s.level)}</span> <span className="text-equine-inkMuted">· {s.by_name} · {when(s.at)}</span>
              {s.note && <div className="text-equine-inkMuted">{s.note}</div>}
            </div>
          ))}
        {/* FF-41-R003 PR 2: who on the owner side was told, and when (told, never whether they read it). */}
        {Array.isArray(data.owners_told) && <div className="mt-3 text-sm" data-testid="incident-owners-told">
          <div className="label-eyebrow mb-1">Owners told</div>
          {data.owners_told.length === 0 ? <div className="text-equine-inkMuted">No owner has been told.</div>
            : data.owners_told.map((t) => <div key={`${t.why}-${t.user_id}`} className="py-1 hairline">
              {t.name || "An owner"}, told {when(t.told_at)}{" "}
              {t.why === "escalated" ? "when it was escalated to the owner" : "when it was reported"}</div>)}
        </div>}
        {!resolved && canEscalate && (
          <div className="mt-2 space-y-2">
            <select disabled={editor.busy || editor.pending || editor.locked} value={level} onChange={(e) => setLevel(e.target.value)} data-testid="incident-escalate-level" className={input}>
              {(data.escalation_levels || []).map((l) => <option key={l} value={l}>{humanize(l)}</option>)}
            </select>
            <input disabled={editor.busy || editor.pending || editor.locked} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why, and what you need" data-testid="incident-escalate-note" className={input} />
            <button type="button" disabled={busy === "escalate" || editor.disabled} onClick={() => act("escalate", () => editor.execute("escalate", { level, note }), "Escalated; managers notified")} data-testid="incident-escalate-submit" className="btn-primary text-sm !py-2 w-full disabled:opacity-50">Escalate</button>
          </div>
        )}
        {resolved ? (
          <div className="mt-3 text-sm text-equine-inkMuted" data-testid="incident-resolution"><CheckCircle2 className="w-3.5 h-3.5 inline mr-1 text-equine-sage" />Resolved {when(data.resolved_at)}{data.resolved_by_name ? ` by ${data.resolved_by_name}` : ""}: {data.resolution}</div>
        ) : canResolve && (
          <div className="mt-3 space-y-2">
            <input disabled={editor.busy || editor.pending || editor.locked} value={resolution} onChange={(e) => setResolution(e.target.value)} placeholder="How it was resolved" data-testid="incident-resolve-text" className={input} />
            {/* FF-41-R003 PR 1: the owner side reads the resolution (backend/core/incident_reading.py). */}
            {data.horse_id && <p className="text-sm text-equine-inkMuted" data-testid="incident-resolve-owner-note">
              This horse's owner can read this.</p>}
            <button type="button" disabled={!resolution.trim() || busy === "resolve" || editor.disabled} onClick={() => act("resolve", () => editor.execute("resolve", { resolution: resolution.trim() }), "Incident resolved")} data-testid="incident-resolve-submit" className="btn-secondary text-sm !py-2 w-full disabled:opacity-40">Mark resolved</button>
          </div>
        )}
      </section>

      <section className="rounded-xl border border-equine-hairline bg-equine-soft/40 p-4" data-testid="incident-evidence">
        <div className="label-eyebrow mb-2 flex items-center gap-2"><Paperclip className="w-3.5 h-3.5" /> Evidence</div>
        {data.preserved_at && (
          <div className="text-sm text-equine-inkMuted mb-2" data-testid="incident-preserved">
            <ShieldCheck className="w-3.5 h-3.5 inline mr-1 text-equine-sage" />Preserved {when(data.preserved_at)} by {data.preserved_by_name}: {data.preserved_evidence_count} item{data.preserved_evidence_count === 1 ? "" : "s"}, seal {String(data.preserved_chain_sha256 || "").slice(0, 12)}…
          </div>
        )}
        {(data.evidence || []).length === 0 ? <div className="text-sm text-equine-inkMuted mb-2">No evidence recorded.</div>
          : (data.evidence || []).map((e) => (
            <div key={e.id} className="py-1.5 hairline text-sm" data-testid={`incident-evidence-${e.id}`}>
              <div className="text-equine-ivory">{e.kind === "link" ? <a href={e.url} target="_blank" rel="noreferrer" className="text-equine-ink underline break-all">{e.url}</a> : e.kind === "document" ? `Document ${e.document_id}` : e.text}</div>
              <div className="text-sm text-equine-inkMuted">{e.recorded_by_name} · {when(e.recorded_at)} · {String(e.sha256 || "").slice(0, 10)}…{data.preserved_at && !preservedIds.has(e.id) ? " · after the seal" : ""}</div>
            </div>
          ))}
        {canEvidence && <div className="mt-2 space-y-2">
          <select disabled={editor.busy || editor.pending || editor.locked} value={evKind} onChange={(e) => { setEvKind(e.target.value); setEvText(""); }} data-testid="incident-evidence-kind" className={input}>
            <option value="statement">Statement</option><option value="link">Link (photo, video, file)</option>
          </select>
          <textarea disabled={editor.busy || editor.pending || editor.locked} rows={2} value={evText} onChange={(e) => setEvText(e.target.value)} placeholder={evKind === "link" ? "https://…" : "What you saw, in your own words"} data-testid="incident-evidence-text" className={input} />
          <div className="flex gap-2">
            <button type="button" disabled={!evText.trim() || busy === "evidence" || editor.disabled} onClick={() => act("evidence", () => editor.execute("evidence", evKind === "link" ? { kind: "link", url: evText.trim() } : { kind: "statement", text: evText.trim() }), "Evidence recorded")} data-testid="incident-evidence-submit" className="btn-primary text-sm !py-2 flex-1 disabled:opacity-40">Add evidence</button>
            {canResolve && !data.preserved_at && (
              <button type="button" disabled={busy === "preserve" || editor.disabled} onClick={() => act("preserve", () => editor.execute("preserve", {}), "Evidence preserved and sealed")} data-testid="incident-preserve" className="btn-secondary text-sm !py-2 disabled:opacity-50" title="Seal the evidence as it stands with a hash">Preserve</button>
            )}
          </div>
          <div className="text-sm text-equine-inkMuted">Evidence cannot be edited or deleted. Each entry is hashed with who recorded it and when.</div>
        </div>}
      </section>
      <section className="rounded-xl border border-equine-hairline bg-equine-soft/40 p-4 lg:col-span-3" data-testid="incident-care-stopped">
        <div className="label-eyebrow mb-2 flex items-center gap-2"><Ban className="w-3.5 h-3.5" /> Care this stopped</div>
        {(data.safety_stops || []).map((stop) => (
          <div key={stop.id} className="py-1.5 hairline text-sm" data-testid={`incident-safety-stop-${stop.id}`}>
            <span className="text-equine-ivory">Safety stop on the {stop.subject_type === "rider" ? "rider" : "horse"}</span>
            <span className="text-equine-inkMuted"> · {humanize(stop.status)}</span>
            {stop.reason && <div className="text-equine-inkMuted">{stop.reason}</div>}
          </div>
        ))}
        {(data.care_exceptions || []).length === 0 ? <div className="text-sm text-equine-inkMuted mb-2">No care recorded as stopped.</div>
          : (data.care_exceptions || []).map((ex) => (
            <div key={ex.id} className="py-1.5 hairline text-sm" data-testid={`incident-care-exception-${ex.id}`}>
              <span className="text-equine-ivory">{humanize(ex.category) || "Care"} not done</span>
              <span className="text-equine-inkMuted"> · {when(ex.at)}</span>
              {!ex.stands && <span className="ml-1"><StatusPill tone="neutral">record changed since</StatusPill></span>}
              <div className="text-equine-inkMuted">{ex.reason}</div>
              {ex.substitute_action && <div className="text-equine-inkMuted">Done instead: {ex.substitute_action}</div>}
            </div>
          ))}
        {!resolved && canEvidence && isBarnStaff && data.horse_id && (
          <div className="mt-2 space-y-2" data-testid="incident-care-exception-form">
            {openTasks.length === 0 ? <div className="text-sm text-equine-inkMuted">No open care for {data.horse_name || "this horse"}.</div> : <>
              <select disabled={editor.busy || editor.pending || editor.locked} value={exTaskId} onChange={(e) => setExTaskId(e.target.value)} data-testid="incident-care-exception-task" className={input} aria-label="Care the incident stopped">
                <option value="">Choose the care it stopped</option>
                {openTasks.map((t) => <option key={t.id} value={t.id}>{t.title || humanize(t.category)} · {when(t.scheduled_at)}</option>)}
              </select>
              <input disabled={editor.busy || editor.pending || editor.locked} value={exReason} onChange={(e) => setExReason(e.target.value)} placeholder="Why it wasn't done" data-testid="incident-care-exception-reason" className={input} aria-label="Why it wasn't done" />
              <input disabled={editor.busy || editor.pending || editor.locked} value={exSubstitute} onChange={(e) => setExSubstitute(e.target.value)} placeholder="What was done instead (optional)" data-testid="incident-care-exception-substitute" className={input} aria-label="What was done instead" />
              <button type="button" disabled={!exTaskId || !exReason.trim() || busy === "care_exception" || editor.disabled}
                onClick={() => act("care_exception", () => editor.execute("care_exception", { task_id: exTaskId, reason: exReason, substitute_action: exSubstitute || null }), "Recorded as not done")}
                className="btn-secondary text-sm" data-testid="incident-care-exception-submit">Record as not done</button>
              <div className="text-sm text-equine-inkMuted">This closes the task as not done. It doesn't change a medication or care plan.</div>
            </>}
          </div>
        )}
      </section>
      {/* FF-41-R005: only where the server mounts specialist reports; the panel itself shows nothing elsewhere. */}
      <SpecialistReportsPanel incidentId={incidentId} horseId={data.horse_id} />
    </div>
  );
}
