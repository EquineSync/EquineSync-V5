import useCareRead from "../hooks/useCareRead";
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "../components/CareEditorStatus";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle, BellRing, Check, ClipboardCheck, HandHelping, RefreshCw, ShieldCheck, Users, X,
} from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate, fmtTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { useLocation, useNavigate } from "react-router-dom";
import { Card, PageHeader, SectionEyebrow, StatusPill } from "../components/Primitives";
import CommunityHelpProgramsCard from "../components/CommunityHelpProgramsCard";

/**
 * Community Help — founder decisions 4–5 Sep and 8 Sep 2026.
 *
 * One page, two audiences:
 *   * members (rider / horse owner / guardian): opt in, see the routine-care
 *     board, report "I did this" (which lands as PENDING STAFF REVIEW and is
 *     never the official record until approved), and send an alert to the
 *     horse's trainer or the barn admin/manager;
 *   * staff (trainer / barn manager / barn admin): the program switches and
 *     the review queue — approve or reject reports, acknowledge alerts, and
 *     see which alerts have escalated after 24 hours unacknowledged.
 *
 * Routine husbandry only. Nothing here creates a medication, health, or
 * incident record; the backend refuses those tasks outright.
 */

const MEMBER_ROLES = ["rider", "horse_owner", "parent"];
const REVIEWER_ROLES = ["admin", "barn_manager", "trainer"];

const KIND_LABELS = { injury: "Injury observed", issue: "Issue / concern", work_order: "Work-order item" };

const labelFor = (value) => String(value || "").replace(/_/g, " ");

