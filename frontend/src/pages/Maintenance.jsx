import React, { useCallback, useEffect, useState } from "react";
import { Link, Navigate, useLocation, useParams } from "react-router-dom";
import { api, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { ROLE_GROUPS } from "../lib/permissions";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import BackLink from "../components/BackLink";
import { useMaintenanceCapabilities } from "../lib/maintenanceCapability";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import Equipment from "./Equipment";

// FF-20 facility maintenance. The server decides every permission, routing
// and state move; this page shows what it returns and sends what the person
// chose. Unsent report text and in-flight request ids stay in this tab only
// and are cleared at sign-out.

export const HOME = "/maintenance";
const API = "/facility-maintenance";
const DRAFT_PREFIX = "fm-draft:";
const ATTEMPT_PREFIX = "fm-attempt:";
// operations:read on the server: staff, management and owners/guardians.
export const MAINTENANCE_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student",
  "horse_owner", "parent"];

const STATUS_LABEL = { reported: "Reported", assigned: "Assigned", in_progress: "In progress",
  awaiting_parts: "Awaiting parts", resolved: "Resolved", closed: "Closed" };
const STATUS_TONE = { reported: "warning", assigned: "info", in_progress: "info", awaiting_parts: "warning",
  resolved: "success", closed: "neutral" };
const TARGET_KIND_LABEL = { equipment_item: "Equipment item", stall: "Stall", place: "A place (no record yet)" };
// Fields compared when someone else changed the issue first.
const COMPARED = ["status", "team", "assignee", "resolution", "disposition", "service", "incident_id"];

const store = {
  get(key) { try { return JSON.parse(window.sessionStorage.getItem(key) || "null"); } catch (_) { return null; } },
  set(key, value) { try { window.sessionStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* storage unavailable */ } },
  remove(key) { try { window.sessionStorage.removeItem(key); } catch (_) { /* storage unavailable */ } },
};

export function clearPrivateMaintenanceWork() {
  try {
    Object.keys(window.sessionStorage).filter((key) => key.startsWith(DRAFT_PREFIX) || key.startsWith(ATTEMPT_PREFIX))
      .forEach((key) => window.sessionStorage.removeItem(key));
  } catch (_) { /* storage unavailable */ }
  return true;
}
registerRecoveryLifecycle({ seal: async () => clearPrivateMaintenanceWork() });

// The same intended change sent again after a lost response reuses its id,
// so the server applies it once; a different change gets a new id.
export function attemptId(key, body) {
  const fingerprint = JSON.stringify(body);
  const saved = store.get(ATTEMPT_PREFIX + key);
  if (saved && saved.body === fingerprint) return saved.id;
  const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  store.set(ATTEMPT_PREFIX + key, { id, body: fingerprint });
  return id;
}

export async function send(key, method, url, body) {
  const request_id = attemptId(key, body);
  try {
    const response = await api[method](url, { request_id, ...body });
    store.remove(ATTEMPT_PREFIX + key);
    return response.data;
  } catch (err) {
    // A definite refusal is a known outcome; a lost response keeps the id.
    const status = err?.response?.status;
    if (status >= 400 && status < 500) store.remove(ATTEMPT_PREFIX + key);
    throw err;
  }
}

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
const uncertain = (e) => !e?.response || e.response.status >= 500;

export function changedFields(mine, current) {
  return COMPARED.filter((key) => JSON.stringify(mine?.[key] ?? null) !== JSON.stringify(current?.[key] ?? null));
}

// ------------------------------------------------------------------ home

export function MaintenanceHome() {
  const { user } = useAuth();
  const caps = useMaintenanceCapabilities();
  if (caps === null) return <p className="text-sm text-equine-inkMuted">Checking whether maintenance is available…</p>;
  if (!caps.enabled) {
    // Switched off: /maintenance stays the Equipment page it has always been.
    return ROLE_GROUPS.equipment.includes(user?.role) ? <Equipment /> : <Navigate to="/" replace />;  // as /equipment
  }
  return <MaintenanceWork caps={caps} />;
}

