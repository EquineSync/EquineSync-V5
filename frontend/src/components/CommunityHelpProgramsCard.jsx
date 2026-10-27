import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// FF-23-R001 / FF-22-R007 (FACILITY_FEATURES=help_programs), QR-080: how
// members join each community-help program and which tasks need one of the
// program's own qualifications. Renders nothing when the switch is off.
const MODE_LABEL = { open: "Members join themselves", invitation: "Invitation only", request: "Members ask; you approve" };
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const programName = (p) => p.name || (p.scope === "facility" ? "Facility program" : "Trainer program");
const parseRequirements = (text) => Object.fromEntries(text.split("\n").map((line) => {
  const at = line.indexOf(":");
  return at < 0 ? [line, undefined] : [line.slice(0, at), line.slice(at + 1)];
})
  .filter(([kind, labels]) => kind && kind.trim() && labels !== undefined)
  .map(([kind, labels]) => [kind.trim(), labels.split(",").map((l) => l.trim()).filter(Boolean)]));
const showRequirements = (map) => Object.entries(map || {}).map(([kind, labels]) => `${kind}: ${labels.join(", ")}`).join("\n");
// FF-22-R007 (founder, 27 Oct): a label counts only once confirmed and while not expired.
const until = (part) => (part?.expires_on ? ` until ${part.expires_on}` : "");
const labelState = (record, eligible) => (record.confirmed
  ? (eligible.includes(record.label) ? `confirmed${until(record.confirmed)}` : `expired ${record.confirmed.expires_on}`)
  : record.pending ? "waiting for review" : record.declined ? "declined" : "");

function QualificationRecords({ records = [], eligible = [], onAct, operator }) {
  if (!records.length) return null;
  return (
    <div className="pl-3 space-y-1">
      {records.map((r) => (
        <div key={r.label} className="flex items-center gap-2 flex-wrap text-[12px]" data-testid={`qualification-${r.label}`}>
          <span className="text-equine-ink">{r.label}</span>
          <span className="text-equine-inkMuted">{labelState(r, eligible)}</span>
          {r.pending && <span className="text-equine-inkMuted">· claimed{until(r.pending)}{r.pending.evidence ? ` · ${r.pending.evidence}` : ""}</span>}
          {r.pending && r.confirmed && <span className="text-equine-inkMuted">(renewal)</span>}
          {r.declined && !r.pending && <span className="text-equine-inkMuted">· {r.declined.note}</span>}
          {operator && r.pending && <>
            <button type="button" className="btn-secondary text-[12px]" onClick={() => onAct("confirm_qualification", r.label)}>Confirm</button>
            <button type="button" className="btn-secondary text-[12px]" onClick={() => {
              const note = (window.prompt("Why is this claim declined?") || "").trim();
              if (note) onAct("decline_qualification", r.label, { note });
            }}>Decline</button></>}
          {operator && r.confirmed && <button type="button" className="btn-secondary text-[12px]" onClick={() => onAct("remove_qualification", r.label)}>Remove</button>}
          {!operator && r.pending && <button type="button" className="btn-secondary text-[12px]" onClick={() => onAct("withdraw_claim", r.label)}>Withdraw claim</button>}
        </div>
      ))}
    </div>
  );
}