const newClientId = () => {
  try {
    if (window.crypto?.randomUUID) return `report-${window.crypto.randomUUID()}`;
  } catch {
    /* fall through */
  }
  return `report-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
};

const errorText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (!detail) return fallback;
  if (typeof detail === "string") return detail;
  return detail.message || fallback;
};

// Each editor on this page sends the version it last read, and the server refuses it if the record has changed since.
// So Refresh (page.follow) and an editor's own action (versionFirst) read the version first and the rows after it: a
// change made in between is refused, not overwritten. An editor's first version is still read once its row is on screen,
// on opening the page or coming back from another view; the server's own checks are what hold in that gap.
const usePageEditor = (page, options) => {
  const editor = useCareEditor({ ...options, versionFirst: true });
  const latest = useRef(editor); latest.current = editor;
  const { follow } = page;
  // An earlier refusal's message goes when the person asks for a new look (Refresh, the review button), and at once: one
  // that comes while the rows are read, or while a switch or an appeal is saved, stays. A held action keeps its message.
  const lookAgain = useCallback((asked) => {
    const { pending, setError, refreshSource } = latest.current;
    if (asked && !pending) setError("");
    return refreshSource();
  }, []);
  useEffect(() => follow(lookAgain), [follow, lookAgain]);
  // The current saved information is this page's own rows, so reviewing it brings them up to date. Typed input stays.
  return { ...editor, reviewSource: async () => { if (await lookAgain(true)) await page.loadRows(); } };
};

export default function CommunityHelp() {
  const { user } = useAuth();
  const role = String(user?.role || "").toLowerCase();
  const isMember = MEMBER_ROLES.includes(role);
  const isReviewer = REVIEWER_ROLES.includes(role);

  const [settings, setSettings] = useState(null);
  const [board, setBoard] = useState(null);
  const [queue, setQueue] = useState(null);
  const [error, setError] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  // FF-23 (community_help_v2): what the server has switched on, and what is not built.
  const [caps, setCaps] = useState({ v2: false, unavailable: {} });

  const read=useCareRead(()=>{setSettings(null);setBoard(null);setQueue(null);});
  const editors = useRef(new Set());
  const follow = useCallback((readVersion) => { editors.current.add(readVersion); return () => { editors.current.delete(readVersion); }; }, []);
  // Loads are numbered, so an older one that answers last changes nothing. One that only reads rows still waits for the
  // versions a Refresh is reading, or those could be newer than its rows.
  const loads = useRef(0);
  const versions = useRef(null);
  const load = useCallback(async (readVersions, asked = false) => {
    const mine = ++loads.current;
    const newest = () => loads.current === mine;
    setRefreshing(true);
    setError(null);
    try {
      if (readVersions) versions.current = Promise.all([...editors.current].map((readVersion) => readVersion(asked)));
      await versions.current;
      const s = await read("/community-help/settings");
      if (!newest()) return false;
      setSettings(s.data);
      let c;
      try { c = (await read("/community-help/capabilities")).data || { v2: false, unavailable: {} }; }
      // Unknown is not "off": the time field stays, since a server with the
      // switch on refuses a report without it (and one without ignores it).
      catch { c = { v2: false, unknown: true, unavailable: {} }; }
      if (!newest()) return false;
      setCaps(c);
      if (isMember) {
        const b = await read("/community-help/board");
        if (!newest()) return false;
        setBoard(b.data);
      }
      if (isReviewer) {
        const q = await read("/community-help/review-queue");
        if (!newest()) return false;
        setQueue(q.data);
      }
      return true;
    } catch (err) {
      if (newest()) setError(errorText(err, "Could not load community help."));
      return false;
    } finally {
      if (newest()) setRefreshing(false);
    }
  }, [isMember, isReviewer,read]);
  const loadRows = useCallback(() => load(false), [load]);
  const refresh = useCallback(() => load(true, true), [load]);
  const changed = useCallback(() => load(true), [load]);
  // Rows being read again, or that could not be, are not what a version just read stands for: nothing is decided on them.
  const page = { follow, loadRows, current: !refreshing && !error };

  useEffect(() => { loadRows(); }, [loadRows]);

  return (
    <div className="max-w-6xl mx-auto pb-20 lg:pb-8" data-testid="community-help-page">
      <PageHeader
        eyebrow="Community Help"
        title="Routine care, together"
        subtitle="Opted-in riders, owners, and guardians can help with routine husbandry across the horses their program covers. Every report waits for staff review before it counts, and alerts go straight to the horse's trainer or the barn office."
        action={
          <button onClick={refresh} disabled={refreshing} className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50" data-testid="community-help-refresh">
            <RefreshCw className="w-4 h-4" /> Refresh
          </button>
        }
      />

      {error && (
        <Card hover={false} className="mb-6">
          <div className="py-8 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Community help unavailable</div>
            <div className="text-[13px] text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      )}

      {!settings && !error && (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading community help...</div></Card>
      )}

      {settings && (
        <>
          <ProgramPanel settings={settings} onChange={changed} isMember={isMember} />
          <CommunityHelpProgramsCard userId={user?.id} />
          {isMember && board && <MemberBoard board={board} settings={settings} onChange={changed} page={page} caps={caps} />}
          {isReviewer && queue && <ReviewQueue queue={queue} page={page} />}
          {caps.v2 && Object.keys(caps.unavailable || {}).length > 0 && (
            <Card hover={false} className="mb-6" data-testid="community-help-unavailable">
              <div className="label-eyebrow-muted mb-2">Not available yet</div>
              <ul className="list-disc ml-5 text-[12.5px] text-equine-inkMuted">
                {Object.entries(caps.unavailable).map(([key, text]) => <li key={key}>{text}</li>)}
              </ul>
            </Card>
          )}
          <PolicyFooter settings={settings} />
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Program switches + membership
// ---------------------------------------------------------------------------

const ProgramPanel = ({ settings, onChange, isMember }) => {
  const [busy, setBusy] = useState(null);

  const runEscalations = async () => {
    setBusy("escalations");
    try {
      const r = await api.post("/community-help/escalations/run", {});
      const stats = r.data?.stats || {};
      toast.success(stats.escalated
        ? `Checked ${stats.scanned} open alert${stats.scanned === 1 ? "" : "s"}; ${stats.escalated} escalated to the barn admin and manager.`
        : `Checked ${stats.scanned || 0} open alert${stats.scanned === 1 ? "" : "s"}; none past 24 hours.`);
      onChange();
    } catch (err) {
      toast.error(errorText(err, "Could not run the escalation check."));
    } finally {
      setBusy(null);
    }
  };

  const flip = async (key, url, payload, okMessage) => {
    setBusy(key);
    try {
      await api.put(url, payload);
      toast.success(okMessage);
      onChange();
    } catch (err) {
      toast.error(errorText(err, "Could not update community help."));
    } finally {
      setBusy(null);
    }
  };

  const scope = settings.scope || {};
  const membership = settings.membership || {};

  return (
    <>
      <SectionEyebrow>Program</SectionEyebrow>
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5 mb-10">
        <Card hover={false} data-testid="community-help-facility-switch">
          <div className="flex items-center gap-2 mb-3">
            <Users className="w-4 h-4 text-equine-lilac" />
            <h2 className="font-display text-2xl text-equine-ink">Facility-wide</h2>
          </div>
          <div className="text-[13px] text-equine-inkMuted mb-4">
            Turned on by a barn admin or barn manager. Every opted-in rider, owner, and guardian at the facility sees the routine-care board for every horse.
          </div>
          <div className="flex items-center justify-between gap-3">
            <StatusPill tone={settings.facility?.enabled ? "success" : "neutral"}>{settings.facility?.enabled ? "On" : "Off"}</StatusPill>
            {settings.can_manage_facility && (
              <button
                className="btn-secondary"
                data-testid="community-help-facility-toggle"
                disabled={busy === "facility"}
                onClick={() => flip("facility", "/community-help/settings/facility", { enabled: !settings.facility?.enabled }, settings.facility?.enabled ? "Community help turned off for the facility." : "Community help turned on for the facility.")}
              >
                {settings.facility?.enabled ? "Turn off" : "Turn on"}
              </button>
            )}
          </div>
          {settings.can_manage_facility && (
            // F-35-11 (9 Oct 2026): the page promised that a barn manager runs
            // the escalation check by hand during the launch window; nothing
            // offered it. Alerts unacknowledged for 24 hours escalate here.
            <div className="mt-4 pt-3 border-t border-equine-hairline flex items-center justify-between gap-3">
              <div className="text-[12.5px] text-equine-inkMuted">
                Alerts nobody has acknowledged for 24 hours escalate to the barn admin and manager. Run the check now.
              </div>
              <button
                className="btn-secondary whitespace-nowrap"
                data-testid="community-help-run-escalations"
                disabled={busy === "escalations"}
                onClick={runEscalations}
              >
                Run escalation check
              </button>
            </div>
          )}
        </Card>

        <Card hover={false} data-testid="community-help-trainer-switch">
          <div className="flex items-center gap-2 mb-3">
            <ClipboardCheck className="w-4 h-4 text-equine-lilac" />
            <h2 className="font-display text-2xl text-equine-ink">Trainer rosters</h2>
          </div>
          <div className="text-[13px] text-equine-inkMuted mb-4">
            A trainer can enable it independently for their own roster: the horses they are assigned to and the horses on their lessons.
          </div>
          {settings.my_trainer_program ? (
            <div className="flex items-center justify-between gap-3">
              <StatusPill tone={settings.my_trainer_program.enabled ? "success" : "neutral"}>
                {settings.my_trainer_program.enabled ? "On for my roster" : "Off for my roster"}
              </StatusPill>
              <button
                className="btn-secondary"
                disabled={busy === "trainer"}
                onClick={() => flip("trainer", "/community-help/settings/trainer", { enabled: !settings.my_trainer_program.enabled }, settings.my_trainer_program.enabled ? "Community help turned off for your roster." : "Community help turned on for your roster.")}
              >
                {settings.my_trainer_program.enabled ? "Turn off" : "Turn on"}
              </button>
            </div>
          ) : (
            <div className="space-y-2">
              {(settings.trainer_programs || []).length === 0 && <div className="text-[13px] text-equine-inkMuted">No trainer has turned it on yet.</div>}
              {(settings.trainer_programs || []).map((p) => (
                <div key={p.trainer_user_id} className="flex items-center justify-between text-[13px]">
                  <span className="text-equine-ink">{p.trainer_name}</span>
                  <StatusPill tone={p.enabled ? "success" : "neutral"}>{p.enabled ? "On" : "Off"}</StatusPill>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card hover={false} data-testid="community-help-membership">
          <div className="flex items-center gap-2 mb-3">
            <HandHelping className="w-4 h-4 text-equine-lilac" />
            <h2 className="font-display text-2xl text-equine-ink">My participation</h2>
          </div>
          {isMember ? (
            <>
              <div className="text-[13px] text-equine-inkMuted mb-4">
                {scope.mode === "facility" && "You are covered facility-wide. You can report on any routine-care task on the board."}
                {scope.mode === "trainer" && `You are covered by your trainer's roster (${(scope.horse_ids || []).length} horse${(scope.horse_ids || []).length === 1 ? "" : "s"}).`}
                {scope.mode === "not_opted_in" && "A program covers you. Opt in to see the board and send alerts."}
                {scope.mode === "off" && "Community help is not turned on for you yet. Ask your barn manager or trainer."}
                {scope.mode === "not_admitted" && "This program admits members by invitation or request. Opt in here, then ask to join (or accept an invitation) under Who can help."}
              </div>
              <div className="flex items-center justify-between gap-3">
                <StatusPill tone={membership.opted_in ? "success" : "neutral"}>{membership.opted_in ? "Opted in" : "Not opted in"}</StatusPill>
                <button
                  className="btn-secondary"
                  disabled={busy === "membership"}
                  data-testid="community-help-opt-in"
                  onClick={() => flip("membership", "/community-help/membership", { opted_in: !membership.opted_in }, membership.opted_in ? "You have opted out of community help." : "You have opted in to community help.")}
                >
                  {membership.opted_in ? "Opt out" : "Opt in"}
                </button>
              </div>
            </>
          ) : (
            <div className="text-[13px] text-equine-inkMuted">
              Riders, horse owners, and guardians opt themselves in. Staff review what they report.
            </div>
          )}
        </Card>
      </div>
    </>
  );
};

