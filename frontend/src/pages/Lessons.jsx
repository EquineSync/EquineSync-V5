import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Plus, GraduationCap, RotateCcw, XCircle, ShieldAlert, CheckCircle2, CalendarClock, MoreHorizontal, Undo2 } from "lucide-react";
import { toast } from "sonner";
import { activeBarn, api, fmtDate, fmtTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { can } from "../lib/permissions";
import ScheduleChangeProposalPanel from "../components/ScheduleChangeProposalPanel";
import LessonDraftEstimate from "../components/LessonDraftEstimate";
import LessonRequestQueue from "../components/LessonRequestQueue";
import CalendarImport from "../components/CalendarImport";
import GoogleCalendarSync from "../components/GoogleCalendarSync";
import LessonOpeningsEditor from "../components/LessonOpeningsEditor";
import LessonHorseChoices from "../components/LessonHorseChoices";
import LessonCoverageChoice from "../components/LessonCoverageChoice";
import LessonActuals from "../components/LessonActuals";
import LessonImpactReview from "../components/LessonImpactReview";
import { useLessonReviewScreens } from "../lib/lessonReview";
import { stopWarningText } from "../lib/lessonStopWarning";
import { RECORD_FLAGS_FAILED, RECORD_FLAGS_NOTE, RECORD_FLAGS_SUPPORT, RECORD_FLAGS_SUPPORT_TAIL, RECORD_FLAGS_TRUNCATED,
  recordFlagLines, stoppedByRecord } from "../lib/recordStopFlags";
import TrainerPackagesPanel from "../components/TrainerPackagesPanel";
import LateCancelReturn from "../components/LateCancelReturn";
import { Card, PageHeader, StatusPill, Empty } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "../components/FinanceRecovery";
import SoftWarning from "../components/SoftWarning";
import { normalizeStaffDirectory, staffOptions } from "../lib/staffDirectory";
import LessonPrep from "../components/LessonPrep";
import PracticeChecklistDraft from "../components/PracticeChecklistDraft";
import { canBrowseRiderDirectory, riderProfilePath } from "../lib/riderProfiles";
import { useRiderPracticeAvailable } from "../lib/riderPracticeCapability";
import { useSummaryOffered } from "../components/CitedSummary";

const CONFLICT_WINDOW_MIN = 60;

function defaultStart() {
  // Next round half-hour
  const d = new Date();
  d.setMinutes(d.getMinutes() + 60);
  d.setSeconds(0, 0);
  d.setMinutes(d.getMinutes() < 30 ? 0 : 30);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function Lessons() {
  const { user } = useAuth();
  const barn=activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  return <LessonsWorkspace key={JSON.stringify([user?.id,barn,user?.role])} />;
}
function LessonsWorkspace() {
  const { user } = useAuth();
  const isTrainer = user?.role === "trainer";
  const profileOffered = useRiderPracticeAvailable(canBrowseRiderDirectory(user));
  const reviewOn = useLessonReviewScreens();  // FF-15-R005/R006 screens, only while the API offers them
  // FF-38-R011 T1: one check per page; absent while AI_FEATURES leaves it off.
  const prepOffered = useSummaryOffered("lesson-prep", isTrainer);
  // FF-16-R003: absent while AI_FEATURES or TRAINING_FEATURES leaves it off.
  const checklistOffered = useSummaryOffered("practice-checklist", isTrainer);
  // G1 A16 (V5F-073): a trainer or manager raises a safety stop; a manager lifts one.
  const canLiftStop = ["admin", "barn_manager"].includes(user?.role);
  const canRaiseStop = canLiftStop || isTrainer;
  // Mirrors the server: scheduling a lesson (POST /lessons) needs training:write, which admin, barn manager and trainer
  // hold, or anyone it is delegated to. barn_owner reaches the page without it, so it is not offered scheduling.
  const canSchedule = can(user, "training:write");
  // G-152: each row action (mark complete, undo, reschedule, substitute, cancel) posts to a route that needs the same
  // training:write. Someone without it gets no action group, so no row reads its action source or shows a refusal.
  const canActOnLessons = can(user, "training:write");
  const [stops, setStops] = useState([]);
  const [stopsStatus, setStopsStatus] = useState("loading");
  const [recordFlags, setRecordFlags] = useState({ flags: [], status: "loading" });
  const [lessons, setLessons] = useState([]);
  const [riders, setRiders] = useState([]);
  const [horses, setHorses] = useState([]);
  const [staff, setStaff] = useState([]);
  const [addOpen, setAddOpen] = useState(false);
  const [action, setAction] = useState(null);
  const [menuFor, setMenuFor] = useState(null);
  const [purchaseRefreshVersion, setPurchaseRefreshVersion] = useState(0);
  // A package-purchase notification links here with the rider; open the
  // schedule sheet for them at once (founder finding 27 Sep 2026).
  const [searchParams] = useSearchParams();
  const riderParam = searchParams.get("rider");
  useEffect(() => { if (riderParam && canSchedule) setAddOpen(true); }, [riderParam, canSchedule]);

  const scope=useOperationalContext(()=>{setLessons([]);setRiders([]);setHorses([]);setStaff([]);setStops([]);setStopsStatus("loading");setRecordFlags({flags:[],status:"loading"});setAddOpen(false);setAction(null);setMenuFor(null);});
  const {capture,requestConfig}=scope;
  const listGeneration=useRef(0), stopGeneration=useRef(0);
  const load=useCallback(async()=>{const current=capture(),generation=++listGeneration.current;
    try{const r=await api.get("/lessons",requestConfig);if(current()&&generation===listGeneration.current){setLessons(r.data);return r.data;}}
    catch(err){if(current()&&generation===listGeneration.current)toast.error(typeof err?.response?.data?.detail === "string" ? err.response.data.detail : "Could not load lessons");}
  },[capture,requestConfig]);
  const refreshDelivery=useCallback(()=>{
    if(!capture()()) return Promise.resolve(undefined);
    // Re-read purchase balances after a confirmed action or receipt/status
    // check. Keep the package and refund editors mounted; never infer credits.
    setPurchaseRefreshVersion(version=>version+1);
    return load();
  },[capture,load]);
  const loadStops=useCallback(async()=>{const current=capture(),generation=++stopGeneration.current;
    if(!current())return;
    setStopsStatus("loading");
    setRecordFlags(previous=>({...previous,status:"loading"}));
    try{const r=await api.get("/safety-stops",requestConfig);if(current()&&generation===stopGeneration.current){setStops(r.data || []);setStopsStatus("ready");}}
    catch(error){if(current()&&generation===stopGeneration.current){
      const forbidden=error?.response?.status===403;
      if(forbidden)setStops([]);
      setStopsStatus(forbidden?"forbidden":"error");
    }}
    // Both reads must succeed before saying there are no stops. Keep known marks while refreshing;
    // a refusal (403, outside the barn lead) clears them and makes no all-clear claim.
    try{const r=await api.get("/safety-stops/record-flags",requestConfig);if(current()&&generation===stopGeneration.current)setRecordFlags({...r.data,status:"ready"});}
    catch(error){if(current()&&generation===stopGeneration.current)setRecordFlags(previous=>error?.response?.status===403
      ?{flags:[],status:"forbidden"}:{...previous,status:"error"});}
  },[capture,requestConfig]);
  useEffect(()=>{
    load();loadStops();const current=capture();
    api.get("/riders",requestConfig).then(r=>{if(current())setRiders(r.data);}).catch(()=>{if(current())setRiders([]);});
    api.get("/horses",requestConfig).then(r=>{if(current())setHorses(r.data);}).catch(()=>{if(current())setHorses([]);});
    api.get("/staff-portal/staff-directory",requestConfig).then(r=>{if(current())setStaff(normalizeStaffDirectory(r.data));}).catch(()=>{if(current())setStaff([]);});
  },[load,loadStops,capture,requestConfig]);

  const stoppedSubjects = useMemo(() => new Set([...stops.map((st) => st.subject_id), ...stoppedByRecord(recordFlags.flags)]),
    [stops, recordFlags]);

  const fields = useMemo(() => [
    {
      key: "rider_id", label: "Rider", kind: "select", required: true, full: true,
      opts: riders.length === 0
        ? [{ v: "__none__", l: "— No riders yet —" }]
        : riders.map((r) => ({ v: r.id, l: r.full_name })),
    },
    {
      key: "horse_id", label: "Horse", kind: "select", full: true,
      opts: [{ v: "__none__", l: "— TBD —" }, ...horses.map((h) => ({ v: h.id, l: h.name }))],
    },
    { key: "start_time", label: "Start time", type: "datetime-local", required: true },
    { key: "duration_min", label: "Duration (min)", type: "number", placeholder: "Minutes" },
    { key: "focus", label: "Focus", full: true, placeholder: "Lesson focus" },
  ], [riders, horses]);

  const transform = (form) => ({
    ...form,
    start_time: form.start_time ? new Date(form.start_time).toISOString() : new Date().toISOString(),
    duration_min: form.duration_min ? Number(form.duration_min) : 60,
    horse_id: form.horse_id && form.horse_id !== "__none__" ? form.horse_id : null,
  });

  const renderEstimate = (form) => {
    if (!canSchedule || scope.locked || !riders.some(r => r.id === form.rider_id)) return null;
    if (!form.start_time || !Number.isFinite(Date.parse(form.start_time))) return null;
    // A trainer schedules as self. Other schedulers need a selection offered by this form's trainer picker.
    const trainerId = isTrainer ? user?.id : form.trainer_id;
    if (!trainerId || trainerId === "__none__") return null;
    if (!isTrainer && !fields.find(field => field.key === "trainer_id")?.opts.some(option => option.v === trainerId)) return null;
    if (isTrainer && form.trainer_id && form.trainer_id !== trainerId) return null;
    const { start_time, duration_min, horse_id } = transform(form);
    if (!Number.isInteger(duration_min) || duration_min < 1 || duration_min > 480) return null;
    const draft = JSON.stringify({
      trainer_id: trainerId, rider_id: form.rider_id, start_time, duration_min, horse_id,
      student_profile_id: form.student_profile_id || null,
    });
    return <LessonDraftEstimate key={draft} draft={draft} capture={capture} requestConfig={requestConfig} />;
  };

  // Soft scheduling-conflict awareness — never blocks, never alarms.
  // Looks for any existing lesson within ±60 min of the proposed start
  // time involving the same rider OR the same horse. Calm copy per
  // founder direction ("supportive, not corrective").
  const renderWarnings = useCallback((form) => {
    if (!form?.start_time) return null;
    const start = new Date(form.start_time).getTime();
    if (Number.isNaN(start)) return null;
    const windowMs = CONFLICT_WINDOW_MIN * 60 * 1000;
    const notes = [];

    if (form.rider_id && form.rider_id !== "__none__") {
      const clash = lessons.find((l) => {
        if (l.rider_id !== form.rider_id || !l.start_time) return false;
        const t = new Date(l.start_time).getTime();
        return Math.abs(t - start) <= windowMs;
      });
      if (clash) {
        notes.push({
          key: "rider",
          msg: `${clash.rider_name || "This rider"} already has a lesson scheduled nearby in time (${fmtDate(clash.start_time)} ${fmtTime(clash.start_time)}).`,
        });
      }
    }

    if (form.horse_id && form.horse_id !== "__none__") {
      const clash = lessons.find((l) => {
        if (l.horse_id !== form.horse_id || !l.start_time) return false;
        const t = new Date(l.start_time).getTime();
        return Math.abs(t - start) <= windowMs;
      });
      if (clash) {
        notes.push({
          key: "horse",
          msg: `${clash.horse_name || "This horse"} already has a lesson scheduled nearby in time (${fmtDate(clash.start_time)} ${fmtTime(clash.start_time)}).`,
        });
      }
    }

    if (!notes.length) return null;
    return (
      <div className="space-y-2">
        {notes.map((n) => (
          <SoftWarning key={n.key} testid={`lessons-add-conflict-${n.key}`}>
            {n.msg}
          </SoftWarning>
        ))}
      </div>
    );
  }, [lessons]);

  const ridersEmpty = riders.length === 0;

  // F-25-8 (27 Sep 2026): the completion route existed and nothing called it,
  // so no trainer could ever spend a package credit. One click, no sheet.
  // Undo a completion marked on the wrong lesson: the lesson returns to
  // scheduled and the package credit it spent is restored.
  if(scope.locked)return <p role="status">This workspace is locked. Sign in again to continue.</p>;
  return (
    <div data-testid="lessons-page">
      <PageHeader
        eyebrow="Program"
        title="Lesson Program"
        subtitle="Schedule, rider development, and lesson horse workload monitoring."
        action={canSchedule && (
          <button
            onClick={() => setAddOpen(true)}
            disabled={ridersEmpty}
            data-testid="lessons-add-btn"
            className="btn-primary inline-flex items-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed"
            title={ridersEmpty ? "Add a rider first" : ""}
          >
            <Plus className="w-4 h-4" /> Schedule lesson
          </button>
        )}
      />

      <ScheduleChangeProposalPanel lessons={lessons} onLessonsChanged={load} />

      <LessonRequestQueue riders={riders} horses={horses} onBooked={load} />
      {isTrainer && <LessonHorseChoices riders={riders} horses={horses} />}

      <CalendarImport scope={scope} user={user} staff={staff} onImported={load} />
      {isTrainer && <GoogleCalendarSync scope={scope} />}

      <LessonOpeningsEditor riders={riders} staff={staff} user={user} />

      {reviewOn && <LessonImpactReview horses={horses} isTrainer={isTrainer} />}

      {isTrainer && <TrainerPackagesPanel className="mb-6" purchaseRefreshVersion={purchaseRefreshVersion} />}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <Card className="lg:col-span-2">
          <h2 className="font-display text-2xl mb-4">Upcoming Lessons</h2>
          {lessons.length === 0 ? (
            <Empty>
              <GraduationCap strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
              <div className="font-display text-2xl text-equine-ivory mb-1">No lessons scheduled</div>
              {canSchedule && (
                <div className="text-sm text-equine-inkMuted mb-4">
                  {ridersEmpty
                    ? "Add a rider first, then come back to schedule their first lesson."
                    : "Schedule a lesson to get the trainer's day moving."}
                </div>
              )}
              {canSchedule && !ridersEmpty && (
                <button onClick={() => setAddOpen(true)} data-testid="lessons-empty-add" className="btn-primary inline-flex items-center gap-2">
                  <Plus className="w-4 h-4" /> Schedule first lesson
                </button>
              )}
            </Empty>
          ) : (
            lessons.map((l) => {
              const inactive = l.cancelled || l.status === "cancelled";
              const lateUse = isTrainer && l.allowance_uses?.find((use) => use.kind === "late_cancel" && use.state === "used");
              // FF-14-R007-b: with no unit, the package credit a late cancel used. The list's state is the server's check that
              // the purchase holds this lesson's credit, not returned and not held for review.
              const lateCredit = isTrainer && !lateUse && l.completion_state?.allocation === "used_by_late_cancel";
              // The horse and rider the lesson now has, as a booking's stop check reads them (CodeRabbit on #1576).
              const underStop = l.safety_stop || stoppedSubjects.has(l.substitute_horse_id || l.horse_id)
                || stoppedSubjects.has(l.substitute_rider_id || l.rider_id);
              return (
              <div key={l.id} data-testid={`lesson-${l.id}`} className="py-3 hairline flex flex-wrap items-start gap-x-4 gap-y-2">
                <div className="font-display text-xl text-equine-navy w-28 shrink-0">{fmtDate(l.start_time)} · {fmtTime(l.start_time)}</div>
                <div className="flex-1 min-w-[12rem]">
                  <div className="text-equine-ivory truncate">
                    {l.rider_name || "—"}{l.horse_name ? ` on ${l.horse_name}` : ""}
                  </div>
                  <div className="text-sm text-equine-inkMuted truncate">
                    {[l.focus, l.duration_min ? `${l.duration_min} min` : null, l.trainer_name, l.substitution_state === "substituted" ? "substituted" : null, l.rescheduled_at ? "rescheduled" : null]
                      .filter(Boolean).join(" · ")}
                  </div>
                </div>
                {isTrainer && l.allowance_uses?.length > 0 && <ul aria-label="Agreement allowance history">
                  {l.allowance_uses.map(use => <li key={use.id}>
                    {use.kind === "late_cancel" ? "Late cancellation" : "Completed lesson"} · {use.unit_quarters / 4} {use.unit_quarters === 4 ? "unit" : "units"} {use.state}
                    {" · Agreement "}{use.agreement_id}, version {use.version}
                  </li>)}
                </ul>}
                {isTrainer && !l.package_allocation_state && l.package_allocation_reason === "late_cancel_review" &&
                  <p className="text-sm text-equine-inkMuted basis-full" data-testid={`lesson-late-cancel-no-credit-${l.id}`}>
                    No package credit was used for this late cancel: the package needed review when the lesson was cancelled.</p>}
                {lateUse && <LateCancelReturn key={lateUse.id} lesson={l} use={lateUse} scope={scope} refresh={load} />}
                {lateCredit && <LateCancelReturn key={`credit-${l.package_credit_event_id}`} lesson={l} credit scope={scope} refresh={load} />}
                {!inactive && !l.completed && l.guardian_time_review?.start_time && !l.guardian_time_review.applied &&
                  <p>Proposed time for guardian review: {fmtDate(l.guardian_time_review.start_time)} · {fmtTime(l.guardian_time_review.start_time)}. The original time is booked.</p>}
                {underStop && <StatusPill tone="critical" data-testid={`lesson-safety-stop-badge-${l.id}`}>safety stop</StatusPill>}
                <StatusPill tone={inactive ? "critical" : l.completed && !["held","review_required","unconfirmed"].includes(l.completion_state?.allocation || l.package_allocation_state) ? "success" : "info"}>{inactive ? "cancelled" : l.completed ? ["held","review_required","unconfirmed"].includes(l.completion_state?.allocation || l.package_allocation_state) ? "delivery recorded · package use needs review" : "done" : l.completion_review ? l.completion_review.code === "lesson_coverage_review_required" ? "completion not recorded · coverage review needed" : "completion not recorded · review needed" : "scheduled"}</StatusPill>
                {prepOffered && !inactive && !l.completed && <LessonPrep lessonId={l.id} />}
                {checklistOffered && !inactive && (!l.substitute_trainer_id || l.substitute_trainer_id === user?.id) && <PracticeChecklistDraft lessonId={l.id} riderId={l.substitute_rider_id || l.rider_id} />}
                {canActOnLessons && !inactive && !l.completed && (
                  <div className="relative flex flex-wrap items-center justify-end gap-2 basis-full sm:basis-auto">
                    <LessonDeliveryAction lesson={l} action="complete" refresh={refreshDelivery} />
                    <button
                      type="button"
                      onClick={() => setAction({ type: "reschedule", lesson: l })}
                      className="btn-secondary text-sm !py-2 !px-3 inline-flex items-center gap-1.5"
                      data-testid={`lesson-reschedule-${l.id}`}
                      title="Move this lesson; allowed any time until it is marked complete"
                    >
                      <CalendarClock className="w-3.5 h-3.5" /> Reschedule
                    </button>
                    <button
                      type="button"
                      onClick={() => setMenuFor(menuFor === l.id ? null : l.id)}
                      className="btn-secondary text-sm !py-2 !px-2.5 inline-flex items-center"
                      data-testid={`lesson-more-${l.id}`}
                      aria-label="More actions"
                      aria-expanded={menuFor === l.id}
                    >
                      <MoreHorizontal className="w-3.5 h-3.5" />
                    </button>
                    {menuFor === l.id && (
                      <div className="absolute right-0 top-full mt-1 z-20 min-w-[11rem] rounded-lg border border-equine-hairline bg-equine-card shadow-xl py-1" data-testid={`lesson-more-menu-${l.id}`}>
                        <button
                          type="button"
                          onClick={() => { setMenuFor(null); setAction({ type: "substitute", lesson: l }); }}
                          className="w-full text-left px-3 py-2 text-sm text-equine-ivory hover:bg-white/[0.05] inline-flex items-center gap-2"
                          data-testid={`lesson-substitute-${l.id}`}
                        >
                          <RotateCcw className="w-3.5 h-3.5" /> Substitute
                        </button>
                        <button
                          type="button"
                          onClick={() => { setMenuFor(null); setAction({ type: "cancel", lesson: l }); }}
                          className="w-full text-left px-3 py-2 text-sm text-equine-clay hover:bg-white/[0.05] inline-flex items-center gap-2"
                          data-testid={`lesson-cancel-${l.id}`}
                        >
                          <XCircle className="w-3.5 h-3.5" /> Cancel lesson
                        </button>
                        {canRaiseStop && (
                          <button
                            type="button"
                            onClick={() => { setMenuFor(null); setAction({ type: "safety-stop", lesson: l }); }}
                            className="w-full text-left px-3 py-2 text-sm text-equine-clay hover:bg-white/[0.05] inline-flex items-center gap-2"
                            data-testid={`lesson-safety-stop-${l.id}`}
                            title="Stop this lesson and block the horse or rider until a manager lifts the stop"
                          >
                            <ShieldAlert className="w-3.5 h-3.5" /> Safety stop
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}
                {canActOnLessons && inactive && <LessonDeliveryAction lesson={l} action={l.completed ? "reopen" : "complete"} refresh={refreshDelivery} inactive />}
                {canActOnLessons && !inactive && l.completed && (
                  <div className="flex items-center gap-2 basis-full sm:basis-auto justify-end">
                    <LessonDeliveryAction lesson={l} action="reopen" refresh={refreshDelivery} />
                  </div>
                )}
                {reviewOn && <LessonActuals lesson={l} horses={horses} staff={staff} onRecorded={load} />}
              </div>
              );
            })
          )}
        </Card>

        <div className="space-y-6">
        {/* G-152: both reads refused (403) means this person is not shown the barn's stops; a failed read keeps the card. */}
        {!(stopsStatus === "forbidden" && recordFlags.status === "forbidden") && <SafetyStopsCard stops={stops} stopsStatus={stopsStatus} recordFlags={recordFlags} onRetry={loadStops} canLift={canLiftStop} onLifted={() => { loadStops(); load(); }} />}
        <Card>
          <h2 className="font-display text-2xl mb-4">Riders</h2>
          {riders.length === 0 ? (
            <div className="text-sm text-equine-inkMuted py-2">No riders yet.</div>
          ) : riders.map((r) => (
            <div key={r.id} className="py-3 hairline">
              <div className="text-equine-ivory">{r.full_name}</div>
              {profileOffered && <Link className="underline" to={riderProfilePath(r.id)}
                aria-label={`Rider profile for ${r.full_name}`}>Rider profile</Link>}
              <div className="text-sm text-equine-inkMuted mt-0.5">{r.skill_level}{r.goals ? ` · ${r.goals}` : ""}</div>
            </div>
          ))}
        </Card>
        </div>
      </div>

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Schedule Lesson"
        eyebrow="Program"
        fields={fields}
        endpoint="/lessons"
        initialValues={{ start_time: defaultStart(), duration_min: 60, ...(riderParam ? { rider_id: riderParam } : {}) }}
        transform={transform}
        renderTop={renderEstimate}
        renderWarnings={renderWarnings}
        submitLabel="Schedule"
        testidPrefix="lessons-add"
        onCreated={load}
      />

      {/* Mobile FAB — quick aisle-side scheduling. Hidden when no riders. */}
      {canSchedule && !ridersEmpty && (
        <button
          type="button"
          onClick={() => setAddOpen(true)}
          className="fab lg:hidden"
          data-testid="lessons-fab"
          aria-label="Schedule lesson"
        >
          <Plus strokeWidth={1.8} className="w-7 h-7" />
        </button>
      )}
      {action && (
        <LessonActionSheet key={`${action.lesson.id}:${action.type}`}
          action={action}
          riders={riders}
          horses={horses}
          staff={staff}
          onClose={() => setAction(null)}
          onSubmit={() => { setAction(null); load(); loadStops(); }}
        />
      )}
    </div>
  );
}

// Keep helper for future use (default start time).
export { defaultStart };

const LessonActionSheet = ({ action, riders, horses, staff, onClose, onSubmit }) => {
  const [reason, setReason] = useState("");
  const [substituteTrainerId, setSubstituteTrainerId] = useState("");
  const [substituteRiderId, setSubstituteRiderId] = useState(action.lesson.rider_id || "");
  const [substituteHorseId, setSubstituteHorseId] = useState(action.lesson.horse_id || "");
  const [saving, setSaving] = useState(false);
  const isCancel = action.type === "cancel";
  const isStop = action.type === "safety-stop";
  const isReschedule = action.type === "reschedule";
  const toLocalInput = (iso) => {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  const [newStart, setNewStart] = useState(toLocalInput(action.lesson.start_time));
  const [newDuration, setNewDuration] = useState(action.lesson.duration_min || 60);
  const [stopSubject, setStopSubject] = useState(action.lesson.horse_id ? "horse" : "rider");
  const privateForm = useMemo(() => ({ reason, substituteTrainerId, substituteRiderId, substituteHorseId, newStart, newDuration, stopSubject }), [reason, substituteTrainerId, substituteRiderId, substituteHorseId, newStart, newDuration, stopSubject]);
  const editor = useFinanceEditor({ adapter: "lesson_action", subjectId: `${action.lesson.id}:${action.type}`, recordId: action.lesson.id, form: privateForm,
    emptyForm: { reason: "", substituteTrainerId: "", substituteRiderId: action.lesson.rider_id || "", substituteHorseId: action.lesson.horse_id || "", newStart: toLocalInput(action.lesson.start_time), newDuration: String(action.lesson.duration_min || 60), stopSubject: action.lesson.horse_id ? "horse" : "rider" },
    setForm: value => { setReason(value.reason); setSubstituteTrainerId(value.substituteTrainerId); setSubstituteRiderId(value.substituteRiderId); setSubstituteHorseId(value.substituteHorseId); setNewStart(value.newStart); setNewDuration(value.newDuration); setStopSubject(value.stopSubject); }, label: "Lesson change", onSuccess: (result) => {
      if (result?.state === "guardian_time_review_required") {
        toast.info("Guardian review requested. The original time is still booked. Reschedule after approval.");
        return onSubmit();
      }
      // Founder 2026-10-31T13:33Z: when availability cannot be confirmed the move goes ahead, with a warning.
      if (Array.isArray(result?.conflict_warnings) && result.conflict_warnings.length) {
        toast.warning("Lesson moved. Some participants' availability could not be confirmed; check the schedule.");
      }
      // Founder 18 Nov 2026 ("Q4 warn"): a safety stop doesn't refuse a staff move; it warns.
      const stopWarning = stopWarningText(result?.safety_stop_warnings);
      if (stopWarning) toast.warning(stopWarning);
      // A substitution's overlaps on what it did not change only warn (the kinds only, never whose booking).
      if (Array.isArray(result?.overlaps) && result.overlaps.length) {
        toast.warning(result.overlaps.some((entry) => entry?.state === "recorded_conflict")
          ? "Substitution recorded. Someone in this lesson is also booked at this time; check the schedule."
          : "Substitution recorded. Some participants' availability could not be confirmed; check the schedule.");
      }
      return onSubmit();
    } });
  const canSubmit = (isReschedule ? Boolean(newStart) : reason.trim().length > 0) && !saving && !editor.disabled;
  const trainerOptions = staffOptions((staff || []).filter((person) => person.role === "trainer"));

  const submit = async (e) => {
    e.preventDefault();
    if (!canSubmit) return;
    if (isReschedule && (!/^\d+$/.test(String(newDuration)) || !Number.isSafeInteger(Number(newDuration)) || Number(newDuration)<=0 || Number.isNaN(new Date(newStart).getTime()))) { editor.setError("Enter a valid start time and a whole positive duration. Your inputs are retained."); return; }
    setSaving(true);
    await editor.execute(action.type, { target_id: action.lesson.id, payload: isReschedule ? {
      start_time: new Date(newStart).toISOString(),
      duration_min: Number(newDuration),
      reason: reason.trim() || null,
    } : isStop ? {
      subject: stopSubject,
      reason: reason.trim(),
    } : isCancel ? {
      reason: reason.trim(),
      cancelled_at: new Date().toISOString(),
    } : {
      reason: reason.trim(),
      substitute_trainer_id: substituteTrainerId || null,
      substitute_rider_id: substituteRiderId || null,
      substitute_horse_id: substituteHorseId || null,
    } });
    setSaving(false);
  };

  if (editor.locked) return <p>Protected change inputs are locked. Reopen after signing in.</p>;
  return (
    <div className="fixed inset-0 z-[60] flex justify-end" data-testid={`lesson-${action.type}-sheet`}>
      <div className="absolute inset-0 bg-equine-black/70 backdrop-blur-sm" onClick={() => editor.guardLeave(onClose)} />
      <form onSubmit={submit} className="relative h-full w-full max-w-md bg-equine-card border-l border-equine-hairline shadow-2xl overflow-y-auto px-6 py-6 space-y-4">
        <FinanceRecovery editor={editor} />
        <fieldset disabled={editor.disabled}>
        <div className="flex items-start justify-between gap-3">
          <div>
            <div className="label-eyebrow mb-1">Lesson Workflow</div>
            <h2 className="font-display text-2xl text-equine-ivory">{isReschedule ? "Reschedule Lesson" : isStop ? "Safety Stop" : isCancel ? "Cancel Lesson" : "Record Substitution"}</h2>
          </div>
          <button type="button" onClick={() => editor.guardLeave(onClose)} className="text-equine-inkMuted hover:text-equine-ivory p-1.5 rounded-md hover:bg-white/[0.05]" aria-label="Close">×</button>
        </div>

        {isStop && (
          <div className="space-y-3">
            <p className="text-sm text-equine-inkMuted">
              This lesson ends now. The horse or rider you choose is blocked from every later lesson and training entry until an admin or barn manager lifts the stop.
            </p>
            <label className="block">
              <div className="label-eyebrow mb-1.5">Who is stopped</div>
              <select value={stopSubject} onChange={(e) => setStopSubject(e.target.value)} data-testid="lesson-safety-stop-subject" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]">
                {action.lesson.horse_id && <option value="horse">{action.lesson.horse_name || "The horse"} (horse)</option>}
                {action.lesson.rider_id && <option value="rider">{action.lesson.rider_name || "The rider"} (rider)</option>}
              </select>
            </label>
          </div>
        )}

        {isReschedule && (
          <div className="space-y-3">
            <p className="text-sm text-equine-inkMuted">A lesson can move at any time until it is marked complete. The rider keeps the credit.</p>
            <label className="block">
              <div className="label-eyebrow mb-1.5">New start</div>
              <input type="datetime-local" value={newStart} onChange={(e) => setNewStart(e.target.value)} data-testid="lesson-reschedule-start" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]" />
            </label>
            <label className="block">
              <div className="label-eyebrow mb-1.5">Duration (min)</div>
              <input type="text" inputMode="numeric" min={1} max={480} value={newDuration} onChange={(e) => setNewDuration(e.target.value)} data-testid="lesson-reschedule-duration" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]" />
            </label>
          </div>
        )}

        {!isCancel && !isStop && !isReschedule && (
          <div className="grid grid-cols-1 gap-4">
            <label className="block">
              <div className="label-eyebrow mb-1.5">Substitute trainer</div>
              <select value={substituteTrainerId} onChange={(e) => setSubstituteTrainerId(e.target.value)} data-testid="lesson-substitute-trainer-id" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]">
                <option value="">No trainer change</option>
                {trainerOptions.map((trainer) => <option key={trainer.v} value={trainer.v}>{trainer.l}</option>)}
              </select>
            </label>
            <label className="block">
              <div className="label-eyebrow mb-1.5">Substitute rider</div>
              <select value={substituteRiderId} onChange={(e) => setSubstituteRiderId(e.target.value)} data-testid="lesson-substitute-rider-id" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]">
                <option value="">No rider change</option>
                {riders.map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
              </select>
            </label>
            <label className="block">
              <div className="label-eyebrow mb-1.5">Substitute horse</div>
              <select value={substituteHorseId || ""} onChange={(e) => setSubstituteHorseId(e.target.value)} data-testid="lesson-substitute-horse-id" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]">
                <option value="">No horse change</option>
                {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
              </select>
            </label>
          </div>
        )}

        <label className="block">
          <div className="label-eyebrow mb-1.5">{isReschedule ? "Reason (optional)" : "Reason"}</div>
          <textarea rows={4} value={reason} onChange={(e) => setReason(e.target.value)} data-testid={`lesson-${action.type}-reason`} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] transition-colors resize-y" />
        </label>
        <div className="sticky bottom-0 -mx-6 px-6 pt-3 pb-1 mt-4 bg-equine-card/95 backdrop-blur-md border-t border-equine-hairline flex items-center justify-end gap-2">
          <button type="button" onClick={() => editor.guardLeave(onClose)} className="btn-secondary tap-44" data-testid={`lesson-${action.type}-close`}>Close</button>
          <button type="submit" disabled={!canSubmit} className="btn-primary tap-44" data-testid={`lesson-${action.type}-submit`}>
            {saving ? "Saving..." : isReschedule ? "Move lesson" : isStop ? "Raise safety stop" : isCancel ? "Cancel lesson" : "Save substitution"}
          </button>
        </div>
        </fieldset>
      </form>
    </div>
  );
};

// G1 A16 (V5F-073): the barn's active safety stops, with a manager-only lift.
const SafetyStopsCard = ({ stops, stopsStatus = "loading", recordFlags = { flags: [], status: "loading" }, onRetry, canLift, onLifted }) => {
  const flags = Array.isArray(recordFlags?.flags) ? recordFlags.flags : [];
  const flagsFailed = recordFlags?.status === "error";
  const readsReady = stopsStatus === "ready" && recordFlags?.status === "ready";
  const readsLoading = stopsStatus === "loading" || recordFlags?.status === "loading";
  const [lifting, setLifting] = useState(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const privateForm = useMemo(() => ({ lifting, reason }), [lifting, reason]);
  const editor = useFinanceEditor({ adapter: "safety_stop_lift", subjectId: "safety-stops", enabled: canLift, form: privateForm,
    emptyForm: { lifting: null, reason: "" }, setForm: value => { setLifting(value.lifting); setReason(value.reason); }, label: "Safety stop review", onSuccess: () => onLifted() });

  const lift = async (stop) => {
    if (!reason.trim() || busy) return;
    setBusy(true);
    try {
      if (!await editor.execute("lift", { target_id: stop.id, payload: { reason: reason.trim() } })) return;
      toast.success("Safety stop lifted");
      setLifting(null);
      setReason("");
      onLifted();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not lift the safety stop");
    } finally {
      setBusy(false);
    }
  };

  if (editor.locked) return <p>Protected safety stop inputs are locked.</p>;
  return (
    <Card data-testid="safety-stops-card">
      {canLift && <FinanceRecovery editor={editor} />}
      <h2 className="font-display text-2xl mb-1 flex items-center gap-2"><ShieldAlert className="w-5 h-5 text-equine-clay" /> Safety Stops</h2>
      <div className="text-sm text-equine-inkMuted mb-3">A stopped horse or rider cannot be scheduled until a manager lifts the stop.</div>
      {readsReady && stops.length === 0 && flags.length === 0 && (
        <div className="text-sm text-equine-inkMuted py-2" data-testid="safety-stops-empty">No active safety stops.</div>
      )}
      {readsLoading && <div className="text-sm text-equine-inkMuted py-2" role="status" data-testid="safety-stops-loading">Loading safety stops…</div>}
      {stopsStatus === "error" && (
        <div className="text-sm text-equine-inkMuted py-2" data-testid="safety-stops-failed">
          Safety stops couldn't be loaded.{" "}
          <button type="button" onClick={() => onRetry && onRetry()} className="underline underline-offset-4" data-testid="safety-stops-retry">Try again</button>
        </div>
      )}
      {flagsFailed && (
        <div className="text-sm text-equine-inkMuted py-2" data-testid="safety-stop-record-flags-failed">
          {RECORD_FLAGS_FAILED}{" "}
          <button type="button" onClick={() => onRetry && onRetry()} className="underline underline-offset-4" data-testid="safety-stop-record-flags-retry">Try again</button>
        </div>
      )}
      {stops.map((st) => (
        <div key={st.id} className="py-3 hairline" data-testid={`safety-stop-${st.id}`}>
          <div className="text-equine-ivory">{st.subject_name || st.subject_id} <span className="text-equine-inkMuted text-sm">({st.subject_type})</span></div>
          <div className="text-sm text-equine-inkMuted mt-0.5">{st.reason}</div>
          <div className="text-sm text-equine-inkMuted mt-0.5">Raised {st.raised_at ? fmtDate(st.raised_at) : ""}{st.raised_by_name ? ` by ${st.raised_by_name}` : ""}</div>
          {canLift && lifting !== st.id && (
            <button type="button" onClick={() => { setLifting(st.id); setReason(""); }} data-testid={`safety-stop-lift-${st.id}`} className="btn-secondary text-sm !py-1.5 !px-3 mt-2">Lift stop</button>
          )}
          {canLift && lifting === st.id && (
            <fieldset disabled={editor.disabled} className="mt-2 space-y-2">
              <textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why it is safe to resume" data-testid={`safety-stop-lift-reason-${st.id}`} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-sm resize-y" />
              <div className="flex gap-2">
                <button type="button" onClick={() => lift(st)} disabled={!reason.trim() || busy} data-testid={`safety-stop-lift-confirm-${st.id}`} className="btn-primary text-sm !py-1.5 !px-3 disabled:opacity-40">{busy ? "Lifting…" : "Confirm lift"}</button>
                <button type="button" onClick={() => editor.guardLeave(() => setLifting(null))} className="btn-secondary text-sm !py-1.5 !px-3">Keep stop</button>
              </div>
            </fieldset>
          )}
        </div>
      ))}
      {flags.length > 0 && (
        <div className="mt-3" data-testid="safety-stop-record-flags">
          <h3 className="text-sm text-equine-ivory">Marked on Records</h3>
          <div className="text-sm text-equine-inkMuted mb-1" data-testid="safety-stop-record-flags-note">
            {RECORD_FLAGS_NOTE} <Link to="/support" className="underline underline-offset-4">{RECORD_FLAGS_SUPPORT}</Link> {RECORD_FLAGS_SUPPORT_TAIL}
          </div>
          {flags.map((flag) => (
            <div key={`${flag.subject_type}:${flag.subject_id}`} className="py-3 hairline" data-testid={`safety-stop-record-${flag.subject_id}`}>
              <div className="text-equine-ivory">{flag.subject_name || flag.subject_id} <span className="text-equine-inkMuted text-sm">({flag.subject_type})</span></div>
              {recordFlagLines(flag.reasons).map((line) => (
                <div key={line} className="text-sm text-equine-inkMuted mt-0.5">{line}</div>
              ))}
            </div>
          ))}
          {recordFlags?.truncated && <div className="text-sm text-equine-inkMuted mt-2" data-testid="safety-stop-record-flags-truncated">{RECORD_FLAGS_TRUNCATED}</div>}
        </div>
      )}
    </Card>
  );
};

// This adapter preserves only the confirmed-click command locator and its exact
// lesson source privately. Agreement/package authority is checked at the domain
// transaction boundary; the editor never exposes or claims to review terms.
function LessonDeliveryAction({ lesson, action, refresh, inactive = false }) {
  const [editingCoverage, setEditingCoverage] = useState(false);
  const [form, setForm] = useState({});
  const [refreshRequired,setRefreshRequired] = useState(false);
  const editor = useFinanceEditor({ adapter:"lesson_completion", subjectId:lesson.id, recordId:lesson.id,
    form, setForm, emptyForm:{}, label:`Lesson ${action === "complete" ? "completion" : "undo"}`,
    onSuccess:async()=>{ setRefreshRequired(true); const current=await refresh();
      if(!Array.isArray(current) || !current.some(row=>row.id===lesson.id)) throw new Error("Current lesson status unavailable");
      setRefreshRequired(false); },
    onRestore:saved=>{ if(saved.baseVersion === "review-required-after-rejected-payment") refresh(); },
  });
  const review = action === "complete" && lesson.completion_review;
  const allocationHeld = action === "reopen" && ["held","review_required","unconfirmed"].includes(lesson.completion_state?.allocation || lesson.package_allocation_state);
  const refreshStatus = async () => {
    if(editor.pending) await editor.check();
    else {
      const source=await editor.refreshSource(true); const current=await refresh();
      if(source && Array.isArray(current) && current.some(row=>row.id===lesson.id)) setRefreshRequired(false);
      return;
    }
    await refresh();
  };
  if(inactive && !editor.pending && !editor.error && !refreshRequired) return null;
  return <div className="space-y-2 max-w-lg" data-testid={`lesson-delivery-${lesson.id}`}>
    {action === "complete" && !inactive && lesson.can_choose_coverage &&
      <LessonCoverageChoice lessonId={lesson.id} editor={editor} onEditing={setEditingCoverage}
        onSaved={async () => {
          setRefreshRequired(true);
          const rows = await refresh();
          const version = await editor.refreshSource(true);
          if (!version || !rows?.some(row => row.id === lesson.id)) throw new Error("Refresh required");
          setRefreshRequired(false);
          setEditingCoverage(false);
        }} />}
    {review && <p role="status">{review.code === "lesson_coverage_review_required" ? "Completion not recorded — coverage review needed. Ask the assigned trainer to review the included lesson coverage before a purchased credit is used." : typeof review.message === "string" ? review.message : "Completion not recorded — lesson source review needed."}</p>}
    {allocationHeld && <p role="status">Delivery recorded — package use needs review before undo.</p>}
    {refreshRequired && <p role="status">Action recorded — refresh the lesson status before another action.</p>}
    {editor.pending && <p role="status">Result not confirmed. Refresh status to check the saved action; it will not be submitted again.</p>}
    {!inactive && <button type="button" disabled={editor.disabled || Boolean(review) || allocationHeld || refreshRequired || (lesson.can_choose_coverage && editingCoverage)}
      onClick={()=>editor.execute(action,{target_id:lesson.id,payload:{}})}
      className="btn-secondary text-sm !py-2 !px-3 inline-flex items-center gap-1.5"
      data-testid={`lesson-${action === "complete" ? "complete" : "reopen"}-${lesson.id}`}
      title={action === "complete" ? "Record delivery after current coverage checks" : "Undo this completion and restore its exact purchased credit, if any"}>
      {action === "complete" ? <><CheckCircle2 className="w-3.5 h-3.5" /> Mark complete</> : <><Undo2 className="w-3.5 h-3.5" /> Undo</>}
    </button>}
    {(editor.pending || review || allocationHeld || editor.error || refreshRequired) && <button type="button" className="btn-secondary text-sm" disabled={editor.busy || editor.locked} onClick={refreshStatus}>Refresh status</button>}
    <FinanceRecovery editor={editor} />
  </div>;
}