function MaintenanceWork({ caps }) {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const preset = params.get("kind") && params.get("target")
    ? { kind: params.get("kind"), id: params.get("target"), label: params.get("label") || "" } : null;
  const [scope, setScope] = useState("open");
  const [list, setList] = useState(null);
  const [error, setError] = useState("");
  const load = useCallback(() => {
    setError("");
    return api.get(`${API}/issues`, { params: { scope } })
      .then((r) => setList(r.data))
      .catch((e) => { setList(null); setError(errorText(e, "Could not load maintenance issues.")); });
  }, [scope]);
  useEffect(() => { load(); }, [load]);

  return (
    <div className="space-y-8" data-testid="maintenance-home">
      <PageHeader eyebrow="Facility" title="Maintenance"
        subtitle={caps.can_work ? "Report a problem, and work the list of what needs fixing." : "Report a problem and follow what happens to your reports."} />
      {caps.can_report && <ReportForm caps={caps} preset={preset} onReported={load} />}
      <section aria-label={caps.can_work ? "Work list" : "My reports"} className="space-y-3">
        <div className="flex items-center gap-3">
          <h2 className="font-display text-2xl text-equine-ivory">{caps.can_work ? "Work list" : "My reports"}</h2>
          <label className="text-[13px] text-equine-inkMuted">Show
            <select value={scope} onChange={(e) => setScope(e.target.value)} className="ml-2">
              <option value="open">Open</option><option value="closed">Resolved and closed</option><option value="all">All</option>
            </select>
          </label>
        </div>
        {error && <p role="alert" className="text-sm text-equine-critical">{error}</p>}
        {list && caps.can_work && list.unassigned > 0 && (
          <p className="text-sm" data-testid="unassigned-summary">
            {list.unassigned} open issue{list.unassigned === 1 ? "" : "s"} unassigned: no responsible team is set up for {list.unassigned === 1 ? "its" : "their"} target.
            {caps.can_manage ? " Set one up under Teams below." : " Ask a manager to set up a maintenance team."}
          </p>
        )}
        {list && caps.can_work && list.hazards_without_incident > 0 && (
          <p className="text-sm" data-testid="hazard-summary">{list.hazards_without_incident} reported possible hazard{list.hazards_without_incident === 1 ? "" : "s"} not yet linked to an incident.</p>
        )}
        {list && !list.items.length && <p className="text-sm text-equine-inkMuted">Nothing here.</p>}
        {list && list.items.map((issue) => <IssueRow key={issue.id} issue={issue} from={location.pathname + location.search} />)}
      </section>
      {caps.can_work && <Visits openIssues={(list?.items || []).filter((i) => i.open)} />}
      {caps.can_manage && <Teams />}
      {caps.can_manage && (caps.utility_kinds || []).length > 0 && <FacilityContacts />}
      <Unavailable caps={caps} />
    </div>
  );
}

function IssueRow({ issue, from }) {
  return (
    <Card hover={false} data-testid={`maintenance-issue-${issue.id}`}>
      <Link to={`${HOME}/issues/${issue.id}`} state={{ from }} className="block">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="font-semibold truncate">{issue.target?.label}</div>
            <div className="text-[13px] text-equine-inkMuted truncate">{issue.description}</div>
          </div>
          <StatusPill tone={STATUS_TONE[issue.status]}>{STATUS_LABEL[issue.status]}</StatusPill>
        </div>
        <div className="mt-2 flex flex-wrap gap-2 text-[12px]">
          {issue.setup_needed && <span data-testid="unassigned">Unassigned: no responsible team</span>}
          {issue.team && <span>Team: {issue.team.name}</span>}
          {issue.potential_hazard && <span>Possible hazard reported</span>}
          {issue.utility_kind && <span data-testid={`utility-${issue.id}`}>Utility failure: {issue.utility_kind.replace(/_/g, " ")}</span>}
          {issue.service?.restricted && <span>Out of service</span>}
          {issue.awaiting_your_answer && <span>Waiting for your answer</span>}
          <span>Entered {fmtDate(issue.entered_at)}</span>
        </div>
      </Link>
    </Card>
  );
}

function Unavailable({ caps }) {
  return (
    <section aria-label="Not available yet" className="text-[13px] text-equine-inkMuted">
      <h2 className="font-semibold">Not available yet</h2>
      <ul className="list-disc ml-5">{Object.entries(caps.unavailable || {}).map(([key, text]) => <li key={key}>{text}</li>)}</ul>
    </section>
  );
}

// ------------------------------------------------------------------ report

const emptyReport = (preset) => ({ kind: preset?.kind || "place", target_id: preset?.id || "", label: preset?.label || "",
  description: "", observed_at: "", observed_unknown: false, potential_hazard: false, utility_kind: "", action_taken: "",
  affected_horse_ids: [], affected_services: "" });