// ---------------------------------------------------------------------------
// Member board: tasks to report on, alerts to send, my history
// ---------------------------------------------------------------------------

const VIEW_LABELS = { available: "Available work", mine: "My reports", helped: "I helped" };

const MemberBoard = ({ board, settings, onChange, page, caps = {} }) => {
  const scope = board.scope || {};
  const active = scope.mode === "facility" || scope.mode === "trainer";
  const horseName = (id) => board.horses?.[id] || "Horse";
  const myPending = new Set(board.my_pending_task_ids || []);
  const location = useLocation();
  const navigate = useNavigate();
  const asked = new URLSearchParams(location.search).get("view");
  const view = caps.v2 && ["mine", "helped"].includes(asked) ? asked : "available";
  const setView = (next) => navigate({ search: next === "available" ? "" : `?view=${next}` }, { replace: true });

  if (caps.v2 && view !== "available") {
    const reports = (board.my_reports || []).filter((r) => view === "mine" || r.status === "approved");
    return (
      <>
        <ViewTabs view={view} setView={setView} />
        <Card hover={false} className="mb-10" data-testid={`community-help-view-${view}`}>
          {reports.length === 0 ? <EmptyState>{view === "helped" ? "Nothing approved yet." : "You have not reported anything yet."}</EmptyState> : (
            <div className="space-y-2">
              {reports.map((r) => (
                <div key={r.id}><div className="flex items-center justify-between gap-3 text-[12.5px]">
                  <span className="text-equine-ink truncate">{r.task_title}{r.performed_at ? ` · done ${fmtDate(r.performed_at)} ${fmtTime(r.performed_at)}` : ""}{r.accepted_as === "factual_report" ? " · accepted as a report; staff record the task" : ""}</span>
                  <ReportPill status={r.status} acceptedAs={r.accepted_as} />
                </div><WhyNotApproved report={r} /></div>
              ))}
            </div>
          )}
        </Card>
      </>
    );
  }

  return (
    <>
      {caps.v2 && <ViewTabs view={view} setView={setView} />}
      <SectionEyebrow>Routine care board</SectionEyebrow>
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6 mb-10">
        <div className="xl:col-span-2">
          <Card hover={false} data-testid="community-help-board">
            {!active ? (
              <EmptyState>
                {scope.mode === "not_admitted"
                  ? "You are not admitted to this program yet. See Who can help above."
                  : scope.mode === "not_opted_in"
                  ? "Opt in above to see today's routine-care tasks."
                  : "The board opens when your facility or trainer turns community help on and you opt in."}
              </EmptyState>
            ) : board.tasks.length === 0 ? (
              <EmptyState>No routine-care tasks are open right now. Feed, turnout, mucking, water, hay nets, and blanketing appear here when scheduled.</EmptyState>
            ) : (
              <div className="space-y-3">
                {board.tasks.map((task) => (
                  <TaskRow key={task.id} task={task} horseName={horseName} page={page} mine={myPending.has(task.id)} askWhen={Boolean(caps.v2 || caps.unknown)}
                    canReport={board.report_task_ids?.includes(task.id) ?? true} />
                ))}
              </div>
            )}
          </Card>
        </div>
        <div className="space-y-6">
          {/* B31: an opted-in member may alert before a program admits them (the server says so). */}
          <AlertComposer board={board} active={board.can_alert ?? active} page={page} />
          <MyActivity board={board} horseName={horseName} onChange={onChange} />
        </div>
      </div>
    </>
  );
};