function OperatorProgram({ program, members, starterLabels, onChange }) {
  const [mode, setMode] = useState(program.join_mode);
  const [quals, setQuals] = useState(program.qualifications.join(", "));
  const [starter, setStarter] = useState(Boolean(program.starter_list));
  const [record, setRecord] = useState({ label: "", expires_on: "" });
  const [reqs, setReqs] = useState(showRequirements(program.task_requirements));
  const [invitee, setInvitee] = useState("");
  const key = { scope: program.scope, trainer_user_id: program.trainer_user_id };
  const save = async () => {
    try {
      await api.put("/community-help/programs/rules", { ...key, version: program.version, join_mode: mode, starter_list: starter,
        qualifications: quals.split(",").map((q) => q.trim()).filter(Boolean), task_requirements: parseRequirements(reqs) });
      toast.success("Program rules saved.");
      onChange();
    } catch (err) { toast.error(refusal(err, "The rules could not be saved.")); onChange(); }
  };
  const admit = async (user_id, action, extra = {}) => {
    try { await api.post("/community-help/programs/admissions", { ...key, user_id, action, ...extra }); onChange(); }
    catch (err) { toast.error(refusal(err, "That could not be done.")); }
  };
  const name = (id) => members.find((m) => m.id === id)?.name || "Member";
  return (
    <div className="mb-4" data-testid={`program-${program.scope}`}>
      <div className="text-equine-ink font-medium mb-2">{programName(program)}
        {program.governs === false && <span className="text-[12px] text-equine-inkMuted"> · waiting: the facility program is on and governs who helps</span>}
      </div>
      <div className="flex flex-wrap gap-2 items-end mb-2">
        <label className="text-[12px] text-equine-inkMuted">How members join
          <select className="input block" value={mode} onChange={(e) => setMode(e.target.value)} data-testid={`program-mode-${program.scope}`}>
            {Object.entries(MODE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label className="text-[12px] text-equine-inkMuted flex-1">Qualifications (your own names, comma-separated)
          <input className="input block w-full" value={quals} onChange={(e) => setQuals(e.target.value)} />
        </label>
      </div>
      <label className="text-[12px] text-equine-inkMuted flex items-center gap-2 mb-2">
        <input type="checkbox" checked={starter} onChange={(e) => setStarter(e.target.checked)} data-testid={`program-starter-${program.scope}`} />
        Also use the suggested starter list ({(starterLabels || []).join(", ")})
      </label>
      <label className="text-[12px] text-equine-inkMuted block mb-2">Tasks that need a qualification, one per line (task type: qualification)
        <textarea className="input block w-full" rows={2} value={reqs} onChange={(e) => setReqs(e.target.value)} placeholder="water_refill: Safe around hoses" />
      </label>
      <button type="button" className="btn-secondary mb-3" onClick={save}>Save program rules</button>
      <div className="space-y-1">
        {(program.admissions || []).map((a) => (
          <div key={a.id} className="flex items-center gap-2 flex-wrap text-[13px]" data-testid={`admission-${a.user_id}`}>
            <span>{name(a.user_id)}</span><StatusPill tone={a.state === "approved" ? "success" : "neutral"}>{a.state}</StatusPill>
            {a.qualifications?.length > 0 && <span className="text-equine-inkMuted">{a.qualifications.join(", ")}</span>}
            <QualificationRecords records={a.qualification_records} eligible={a.eligible_labels || []} operator
              onAct={(action, label, extra = {}) => admit(a.user_id, action, { label, qualifications_version: a.qualifications_version || 0, ...extra })} />
            {a.state === "requested" && <><button type="button" className="btn-secondary text-[12px]" onClick={() => admit(a.user_id, "approve")}>Approve</button>
              <button type="button" className="btn-secondary text-[12px]" onClick={() => admit(a.user_id, "decline")}>Decline</button></>}
            {a.state === "approved" && <button type="button" className="btn-secondary text-[12px]" onClick={() => admit(a.user_id, "revoke")}>Remove</button>}
          </div>
        ))}
      </div>
      {members.length > 0 && (
        <div className="flex gap-2 items-end mt-2">
          <select className="input" value={invitee} onChange={(e) => setInvitee(e.target.value)} data-testid={`program-member-${program.scope}`}>
            <option value="">Choose a member</option>
            {members.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
          </select>
          {program.join_mode === "invitation" && <button type="button" className="btn-secondary" disabled={!invitee} onClick={() => admit(invitee, "invite")}>Invite</button>}
          {program.qualifications.length > 0 && (
            <button type="button" className="btn-secondary" disabled={!invitee}
              onClick={() => admit(invitee, "qualify", { qualifications: program.qualifications })}>Give all qualifications</button>
          )}
        </div>
      )}
      {members.length > 0 && (program.labels || []).length > 0 && (
        <div className="flex gap-2 items-end mt-2 flex-wrap" data-testid={`program-record-${program.scope}`}>
          <label className="text-[12px] text-equine-inkMuted">Qualification
            <select className="input block" value={record.label} onChange={(e) => setRecord({ ...record, label: e.target.value })}>
              <option value="">Choose…</option>
              {program.labels.map((l) => <option key={l} value={l}>{l}</option>)}
            </select>
          </label>
          <label className="text-[12px] text-equine-inkMuted">Expires (optional)
            <input type="date" className="input block" value={record.expires_on} onChange={(e) => setRecord({ ...record, expires_on: e.target.value })} />
          </label>
          <button type="button" className="btn-secondary" disabled={!invitee || !record.label}
            onClick={() => admit(invitee, "confirm_qualification", { label: record.label, expires_on: record.expires_on || null })}>Record as confirmed</button>
        </div>
      )}
    </div>
  );
}

function MemberProgram({ program, userId, onChange }) {
  const state = program.my_admission?.state;
  const [claim, setClaim] = useState({ label: "", expires_on: "", evidence: "" });
  const key = { scope: program.scope, trainer_user_id: program.trainer_user_id, user_id: userId };
  const act = async (action, extra = {}) => {
    try { await api.post("/community-help/programs/admissions", { ...key, action, ...extra }); onChange(); }
    catch (err) { toast.error(refusal(err, "That could not be done.")); onChange(); }
  };
  const labels = program.labels || [];
  const takingPart = state === "approved" || (program.join_mode === "open" && !["withdrawn", "revoked"].includes(state));
  if (program.join_mode === "open" && !state && !labels.length) return null;
  const version = { qualifications_version: program.my_admission?.qualifications_version || 0 };
  return (
    <div className="mb-2" data-testid={`my-program-${program.scope}`}>
    <div className="flex items-center gap-2 flex-wrap text-[13px]">
      <span className="text-equine-ink">{programName(program)}: {MODE_LABEL[program.join_mode]}</span>
      {state && <StatusPill tone={state === "approved" ? "success" : "neutral"}>{state}</StatusPill>}
      {program.join_mode === "request" && !["approved", "requested"].includes(state) && (
        <button type="button" className="btn-primary text-[12px]" onClick={() => act("request")}>Ask to join</button>
      )}
      {state === "invited" && <button type="button" className="btn-primary text-[12px]" onClick={() => act("accept")}>Accept invitation</button>}
      {["approved", "requested", "invited"].includes(state) && (
        <button type="button" className="btn-secondary text-[12px]" onClick={() => act("withdraw")}>Withdraw</button>
      )}
    </div>
    <QualificationRecords records={program.my_admission?.qualification_records || []} eligible={program.my_admission?.eligible_labels || []}
      onAct={(action, label) => act(action, { label, ...version })} />
    {takingPart && labels.length > 0 && (
      <div className="flex gap-2 items-end flex-wrap mt-1" data-testid={`my-claim-${program.scope}`}>
        <label className="text-[12px] text-equine-inkMuted">I hold
          <select className="input block" value={claim.label} onChange={(e) => setClaim({ ...claim, label: e.target.value })}>
            <option value="">Choose…</option>
            {labels.map((l) => <option key={l} value={l}>{l}</option>)}
          </select>
        </label>
        <label className="text-[12px] text-equine-inkMuted">Expires (optional)
          <input type="date" className="input block" value={claim.expires_on} onChange={(e) => setClaim({ ...claim, expires_on: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Evidence (optional)
          <input className="input block" maxLength={500} value={claim.evidence} placeholder="Certificate number or issuer"
            onChange={(e) => setClaim({ ...claim, evidence: e.target.value })} />
        </label>
        <button type="button" className="btn-secondary text-[12px]" disabled={!claim.label} onClick={() => {
          act("claim_qualification", { label: claim.label, expires_on: claim.expires_on || null, evidence: claim.evidence || null, ...version });
          setClaim({ label: "", expires_on: "", evidence: "" });
        }}>Ask to confirm</button>
      </div>
    )}
    </div>
  );
}

export default function CommunityHelpProgramsCard({ userId }) {
  const [data, setData] = useState(null);
  const load = useCallback(() => {
    api.get("/community-help/programs").then((r) => setData(r.data)).catch(() => setData(null));
  }, []);
  useEffect(() => { load(); }, [load]);
  if (!data || !Array.isArray(data.programs)) return null;
  const operated = data.programs.filter((p) => p.can_operate);
  const joined = data.programs.filter((p) => !p.can_operate);
  if (!operated.length && !joined.some((p) => p.join_mode !== "open" || p.my_admission?.state || (p.labels || []).length)) return null;
  return (
    <Card hover={false} className="mb-6" data-testid="community-help-programs">
      <div className="label-eyebrow-muted mb-3">Who can help</div>
      {/* Re-keyed on the version, so a reloaded program never keeps another operator's stale edits on screen. */}
      {operated.map((p) => <OperatorProgram key={`${p.scope}:${p.trainer_user_id || ""}:${p.version}`} program={p} members={data.members || []}
        starterLabels={data.starter_labels} onChange={load} />)}
      {joined.map((p) => <MemberProgram key={`${p.scope}:${p.trainer_user_id || ""}`} program={p} userId={userId} onChange={load} />)}
      <div className="text-[12px] text-equine-inkMuted mt-2">{Object.values(data.unavailable || {}).join(" ")}</div>
    </Card>
  );
}