export function ReportForm({ caps, preset, onReported }) {
  const { user } = useAuth();
  const draftKey = DRAFT_PREFIX + (user?.id || "anon");
  // An unsent report is never overwritten by arriving from an item's link:
  // the person chooses whether to set it aside.
  const saved = store.get(draftKey);
  const unsent = Boolean(saved && (saved.description || "").trim());
  const [form, setForm] = useState(() => (unsent || !preset ? saved || emptyReport(null) : emptyReport(preset)));
  const [offerPreset, setOfferPreset] = useState(Boolean(preset && unsent));
  const [targets, setTargets] = useState(null);
  const [outcome, setOutcome] = useState(null);
  const [busy, setBusy] = useState(false);
  const [horses, setHorses] = useState([]);
  useEffect(() => { store.set(draftKey, form); }, [draftKey, form]);
  const utilityChosen = Boolean(form.utility_kind);
  useEffect(() => {
    if (!utilityChosen) return;
    api.get("/horses").then((r) => setHorses((r.data || []).filter((h) => !h.archived_at)
      .map((h) => ({ id: h.id, name: h.name || "Horse" })).sort((a, b) => a.name.localeCompare(b.name)))).catch(() => setHorses([]));
  }, [utilityChosen]);
  useEffect(() => {
    if (!caps.can_work) return;
    api.get(`${API}/targets`).then((r) => setTargets(r.data)).catch(() => setTargets(null));
  }, [caps.can_work]);
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));
  const kinds = caps.can_work ? Object.keys(TARGET_KIND_LABEL) : ["place", ...(preset && preset.kind !== "place" ? [preset.kind] : [])];

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setOutcome(null);
    const target = form.kind === "place" ? { kind: "place", label: form.label } : { kind: form.kind, id: form.target_id };
    let observed = null;
    if (!form.observed_unknown && form.observed_at) observed = new Date(form.observed_at).toISOString();
    const body = { target, description: form.description, observed_at: observed, potential_hazard: form.potential_hazard };
    // FF-18-R007 (utility_failures): a named utility failure tells the barn's facility contacts at once.
    if ((caps.utility_kinds || []).length && form.utility_kind) {
      body.utility_kind = form.utility_kind;
      if ((form.action_taken || "").trim()) body.action_taken = form.action_taken.trim();
      if ((form.affected_horse_ids || []).length) body.affected_horse_ids = form.affected_horse_ids;
      const services = (form.affected_services || "").split(",").map((x) => x.trim()).filter(Boolean);
      if (services.length) body.affected_services = services;
    }
    try {
      const result = await send("report", "post", `${API}/issues`, body);
      store.remove(draftKey);
      setForm(emptyReport(null));
      setOutcome({ kind: "reported", receipt: result.receipt, escalation: result.issue?.escalation });
      onReported?.();
    } catch (err) {
      setOutcome(uncertain(err)
        ? { kind: "uncertain", text: "Not confirmed. Your report may not have been saved. Your text is kept here: send again to check, and it will not be filed twice." }
        : { kind: "refused", text: errorText(err, "The report was not saved.") + " Your text is kept here." });
    } finally { setBusy(false); }
  };

  const options = form.kind === "place" ? null : (targets?.[form.kind] || (preset?.kind === form.kind ? [preset] : []));
  return (
    <form onSubmit={submit} aria-label="Report a problem" className="space-y-2 border rounded p-4">
      <h2 className="font-display text-2xl text-equine-ivory">Report a problem</h2>
      {offerPreset && (
        <p role="status" data-testid="draft-kept">
          Your unsent report is still here.
          <button type="button" onClick={() => { setForm(emptyReport(preset)); setOfferPreset(false); }}>Discard it and report {preset.label || "this item"}</button>
        </p>
      )}
      <label className="block">What is the problem with
        <select value={form.kind} onChange={set("kind")}>{kinds.map((k) => <option key={k} value={k}>{TARGET_KIND_LABEL[k]}</option>)}</select>
      </label>
      {form.kind === "place" ? (
        <label className="block">Where<input value={form.label} onChange={set("label")} maxLength={120} required placeholder="For example: hay barn roof" /></label>
      ) : (
        <label className="block">{TARGET_KIND_LABEL[form.kind]}
          <select value={form.target_id} onChange={set("target_id")} required>
            <option value="">Choose…</option>
            {(options || []).map((t) => <option key={t.id} value={t.id}>{t.label || t.id}</option>)}
          </select>
        </label>
      )}
      <label className="block">What did you see<textarea value={form.description} onChange={set("description")} maxLength={4000} required rows={3} /></label>
      <label className="block">When did you see it
        <input type="datetime-local" value={form.observed_at} onChange={set("observed_at")} disabled={form.observed_unknown} />
      </label>
      <label className="block"><input type="checkbox" checked={form.observed_unknown} onChange={set("observed_unknown")} /> I don't know when</label>
      <label className="block"><input type="checkbox" checked={form.potential_hazard} onChange={set("potential_hazard")} /> This could be a hazard to people or horses</label>
      {(caps.utility_kinds || []).length > 0 && (
        <>
          <label className="block">Is a utility out?
            <select value={form.utility_kind || ""} onChange={set("utility_kind")} data-testid="report-utility-kind">
              <option value="">No</option>
              {caps.utility_kinds.map((kind) => <option key={kind} value={kind}>{kind.replace(/_/g, " ")}</option>)}
            </select>
          </label>
          {form.utility_kind && (
            <>
              <p className="text-[12px] text-equine-inkMuted">The barn's facility contacts are told at once. If horses or people are at risk, also reach a manager in person or by phone now.</p>
              <label className="block">What did you do about it?<textarea value={form.action_taken || ""} onChange={set("action_taken")} maxLength={1000} rows={2} data-testid="report-action-taken" /></label>
              <label className="block">Services affected (comma-separated)<input value={form.affected_services || ""} onChange={set("affected_services")} maxLength={600} data-testid="report-affected-services" /></label>
              {horses.length > 0 && (
                <fieldset data-testid="report-affected-horses"><legend className="text-[13px]">Horses affected</legend>
                  {horses.map((horse) => (
                    <label key={horse.id} className="mr-3 text-[13px]"><input type="checkbox" checked={(form.affected_horse_ids || []).includes(horse.id)}
                      onChange={(e) => setForm((f) => ({ ...f, affected_horse_ids: e.target.checked ? [...(f.affected_horse_ids || []), horse.id]
                        : (f.affected_horse_ids || []).filter((x) => x !== horse.id) }))} /> {horse.name}</label>
                  ))}
                </fieldset>
              )}
            </>
          )}
        </>
      )}
      <p className="text-[12px] text-equine-inkMuted">{caps.unavailable?.photos}</p>
      <button type="submit" className="btn-primary" disabled={busy}>{busy ? "Sending…" : "Send report"}</button>
      {outcome?.kind === "reported" && (
        <p role="status" data-testid="report-receipt">
          Reported. Reference {outcome.receipt.issue_id}, entered {fmtDate(outcome.receipt.entered_at)}.
          {outcome.receipt.routed_to_team ? " It is on the responsible team's list." : " No team is set up for it yet, so it is listed as unassigned."}
          {outcome.escalation && (outcome.escalation.anyone_told || outcome.escalation.notified
            ? " The barn's managers have been told."
            : " No manager could be told in the app. Reach one in person or by phone now.")}
        </p>
      )}
      {outcome && outcome.kind !== "reported" && <p role="alert" data-testid={`report-${outcome.kind}`}>{outcome.text}</p>}
    </form>
  );
}