const ViewTabs = ({ view, setView }) => (
  <div className="flex gap-2 mb-4" role="tablist" aria-label="Community help views">
    {Object.entries(VIEW_LABELS).map(([key, label]) => (
      <button key={key} type="button" role="tab" aria-selected={view === key} onClick={() => setView(key)}
        className={view === key ? "btn-primary text-[12px] py-1.5 px-3" : "btn-secondary text-[12px] py-1.5 px-3"}
        data-testid={`community-help-tab-${key}`}>{label}</button>
    ))}
  </div>
);

const localNow = () => {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

const TaskRow = ({ task, horseName, page, mine = false, askWhen = false, canReport = true }) => {
  const [notes, setNotes] = useState("");
  // FF-23-R004: when the member actually did the work (their local time).
  // It starts empty so a page left open never records its load time.
  const [doneAt, setDoneAt] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = task.community_review_state === "pending";
  const editor = usePageEditor(page, { name: "community_task", subjectId: task.id, form: { notes }, enabled: canReport,
    holdsInput: saved => !pending && Boolean(saved.notes?.trim()),
    setForm: saved => setNotes(saved.notes || ""), onSuccess: () => { setNotes(""); return page.loadRows(); }, label: "Community task report" });
  const off = editor.disabled || !page.current;
  // FF-23-R010: the same report sent again after a lost answer keeps its id,
  // so the server records it once; a changed report gets a new id.
  const attempt = React.useRef({ key: null, id: null });

  const report = async (outcome) => {
    if (off) return;
    setBusy(true);
    try {
      const values = { outcome, notes: notes.trim() || null };
      if (askWhen) {
        const when = new Date(doneAt);
        if (!doneAt || Number.isNaN(when.getTime())) { toast.error("Say when you did it."); return; }
        values.performed_at = when.toISOString();
      }
      const key = JSON.stringify(values);
      if (attempt.current.key !== key) attempt.current = { key, id: newClientId() };
      const result = await editor.execute("report", { client_report_id: attempt.current.id, ...values });
      if (!result) return;
      attempt.current = { key: null, id: null };
      toast.success("Reported. A trainer or barn manager will review it.");
    } catch (err) {
      toast.error(errorText(err, "Could not send this report."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`community-help-task-${task.id}`}>
      <CareEditorStatus editor={editor} />
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="text-equine-ink font-display text-xl leading-tight">{task.title}</div>
          <div className="text-[12.5px] text-equine-inkMuted mt-1">
            {labelFor(task.routine_care_type || task.category)} · {(task.linked_horse_ids || []).map(horseName).join(", ") || "Facility"} · {fmtTime(task.scheduled_at)} {fmtDate(task.scheduled_at)}
          </div>
        </div>
        {pending ? (
          <StatusPill tone="warning" data-testid="community-help-pending">Pending staff review</StatusPill>
        ) : (
          <StatusPill tone="neutral">{labelFor(task.status)}</StatusPill>
        )}
      </div>
      {!canReport ? (
        <div className="text-[12.5px] text-equine-inkMuted mt-3" data-testid={`community-help-not-yours-${task.id}`}>
          Your guardian or the barn reports this one.
        </div>
      ) : pending ? (
        <div className="text-[12.5px] text-equine-inkMuted mt-3">
          {mine ? "Your report is waiting" : "A report on this task is already waiting"} for a trainer or barn manager. It is not on the official record until they approve it.
        </div>
      ) : (
        <div className="mt-3 flex flex-col sm:flex-row gap-2">
          {askWhen && (
            <label className="text-[12px] text-equine-inkMuted flex flex-col">When you did it
              <span className="flex gap-1">
                <input type="datetime-local" className="input-field" value={doneAt} onChange={(e) => setDoneAt(e.target.value)}
                  data-testid={`community-help-done-at-${task.id}`} disabled={editor.busy || editor.pending || editor.locked} />
                <button type="button" className="btn-secondary text-[12px] px-2" onClick={() => setDoneAt(localNow())}
                  disabled={editor.busy || editor.pending || editor.locked} data-testid={`community-help-done-now-${task.id}`}>Now</button>
              </span>
            </label>
          )}
          <input disabled={editor.busy || editor.pending || editor.locked}
            className="input-field flex-1"
            placeholder="Optional note (what you did, anything staff should know)"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            maxLength={2000}
          />
          <button className="btn-primary inline-flex items-center gap-2 disabled:opacity-50" disabled={busy || off} onClick={() => report("done")} data-testid={`community-help-report-${task.id}`}>
            <Check className="w-4 h-4" /> I did this
          </button>
          <button className="btn-secondary disabled:opacity-50" disabled={busy || off} onClick={() => report("partial")}>Partly done</button>
        </div>
      )}
    </div>
  );
};

const AlertComposer = ({ board, active, page }) => {
  const horses = useMemo(() => board.alertable_horses || [], [board.alertable_horses]);
  const [horseId, setHorseId] = useState("");
  const [kind, setKind] = useState("issue");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  // The horse is filled in for the person, so only a message counts as something typed.
  const editor = usePageEditor(page, { name: "community_alert", subjectId: null, holdsInput: saved => Boolean(saved.message?.trim()),
    form: { horseId, kind, message }, setForm: saved => { setHorseId(saved.horseId || ""); setKind(saved.kind || "issue"); setMessage(saved.message || ""); },
    enabled: active, onSuccess: () => { setMessage(""); return page.loadRows(); }, label: "Community care alert" });
  useEffect(() => {
    if (!horseId && horses.length) setHorseId(horses[0].id);
  }, [horses, horseId]);

  const send = async () => {
    if (editor.disabled) return;
    if (!horseId || message.trim().length < 3) {
      toast.error("Pick a horse and describe what you saw.");
      return;
    }
    setBusy(true);
    try {
      const r = await editor.execute("alert", { horse_id: horseId, kind, message: message.trim() });
      if (!r) return;
      const route = r.data?.route === "trainer" ? "the horse's trainer" : "the barn admin and manager";
      toast.success(`Alert sent to ${route}. They must acknowledge it; it escalates after 24 hours if not.`);
    } catch (err) {
      toast.error(errorText(err, "Could not send this alert."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card hover={false} data-testid="community-help-alert">
      <div className="flex items-center gap-2 mb-3">
        <BellRing className="w-4 h-4 text-equine-clay" />
        <h2 className="font-display text-2xl text-equine-ink">Send an alert</h2>
      </div>
      <div className="text-[12.5px] text-equine-inkMuted mb-4">
        Noticed an injury, an issue, or something that needs fixing? This goes to the horse's trainer, or to the barn admin and manager when no trainer is assigned. It is a heads-up for staff, not a health or incident record.
      </div>
      <CareEditorStatus editor={editor} />
      {!active ? (
        <div className="text-[13px] text-equine-inkMuted" data-testid="community-help-alert-closed">
          {board.scope?.opted_in && board.scope?.mode !== "off" ? "Your guardian or the barn sends alerts for your horse." : "Opt in to send alerts."}
        </div>
      ) : (
        <div className="space-y-2">
          <select disabled={editor.busy || editor.pending || editor.locked} className="input-field w-full" value={horseId} onChange={(e) => setHorseId(e.target.value)} data-testid="community-help-alert-horse">
            {horses.map((h) => <option key={h.id} value={h.id}>{h.name || "Horse"}</option>)}
          </select>
          <select disabled={editor.busy || editor.pending || editor.locked} className="input-field w-full" value={kind} onChange={(e) => setKind(e.target.value)} data-testid="community-help-alert-kind">
            {Object.entries(KIND_LABELS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
          <textarea disabled={editor.busy || editor.pending || editor.locked} className="input-field w-full min-h-[88px]" placeholder="What did you observe?" value={message} onChange={(e) => setMessage(e.target.value)} maxLength={2000} />
          <button className="btn-primary w-full disabled:opacity-50" disabled={busy || editor.disabled} onClick={send} data-testid="community-help-alert-send">Send alert</button>
        </div>
      )}
    </Card>
  );
};

const MyActivity = ({ board, horseName, onChange }) => {
  const reports = board.my_reports || [];
  const alerts = board.my_alerts || [];
  // G1 WS-E (HLF-118): the reporter appeals a rejection once; a different reviewer decides.
  const appeal = async (r) => {
    const why = window.prompt("Why should this decision be reviewed again?");
    if (!why || !why.trim()) return;
    try { await api.post(`/community-help/reports/${r.id}/appeal`, { note: why.trim() }); toast.success("Appeal sent to a different reviewer"); onChange?.(); }
    catch (err) { toast.error(errorText(err, "Could not appeal.")); }
  };
  if (!reports.length && !alerts.length) return null;
  return (
    <Card hover={false} data-testid="community-help-my-activity">
      <div className="flex items-center gap-2 mb-3">
        <ShieldCheck className="w-4 h-4 text-equine-lilac" />
        <h2 className="font-display text-2xl text-equine-ink">My activity</h2>
      </div>
      <div className="space-y-2">
        {reports.slice(0, 8).map((r) => (
          <div key={r.id}><div className="flex items-center justify-between gap-3 text-[12.5px]">
            <span className="text-equine-ink truncate">{r.task_title}{r.appeal ? " · appealed" : ""}</span>
            <span className="flex items-center gap-2">
              {r.status === "rejected" && !r.appeal && <button type="button" onClick={() => appeal(r)} data-testid={`community-help-appeal-${r.id}`} className="text-[11.5px] underline text-equine-ink">Appeal</button>}
              <ReportPill status={r.status} acceptedAs={r.accepted_as} />
            </span>
          </div><WhyNotApproved report={r} /></div>
        ))}
        {alerts.slice(0, 8).map((a) => (
          <div key={a.id} className="flex items-center justify-between gap-3 text-[12.5px]">
            <span className="text-equine-ink truncate">{KIND_LABELS[a.kind] || labelFor(a.kind)} · {a.horse_name || horseName(a.horse_id)}</span>
            <AlertPill alert={a} />
          </div>
        ))}
      </div>
    </Card>
  );
};

// ---------------------------------------------------------------------------
// Staff review queue
// ---------------------------------------------------------------------------

const ReviewQueue = ({ queue, page }) => {
  const [busyId, setBusyId] = useState(null);
  const [notes, setNotes] = useState({});
  // Only a note in a box on this screen counts as typed: a report someone else has decided has none.
  const editor = usePageEditor(page, { name: "community_review", subjectId: null, form: { notes },
    holdsInput: saved => queue.reports.some((r) => r.can_review !== false && saved.notes?.[r.id]?.trim()),
    setForm: saved => setNotes(saved.notes || {}), onSuccess: page.loadRows, label: "Community review notes" });
  const off = editor.disabled || !page.current;
  const horseName = (id) => queue.horses?.[id] || "Horse";

  const act = async (id, url, okMessage, body) => {
    if (off) return;
    setBusyId(id);
    try {
      const action = url.split("/").pop();
      const done = await editor.execute(action, { record_id: id, ...(body || {}) });
      if (!done) return;
      // FF-23-R006: an approval the QR-081 gate kept as a factual report recorded nothing.
      const factual = [done?.data?.accepted_as, done?.data?.result?.accepted_as].includes("factual_report");
      toast.success(factual ? "Accepted as a report. The task was not recorded; record it from the task list." : okMessage);
      setNotes(({ [id]: _decided, ...others }) => others);
    } catch (err) {
      toast.error(errorText(err, "Could not complete that action."));
    } finally {
      setBusyId(null);
    }
  };

  const counts = queue.counts || {};

  return (
    <>
      <CareEditorStatus editor={editor} />
      <SectionEyebrow>Staff review</SectionEyebrow>
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6 mb-10">
        <Card hover={false} data-testid="community-help-review-reports">
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center gap-2">
              <ClipboardCheck className="w-4 h-4 text-equine-lilac" />
              <h2 className="font-display text-2xl text-equine-ink">Reports to review</h2>
            </div>
            <StatusPill tone={counts.pending_reports ? "warning" : "neutral"}>{counts.pending_reports || 0} pending</StatusPill>
          </div>
          {queue.reports.length === 0 ? (
            <EmptyState>Nothing waiting. Approved reports become the official completion, credited to you as the reviewer.</EmptyState>
          ) : (
            <div className="space-y-3">
              {queue.reports.map((r) => (
                <div key={r.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`community-help-review-${r.id}`}>
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="text-equine-ink font-display text-xl leading-tight">{r.task_title}</div>
                      <div className="text-[12.5px] text-equine-inkMuted mt-1">
                        {r.reported_by_name} ({labelFor(r.reported_by_role)}) · {labelFor(r.outcome)} · {(r.linked_horse_ids || []).map(horseName).join(", ")} · {fmtTime(r.reported_at)} {fmtDate(r.reported_at)}{r.performed_at ? ` · done ${fmtTime(r.performed_at)} ${fmtDate(r.performed_at)}` : ""}{r.member_withdrawn_at ? " · member has left community help" : ""}
                      </div>
                      {r.notes && <div className="text-[12.5px] text-equine-ink mt-2">“{r.notes}”</div>}
                    </div>
                    <StatusPill tone="warning" data-testid="community-help-pending">{r.appeal ? "Appeal: second review" : "Pending staff review"}</StatusPill>
                  </div>
                  {r.appeal && <div className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`community-help-appeal-note-${r.id}`}>Appeal: “{r.appeal.reason}” · first decision {labelFor(r.appeal.previous_decision)}{r.appeal.previous_note ? ` (“${r.appeal.previous_note}”)` : ""}</div>}
                  {r.can_review === false ? (
                    <div className="mt-3 text-[12.5px] text-equine-inkMuted" data-testid={`community-help-barred-${r.id}`}>Someone else must decide this one: you reported it, recused yourself, or made the first decision.</div>
                  ) : (
                  <div className="mt-3 flex flex-col sm:flex-row gap-2">
                    <input disabled={editor.busy || editor.pending || editor.locked} className="input-field flex-1" placeholder="Reviewer note (needed to not approve)" value={notes[r.id] || ""} onChange={(e) => setNotes((n) => ({ ...n, [r.id]: e.target.value }))} maxLength={2000} />
                    <button className="btn-primary inline-flex items-center gap-2 disabled:opacity-50" disabled={busyId === r.id || off} onClick={() => act(r.id, `/community-help/reports/${r.id}/approve`, "Approved and written to the official record.", { note: notes[r.id] || null })}>
                      <Check className="w-4 h-4" /> Approve
                    </button>
                    <button className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50" disabled={busyId === r.id || off || !(notes[r.id] || "").trim()} title="Say why, so the member knows" onClick={() => act(r.id, `/community-help/reports/${r.id}/reject`, "Not approved. The task is back on the board.", { note: notes[r.id] || null })}>
                      <X className="w-4 h-4" /> Not approved
                    </button>
                    <button className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50" disabled={busyId === r.id || off} data-testid={`community-help-recuse-${r.id}`} onClick={() => { const why = window.prompt("Why are you recusing yourself?"); if (why && why.trim()) act(r.id, `/community-help/reports/${r.id}/recuse`, "Recused. Another reviewer will decide.", { note: why.trim() }); }}>
                      Recuse
                    </button>
                  </div>
                  )}
                </div>
              ))}
            </div>
          )}
          {(queue.recent_decisions || []).length > 0 && (
            <div className="mt-5 pt-4 border-t border-equine-hairline">
              <div className="text-[11px] uppercase tracking-wide text-equine-inkMuted mb-2">Recent decisions</div>
              <div className="space-y-1.5">
                {queue.recent_decisions.slice(0, 6).map((r) => (
                  <div key={r.id} className="flex items-center justify-between gap-3 text-[12.5px]">
                    <span className="text-equine-ink truncate">{r.task_title} · {r.reported_by_name}</span>
                    <ReportPill status={r.status} acceptedAs={r.accepted_as} />
                  </div>
                ))}
              </div>
            </div>
          )}
        </Card>

        <Card hover={false} data-testid="community-help-review-alerts">
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center gap-2">
              <BellRing className="w-4 h-4 text-equine-clay" />
              <h2 className="font-display text-2xl text-equine-ink">Alerts</h2>
            </div>
            <div className="flex items-center gap-2">
              {counts.escalated_alerts > 0 && <StatusPill tone="urgent">{counts.escalated_alerts} escalated</StatusPill>}
              <StatusPill tone={counts.open_alerts ? "warning" : "neutral"}>{counts.open_alerts || 0} open</StatusPill>
            </div>
          </div>
          <div className="text-[12.5px] text-equine-inkMuted mb-4">
            Alerts must be acknowledged. An alert unacknowledged for {queue.escalation?.hours || 24} hours escalates to the barn admin and manager
            {queue.escalation?.automation_enabled ? " automatically." : " (automatic escalation is off during the launch window; a barn manager runs it manually)."}
          </div>
          {queue.alerts.length === 0 ? (
            <EmptyState>No community alerts.</EmptyState>
          ) : (
            <div className="space-y-3">
              {queue.alerts.map((a) => (
                <div key={a.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`community-help-alert-${a.id}`}>
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="text-equine-ink font-display text-xl leading-tight">{KIND_LABELS[a.kind] || labelFor(a.kind)} · {a.horse_name || horseName(a.horse_id)}</div>
                      <div className="text-[12.5px] text-equine-inkMuted mt-1">
                        {a.reported_by_name} · sent to {a.route === "trainer" ? "the assigned trainer" : "barn admin/manager"} · {fmtTime(a.created_at)} {fmtDate(a.created_at)}
                      </div>
                      <div className="text-[12.5px] text-equine-ink mt-2">“{a.message}”</div>
                    </div>
                    <AlertPill alert={a} />
                  </div>
                  {a.status === "open" && (
                    <div className="mt-3">
                      <button className="btn-primary inline-flex items-center gap-2 disabled:opacity-50" disabled={busyId === a.id || off} onClick={() => act(a.id, `/community-help/alerts/${a.id}/acknowledge`, "Acknowledged. The member has been told.")}>
                        <Check className="w-4 h-4" /> Acknowledge
                      </button>
                    </div>
                  )}
                  {a.status === "acknowledged" && (
                    <div className="text-[12px] text-equine-inkMuted mt-2">Acknowledged by {a.acknowledged_by_name || "staff"} · {fmtTime(a.acknowledged_at)} {fmtDate(a.acknowledged_at)}</div>
                  )}
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>
    </>
  );
};

// ---------------------------------------------------------------------------
// Small pieces
// ---------------------------------------------------------------------------

const ReportPill = ({ status, acceptedAs }) => {
  if (status === "approved" && acceptedAs === "factual_report") return <StatusPill tone="info" data-testid="community-help-factual">Accepted as a report</StatusPill>;
  if (status === "approved") return <StatusPill tone="success">Approved</StatusPill>;
  if (status === "rejected") return <StatusPill tone="neutral">Not approved</StatusPill>;
  if (status === "superseded_by_staff") return <StatusPill tone="neutral" data-testid="community-help-superseded">Recorded by staff</StatusPill>;
  return <StatusPill tone="warning" data-testid="community-help-pending">Pending staff review</StatusPill>;
};

// The reviewer is told that the member sees why a report was not approved, so the member's own lists show it. After an
// appeal the report waits again, and the first decision's note is kept with the appeal. An approval's note is not shown:
// it belongs to the task's record, and its writer is not told that the member reads it.
const WhyNotApproved = ({ report }) => {
  const rejected = report.status === "rejected";
  const note = rejected ? report.review_note : report.status === "pending_community_review" ? report.appeal?.previous_note : null;
  if (!note) return null;
  return (
    <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words" data-testid={`community-help-why-${report.id}`}>
      {rejected ? `Not approved by ${report.reviewed_by_name || "a reviewer"}` : "First decision, not approved"}: “{note}”
    </div>
  );
};

const AlertPill = ({ alert }) => {
  if (alert.status === "acknowledged") return <StatusPill tone="success">Acknowledged</StatusPill>;
  if (alert.escalated_at) return <StatusPill tone="urgent">Escalated, unacknowledged</StatusPill>;
  return <StatusPill tone="warning">Awaiting acknowledgement</StatusPill>;
};

const EmptyState = ({ children }) => (
  <div className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 py-8 px-5 text-center">
    <div className="mx-auto mb-3 h-1 w-10 rounded-full bg-equine-ice" />
    <div className="text-[13px] leading-relaxed text-equine-inkMuted">{children}</div>
  </div>
);

const PolicyFooter = ({ settings }) => {
  const policy = settings.policy || {};
  const routine = [...(policy.routine_task_categories || []), ...(policy.routine_custom_types || [])].map(labelFor).join(", ");
  return (
    <Card hover={false} data-testid="community-help-policy">
      <div className="text-[12.5px] text-equine-inkMuted leading-relaxed">
        <b className="text-equine-ink">Routine husbandry only.</b> Community help covers {routine || "feed, turnout, stall cleaning, water, hay nets, and blanketing"}. Medication, veterinary, farrier, and rehab work never appear here and cannot be reported through it. A member's report is not on the official record until a trainer, barn manager, or barn admin approves it. Alerts notify staff and never create a health, medication, or incident record.
      </div>
    </Card>
  );
};