// ------------------------------------------------------------------ teams and visits

// FF-18-R007 (founder, 27 Oct): a primary and a backup facility contact; by default the
// barn owner, then a manager. A utility failure tells both at once, in-app only.
function FacilityContacts() {
  const [data, setData] = useState(null);
  const [people, setPeople] = useState([]);
  const [pick, setPick] = useState({ primary_user_id: "", backup_user_id: "" });
  const [error, setError] = useState("");
  const load = useCallback(() => api.get(`${API}/contacts`).then((r) => {
    setData(r.data);
    // Only named people fill the form, so saving never turns a default into a named contact.
    const named = (c) => (c?.source === "named" ? c.user_id : "");
    setPick({ primary_user_id: named(r.data.primary) || r.data.primary?.user_id || "", backup_user_id: named(r.data.backup) });
  }).catch((e) => setError(errorText(e, "Could not load the facility contacts."))), []);
  useEffect(() => { load(); api.get(`${API}/people`).then((r) => setPeople(r.data.items)).catch(() => setPeople([])); }, [load]);
  const save = async (e) => {
    e.preventDefault(); setError("");
    try {
      await api.put(`${API}/contacts`, { version: data?.version || 0, primary_user_id: pick.primary_user_id,
        ...(pick.backup_user_id ? { backup_user_id: pick.backup_user_id } : {}) });
      load();
    } catch (err) { setError(errorText(err, "The contacts were not saved.")); load(); }
  };
  const who = (c) => (c ? `${c.name}${c.source === "default" ? " (default)" : ""}` : "nobody");
  return (
    <section aria-label="Facility contacts" className="space-y-2" data-testid="facility-contacts">
      <h2 className="font-display text-2xl text-equine-ivory">Facility contacts</h2>
      {error && <p role="alert">{error}</p>}
      <p className="text-[13px]">A utility failure tells both at once, in the app: primary {who(data?.primary)}, backup {who(data?.backup)}.
        {data?.primary_named_not_current ? ` ${data.primary_named_not_current} is no longer here; the default stands in.` : ""}
        {data?.backup_named_not_current ? ` ${data.backup_named_not_current} is no longer here; the default stands in.` : ""}
        {" "}No outside calls are made.</p>
      <form onSubmit={save} className="flex flex-wrap gap-2 items-end" aria-label="Set facility contacts">
        <label className="block">Primary
          <select value={pick.primary_user_id} onChange={(e) => setPick({ ...pick, primary_user_id: e.target.value })} required>
            <option value="">Choose…</option>
            {people.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <label className="block">Backup
          <select value={pick.backup_user_id} onChange={(e) => setPick({ ...pick, backup_user_id: e.target.value })}>
            <option value="">Default (the next owner or manager)</option>
            {people.filter((p) => p.id !== pick.primary_user_id).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <button type="submit" className="btn-secondary">Save contacts</button>
      </form>
    </section>
  );
}

function Teams() {
  const [data, setData] = useState(null);
  const [people, setPeople] = useState([]);
  const [name, setName] = useState("");
  const [members, setMembers] = useState([]);
  const [error, setError] = useState("");
  const load = useCallback(() => api.get(`${API}/teams`).then((r) => setData(r.data)).catch((e) => setError(errorText(e, "Could not load teams."))), []);
  useEffect(() => { load(); api.get(`${API}/people`).then((r) => setPeople(r.data.items)).catch(() => setPeople([])); }, [load]);
  const fallback = data?.responsibilities?.find((r) => r.target_kind === "*")?.team_id || "";
  const create = async (e) => {
    e.preventDefault(); setError("");
    try { await send("team", "post", `${API}/teams`, { name, member_ids: members }); setName(""); setMembers([]); load(); }
    catch (err) { setError(errorText(err, "The team was not created.")); }
  };
  const setDefault = async (teamId) => {
    setError("");
    try { await api.put(`${API}/responsibilities`, { target_kind: "*", team_id: teamId || null, expected_team_id: fallback || null }); load(); }
    catch (err) { setError(errorText(err, "The default team was not saved.")); }
  };
  return (
    <section aria-label="Teams" className="space-y-2">
      <h2 className="font-display text-2xl text-equine-ivory">Teams</h2>
      {error && <p role="alert">{error}</p>}
      <ul>{(data?.teams || []).map((t) => <li key={t.id}>{t.name}{t.archived ? " (archived)" : ""}: {t.members.map((m) => m.name).join(", ") || "no members"}</li>)}</ul>
      <label className="block">Team for anything without its own team
        <select value={fallback} onChange={(e) => setDefault(e.target.value)} aria-label="Default team">
          <option value="">None (reports stay unassigned)</option>
          {(data?.teams || []).filter((t) => !t.archived).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </select>
      </label>
      <form onSubmit={create} aria-label="New team" className="space-y-1">
        <label className="block">Team name<input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} required /></label>
        <fieldset><legend>Members</legend>
          {people.map((p) => (
            <label key={p.id} className="mr-3"><input type="checkbox" checked={members.includes(p.id)}
              onChange={(e) => setMembers((all) => (e.target.checked ? [...all, p.id] : all.filter((x) => x !== p.id)))} /> {p.name}</label>
          ))}
        </fieldset>
        <button type="submit">Add team</button>
      </form>
    </section>
  );
}

function Visits({ openIssues }) {
  const [visits, setVisits] = useState([]);
  const [form, setForm] = useState({ title: "", scheduled_for: "", materials: "", access_plan: "", issue_ids: [] });
  const [message, setMessage] = useState("");
  const load = useCallback(() => api.get(`${API}/visits`).then((r) => setVisits(r.data.items)).catch(() => setVisits([])), []);
  useEffect(() => { load(); }, [load]);
  const create = async (e) => {
    e.preventDefault(); setMessage("");
    try {
      await send("visit", "post", `${API}/visits`, { ...form, scheduled_for: form.scheduled_for ? new Date(form.scheduled_for).toISOString() : null });
      setForm({ title: "", scheduled_for: "", materials: "", access_plan: "", issue_ids: [] }); load();
    } catch (err) { setMessage(errorText(err, "The visit was not saved.")); }
  };
  const complete = async (visit, status) => {
    setMessage("");
    try {
      const result = await api.post(`${API}/visits/${visit.id}/complete`, { version: visit.version, status });
      setMessage(result.data.still_open.length
        ? `Visit recorded. ${result.data.still_open.length} of its issues are still open; each keeps its own state.`
        : "Visit recorded. All of its issues have their own outcomes recorded.");
      load();
    } catch (err) { setMessage(errorText(err, "The visit was not updated.")); }
  };
  return (
    <section aria-label="Work visits" className="space-y-2">
      <h2 className="font-display text-2xl text-equine-ivory">Work visits</h2>
      <p className="text-[13px] text-equine-inkMuted">A visit groups open issues with a time, materials and an access plan. Finishing a visit resolves nothing: each issue is resolved on its own.</p>
      {message && <p role="status">{message}</p>}
      <ul>{visits.map((v) => (
        <li key={v.id}>{v.title}, {fmtDate(v.scheduled_for)}: {v.issue_ids.length} issue{v.issue_ids.length === 1 ? "" : "s"}, {v.status}
          {v.status === "planned" && <><button type="button" onClick={() => complete(v, "done")}>Mark visit done</button>
            <button type="button" onClick={() => complete(v, "cancelled")}>Cancel visit</button></>}
        </li>))}
      </ul>
      {openIssues.length > 0 && (
        <form onSubmit={create} aria-label="New visit" className="space-y-1">
          <label className="block">Visit title<input value={form.title} onChange={(e) => setForm((f) => ({ ...f, title: e.target.value }))} maxLength={120} required /></label>
          <label className="block">When<input type="datetime-local" value={form.scheduled_for} onChange={(e) => setForm((f) => ({ ...f, scheduled_for: e.target.value }))} required /></label>
          <label className="block">Materials<textarea value={form.materials} onChange={(e) => setForm((f) => ({ ...f, materials: e.target.value }))} maxLength={2000} /></label>
          <label className="block">Access plan<textarea value={form.access_plan} onChange={(e) => setForm((f) => ({ ...f, access_plan: e.target.value }))} maxLength={2000} /></label>
          <fieldset><legend>Issues</legend>
            {openIssues.map((i) => (
              <label key={i.id} className="block"><input type="checkbox" checked={form.issue_ids.includes(i.id)}
                onChange={(e) => setForm((f) => ({ ...f, issue_ids: e.target.checked ? [...f.issue_ids, i.id] : f.issue_ids.filter((x) => x !== i.id) }))} /> {i.target?.label}: {i.description}</label>
            ))}
          </fieldset>
          <button type="submit">Plan visit</button>
        </form>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ detail

export function MaintenanceIssueDetail() {
  const { issueId } = useParams();
  const caps = useMaintenanceCapabilities();
  const [issue, setIssue] = useState(null);
  const [state, setState] = useState("loading");
  const [message, setMessage] = useState("");
  const [conflict, setConflict] = useState(null);
  const load = useCallback(() => api.get(`${API}/issues/${issueId}`)
    .then((r) => { setIssue(r.data); setState("ready"); })
    .catch((e) => setState(e?.response?.status === 404 ? "unavailable" : "error")), [issueId]);
  useEffect(() => { if (caps?.enabled) load(); }, [caps, load]);

  const act = async (action, fields) => {
    setMessage(""); setConflict(null);
    try {
      const result = await send(`act:${issueId}:${action}`, "post", `${API}/issues/${issueId}/actions`, { action, version: issue.version, ...fields });
      setIssue(result.issue);
      return true;
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (err?.response?.status === 409 && detail?.current) {
        // Someone else changed it first: show what differs, never overwrite.
        setConflict({ fields: changedFields(issue, detail.current), message: detail.message });
        setIssue(detail.current);
      } else {
        setMessage(uncertain(err) ? "Not confirmed. Send the same change again to check; it will not be applied twice." : errorText(err, "That change was not made."));
      }
      return false;
    }
  };

  if (caps === null) return <p className="text-sm">Checking whether maintenance is available…</p>;
  if (!caps.enabled) return <Navigate to={HOME} replace />;
  // The app-wide Back: where the reader came from, checked, else Maintenance.
  const header = <BackLink />;
  if (state === "unavailable") {
    return <div>{header}<p role="alert" data-testid="issue-unavailable">This maintenance record is unavailable. It may not exist, or you may not have access to it.</p>
      <Link to={HOME}>Go to Maintenance</Link></div>;
  }
  // FF-01-R010: a failed read offers a retry; the retry is the same read, never a write.
  if (state === "error") return <div>{header}<p role="alert">Could not load this issue.</p>
    <button type="button" className="btn-secondary min-h-[44px]" onClick={() => { setState("loading"); load(); }} data-testid="issue-retry">Try again</button></div>;
  if (!issue) return <div>{header}<p>Loading…</p></div>;
  return (
    <div className="space-y-5" data-testid="maintenance-issue-detail">
      <PageHeader eyebrow="Maintenance" title={issue.target?.label} subtitle={issue.description} />
      <div className="flex flex-wrap gap-3 text-[13px]">
        <StatusPill tone={STATUS_TONE[issue.status]}>{STATUS_LABEL[issue.status]}</StatusPill>
        <span>{issue.team ? `Team: ${issue.team.name}` : "Unassigned: no responsible team"}</span>
        {issue.assignee && <span>Assigned to {issue.assignee.name}</span>}
        <span>Seen {issue.observed_at ? fmtDate(issue.observed_at) : "at an unknown time"}</span>
        <span>Entered {fmtDate(issue.entered_at)} by {issue.reporter?.name}</span>
        {issue.potential_hazard && <span>Reported as a possible hazard</span>}
        {issue.utility_kind && <span data-testid="issue-utility">Utility failure: {issue.utility_kind.replace(/_/g, " ")}{issue.escalation?.notified != null ? ` · ${issue.escalation.notified} ${issue.escalation.to === "facility_contacts" ? "contact" : "lead"}${issue.escalation.notified === 1 ? "" : "s"} told` : ""}</span>}
        {issue.affected?.horses?.length > 0 && <span data-testid="issue-affected-horses">Horses affected: {issue.affected.horses.map((h) => h.name).join(", ")}</span>}
        {issue.affected?.services?.length > 0 && <span data-testid="issue-affected-services">Services affected: {issue.affected.services.join(", ")}</span>}
        {issue.action_taken && <span data-testid="issue-action-taken">Done on the spot: {issue.action_taken}</span>}
        {issue.service?.restricted && <span data-testid="out-of-service">Out of service{issue.service.restriction?.reason ? `: ${issue.service.restriction.reason}` : ""}</span>}
        {(issue.service?.verification || issue.service?.returned_to_service_at) && <span>Verified safe to use again</span>}
      </div>
      {conflict && <p role="alert" data-testid="issue-conflict">{conflict.message} Changed: {conflict.fields.join(", ") || "details"}. Your typed text is kept; review and send again.</p>}
      {message && <p role="alert">{message}</p>}
      {issue.resolution && (
        <Card hover={false}><h2 className="font-semibold">Resolution</h2>
          <p>{issue.resolution.resolution}</p>
          <p className="text-[13px]">Work: {issue.resolution.work_performed}. By {issue.resolution.performer?.name}, {fmtDate(issue.resolution.performed_at)}.</p>
        </Card>
      )}
      {issue.disposition && <p>Closed as {issue.disposition.kind}: {issue.disposition.reason}</p>}
      <InformationRequests issue={issue} act={act} />
      <section aria-label="Notes"><h2 className="font-semibold">Notes</h2>
        <ul>{(issue.notes || []).map((n) => <li key={n.id}>{n.text}{caps.can_work ? ` (${n.by?.name}, ${n.visibility === "reporter" ? "shared with reporter" : "internal"})` : ""}</li>)}</ul>
      </section>
      {caps.can_work && <WorkActions issue={issue} caps={caps} act={act} />}
      {caps.can_work && <Notices issue={issue} onChange={setIssue} />}
      {caps.can_work && issue.history && (
        <section aria-label="History"><h2 className="font-semibold">History</h2>
          <ol>{issue.history.map((e) => <li key={e.id}>{fmtDate(e.at)}: {e.action.replace(/_/g, " ")} by {e.by?.name}{e.reason ? ` (${e.reason})` : ""}</li>)}</ol>
        </section>
      )}
    </div>
  );
}

function InformationRequests({ issue, act }) {
  const [answers, setAnswers] = useState({});
  if (!issue.information_requests?.length) return null;
  return (
    <section aria-label="Questions"><h2 className="font-semibold">Questions</h2>
      {issue.information_requests.map((q) => (
        <div key={q.id}>
          <p>{q.question}</p>
          {q.answer ? <p>Answer: {q.answer}</p> : issue.open && (
            <form onSubmit={async (e) => { e.preventDefault(); if (await act("answer_information", { question_id: q.id, answer: answers[q.id] || "" })) setAnswers((a) => ({ ...a, [q.id]: "" })); }}>
              <label>Your answer<input value={answers[q.id] || ""} onChange={(e) => setAnswers((a) => ({ ...a, [q.id]: e.target.value }))} maxLength={2000} required /></label>
              <button type="submit">Send answer</button>
            </form>
          )}
        </div>
      ))}
    </section>
  );
}

function TextAction({ label, field = "reason", onSend, required = true }) {
  const [value, setValue] = useState("");
  return (
    <form onSubmit={async (e) => { e.preventDefault(); if (await onSend({ [field]: value })) setValue(""); }} className="inline-flex gap-1 items-end">
      <label>{label}<input value={value} onChange={(e) => setValue(e.target.value)} maxLength={2000} required={required} /></label>
      <button type="submit">{label}</button>
    </form>
  );
}

function AmendResolution({ resolution, act }) {
  const [form, setForm] = useState({ work_performed: resolution.work_performed || "", resolution: resolution.resolution || "", reason: "" });
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));
  const changed = form.work_performed !== resolution.work_performed || form.resolution !== resolution.resolution;
  return (
    <form aria-label="Amend resolution" className="space-y-1" onSubmit={async (e) => {
      e.preventDefault();
      const fields = { reason: form.reason };
      if (form.work_performed !== resolution.work_performed) fields.work_performed = form.work_performed;
      if (form.resolution !== resolution.resolution) fields.resolution = form.resolution;
      if (await act("amend_resolution", fields)) setForm((f) => ({ ...f, reason: "" }));
    }}>
      <h3 className="font-semibold">Amend the resolution</h3>
      <label className="block">Work performed<textarea value={form.work_performed} onChange={set("work_performed")} required maxLength={2000} /></label>
      <label className="block">Resolution<textarea value={form.resolution} onChange={set("resolution")} required maxLength={2000} /></label>
      <label className="block">Why it is being amended<input value={form.reason} onChange={set("reason")} required maxLength={1000} /></label>
      <button type="submit" disabled={!changed}>Save amendment</button>
      <p className="text-[12px]">The original resolution is kept in the record.</p>
    </form>
  );
}

function WorkActions({ issue, caps, act }) {
  const [people, setPeople] = useState([]);
  const [incidents, setIncidents] = useState([]);
  const [tasks, setTasks] = useState([]);
  const [resolve, setResolve] = useState({ work_performed: "", resolution: "", performed_at: "", performer_name: "" });
  const [note, setNote] = useState({ text: "", visibility: "internal" });
  useEffect(() => {
    api.get(`${API}/people`).then((r) => setPeople(r.data.items)).catch(() => setPeople([]));
    if (issue.potential_hazard && !issue.incident_id) api.get("/incidents").then((r) => setIncidents(r.data || [])).catch(() => setIncidents([]));
    if (issue.utility_kind) {
      api.get("/tasks/today").then((r) => setTasks(Object.values(r.data?.groups || {}).flat().map((t) => ({ id: t.id, title: t.title }))))
        .catch(() => setTasks([]));
    }
  }, [issue.potential_hazard, issue.incident_id, issue.utility_kind]);
  const open = issue.open;
  const can = (status) => status.includes(issue.status);
  return (
    <section aria-label="Work on this issue" className="space-y-3">
      <h2 className="font-semibold">Work on this issue</h2>
      {open && (
        <label className="block">Assign to
          <select value={issue.assignee?.user_id || ""} onChange={(e) => act("assign", { assignee_id: e.target.value || null })} aria-label="Assign to">
            <option value="">Nobody yet</option>
            {people.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
      )}
      <div className="flex flex-wrap gap-2">
        {can(["reported", "assigned"]) && <button type="button" onClick={() => act("start", {})}>Start work</button>}
        {can(["in_progress"]) && <TextAction label="Awaiting parts" field="note" required={false} onSend={(f) => act("await_parts", f)} />}
        {can(["awaiting_parts"]) && <button type="button" onClick={() => act("resume", {})}>Parts arrived, resume</button>}
      </div>
      {open && <TextAction label="Ask the reporter" field="question" onSend={(f) => act("request_information", f)} />}
      <form onSubmit={async (e) => { e.preventDefault(); if (await act("note", note)) setNote({ text: "", visibility: note.visibility }); }} className="space-y-1">
        <label className="block">Note<input value={note.text} onChange={(e) => setNote((n) => ({ ...n, text: e.target.value }))} maxLength={2000} required /></label>
        <label><input type="checkbox" checked={note.visibility === "reporter"} onChange={(e) => setNote((n) => ({ ...n, visibility: e.target.checked ? "reporter" : "internal" }))} /> Show this note to the reporter</label>
        <button type="submit">Add note</button>
      </form>
      {open && (
        <form aria-label="Record the repair" className="space-y-1" onSubmit={async (e) => {
          e.preventDefault();
          await act("resolve", { ...resolve, performed_at: resolve.performed_at ? new Date(resolve.performed_at).toISOString() : null });
        }}>
          <h3 className="font-semibold">Record the repair</h3>
          <label className="block">Work performed<textarea value={resolve.work_performed} onChange={(e) => setResolve((r) => ({ ...r, work_performed: e.target.value }))} required maxLength={2000} /></label>
          <label className="block">Who did it<input value={resolve.performer_name} onChange={(e) => setResolve((r) => ({ ...r, performer_name: e.target.value }))} required maxLength={120} /></label>
          <label className="block">When<input type="datetime-local" value={resolve.performed_at} onChange={(e) => setResolve((r) => ({ ...r, performed_at: e.target.value }))} required /></label>
          <label className="block">Resolution<textarea value={resolve.resolution} onChange={(e) => setResolve((r) => ({ ...r, resolution: e.target.value }))} required maxLength={2000} /></label>
          <button type="submit">Mark resolved</button>
          {issue.service?.restricted && <p className="text-[12px]">The target stays out of service until a manager verifies it is safe to use.</p>}
        </form>
      )}
      {open && <TextAction label="Reject" onSend={(f) => act("close", { ...f, disposition: "rejected" })} />}
      {!open && <TextAction label="Reopen" onSend={(f) => act("reopen", f)} />}
      {issue.status === "resolved" && issue.resolution && <AmendResolution resolution={issue.resolution} act={act} />}
      {caps.can_manage && !issue.service?.restricted && <TextAction label="Mark out of service" onSend={(f) => act("restrict", f)} />}
      {caps.can_manage && issue.service?.restricted && issue.status === "resolved" && (
        <TextAction label="Verify safe to use" field="evidence" onSend={(f) => act("verify_return_to_service", f)} />
      )}
      {issue.potential_hazard && !issue.incident_id && (
        <div>
          <p className="text-[13px]">Reported as a possible hazard. Record an incident on the Incidents page (you choose its severity), then link it here.</p>
          <Link to="/incidents">Open Incidents</Link>
          <select defaultValue="" aria-label="Link incident" onChange={(e) => e.target.value && act("link_incident", { incident_id: e.target.value })}>
            <option value="">Link an incident…</option>
            {incidents.map((i) => <option key={i.id} value={i.id}>{i.title || i.type} ({fmtDate(i.occurred_at)})</option>)}
          </select>
        </div>
      )}
      {issue.incident_id && <p>Linked to an incident. <Link to="/incidents">Open Incidents</Link></p>}
      {issue.utility_kind && (
        <div data-testid="care-follow-up">
          {(issue.care_task_ids || []).length > 0 && <p>Care follow-up: {issue.care_task_ids.length} task{issue.care_task_ids.length === 1 ? "" : "s"} linked.</p>}
          {tasks.length > 0 && (
            <select defaultValue="" aria-label="Link care follow-up" onChange={(e) => e.target.value && act("link_care_task", { task_id: e.target.value })}>
              <option value="">Link a care follow-up task…</option>
              {tasks.filter((t) => !(issue.care_task_ids || []).includes(t.id)).map((t) => <option key={t.id} value={t.id}>{t.title || t.id}</option>)}
            </select>
          )}
        </div>
      )}
    </section>
  );
}

function Notices({ issue, onChange }) {
  const [error, setError] = useState("");
  if (!issue.notices?.length) return null;
  const retry = async (notice) => {
    setError("");
    try { onChange((await api.post(`${API}/issues/${issue.id}/notices/${notice.id}/retry`)).data.issue); }
    catch (err) { setError(errorText(err, "The notice was not retried.")); }
  };
  return (
    <section aria-label="Reporter notices"><h2 className="font-semibold">Reporter notices</h2>
      {error && <p role="alert">{error}</p>}
      <ul>{issue.notices.map((n) => (
        <li key={n.id} data-testid={`notice-${n.state}`}>{n.kind.replace(/_/g, " ")}: {n.state.replace(/_/g, " ")}{n.reason ? ` (${n.reason})` : ""}
          {n.state !== "delivered" && <button type="button" onClick={() => retry(n)}>Retry notice</button>}
        </li>))}
      </ul>
    </section>
  );
}
