import SetupAssignmentsCard from "../components/onboarding/SetupAssignmentsCard";
import React, { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useLocation } from "react-router-dom";
import { api, track, activeBarn, fmtDateTime } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Logo } from "../components/Logo";
import { useLook } from "../lib/looks";
import { BrandLoader } from "../components/BrandLoader";
import { Check, ChevronRight, ChevronLeft, Rocket, Building2 } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import { requestRecoveryLeave } from "../lib/recoveryLifecycle";
import useSetupPageScope from "../hooks/useSetupPageScope";
import AiWorkflowPanel from "../components/AiWorkflowPanel";

import { STEP_META } from "../lib/onboardingMeta";
import BarnStep from "../components/onboarding/BarnStep";
import CrudStep from "../components/onboarding/CrudStep";
import { OwnersStep, HorsesStep, RidersStep } from "../components/onboarding/RecordsStep";
import StaffStep from "../components/onboarding/StaffStep";
import ReviewStep from "../components/onboarding/ReviewStep";
import SetupCompletePanel from "../components/onboarding/SetupCompletePanel";
import OperationsSetupStep from "../components/onboarding/OperationsSetupStep";

/**
 * Guided setup — self-service onboarding shell (FF-05-R011: no staffed service).
 * Scoped composition and guarded step navigation. Editors live under components/onboarding/*.
 * Private input preservation is separate from saved operational records.
 */
const renderStep = (stepId, onAnyChange, onFinish, requestConfig) => {
  switch (stepId) {
    case "barn":           return <BarnStep onAnyChange={onAnyChange} />;
    case "locations":      return <CrudStep kind="locations" onAnyChange={onAnyChange} />;
    case "owners":         return <OwnersStep onAnyChange={onAnyChange} />;
    case "horses":         return <HorsesStep onAnyChange={onAnyChange} />;
    case "riders":         return <RidersStep onAnyChange={onAnyChange} />;
    case "feed_templates": return <CrudStep kind="feed_templates" onAnyChange={onAnyChange} />;
    case "inventory":      return <CrudStep kind="inventory" onAnyChange={onAnyChange} />;
    case "operations_setup": return <OperationsSetupStep onAnyChange={onAnyChange} />;
    case "staff":          return <StaffStep onAnyChange={onAnyChange} />;
    case "schedules":      return <CrudStep kind="schedules" onAnyChange={onAnyChange} />;
    case "review":         return <ReviewStep onFinish={onFinish} requestConfig={requestConfig} />;
    default:               return null;
  }
};

export default function Onboarding({ setupReadiness = null }) {
  const { user } = useAuth();
  const location = useLocation();
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  return <OnboardingWorkspace key={JSON.stringify([user?.id, barn, user?.role, location.search])} user={user} barn={barn} setupReadiness={setupReadiness} />;
}

function OnboardingWorkspace({ user, barn, setupReadiness }) {
  const look = useLook(user);
  const navigate = useNavigate();
  const location = useLocation();
  const requestedStep = useRef(new URLSearchParams(location.search).get("step"));
  const [steps, setSteps] = useState([]);
  const [progress, setProgress] = useState(null);
  const [readiness, setReadiness] = useState(setupReadiness);
  const [currentId, setCurrentId] = useState("barn");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);

  const [pageError, setPageError] = useState("");
  const [retry, setRetry] = useState(0);
  const [navigating, setNavigating] = useState(false);
  const navigationBusy = useRef(false), progressQueue = useRef(Promise.resolve()), editingMarkers = useRef(new Set());
  const scope = useSetupPageScope(user, barn, () => {
    setSteps([]); setProgress(null); setReadiness(null); setPageError(""); setLoadError(false);
  });
  const { config, capture, current: isCurrent } = scope;

  useEffect(() => {
    const attempt = capture(); let live = true;
    setLoading(true); setLoadError(false);
    Promise.all([api.get("/onboarding/steps", config), api.get("/onboarding/progress", config), api.get("/onboarding/readiness", config)])
      .then(([s, p, ready]) => {
        if (!live || !isCurrent(attempt)) return;
        // Recurring schedules remain hidden until their scheduler is enabled.
        const visibleSteps = s.data.steps.filter((step) => step.id !== "schedules");
        const eligible = (id) => visibleSteps.some((step) => step.id === id);
        const startId = eligible(requestedStep.current) ? requestedStep.current
          : eligible(p.data.current_step) ? p.data.current_step
            : (visibleSteps.find((step) => p.data.steps?.[step.id] !== "complete")?.id || visibleSteps[0]?.id);
        setSteps(visibleSteps); setProgress(p.data); setReadiness(ready.data); setCurrentId(startId);
      })
      .catch(() => { if (live && isCurrent(attempt)) setLoadError(true); })
      .finally(() => { if (live && isCurrent(attempt)) setLoading(false); });
    return () => { live = false; };
  }, [config, capture, isCurrent, retry]);

  // Serialize progress writes so an earlier typing marker cannot arrive after
  // a later step review. Queued work never carries across an account or lock.
  const patchProgress = (body) => {
    const attempt = capture();
    const job = progressQueue.current.catch(() => undefined).then(async () => {
      if (!isCurrent(attempt)) return null;
      const response = await api.patch("/onboarding/progress", body, config);
      if (!isCurrent(attempt)) return null;
      setProgress(response.data); return response.data;
    });
    progressQueue.current = job;
    return job;
  };
  const setStepStatus = (step_id, status) => patchProgress({ step_id, status });
  const setCurrent = async (step_id) => {
    if (!steps.some((step) => step.id === step_id)) return false;
    const saved = await patchProgress({ current_step: step_id });
    if (saved) setCurrentId(step_id);
    return !!saved;
  };
  const refreshReadiness = async () => {
    const attempt = capture();
    const response = await api.get("/onboarding/readiness", config);
    if (!isCurrent(attempt)) return null;
    setReadiness(response.data); return response.data;
  };
  const leave = async (action) => {
    if (navigationBusy.current || scope.locked) return false;
    navigationBusy.current = true; setNavigating(true); setPageError("");
    const attempt = capture();
    try { return await requestRecoveryLeave(() => isCurrent(attempt) ? action() : false); }
    catch { if (isCurrent(attempt)) setPageError("The setup step could not be confirmed. Your private input is retained; check this page before continuing."); return false; }
    finally { if (isCurrent(attempt)) { navigationBusy.current = false; setNavigating(false); } }
  };
  const markEditing = () => {
    if (progress?.steps?.[currentId] === "in_progress" || editingMarkers.current.has(currentId)) return;
    editingMarkers.current.add(currentId);
    const attempt = capture();
    setStepStatus(currentId, "in_progress").catch(() => {
      if (isCurrent(attempt)) setPageError("Setup progress could not be saved. Check the editor's private recovery status for your input.");
    }).finally(() => editingMarkers.current.delete(currentId));
  };

  if (scope.locked) return <p role="status">Setup is locked. Reopen this page after signing in again.</p>;
  if (loadError) return <div role="alert">Setup could not be loaded. Your private drafts have not been removed.<button className="btn-secondary ml-3" onClick={() => setRetry((n) => n + 1)}>Retry setup</button></div>;
  if (loading || !progress) return <BrandLoader label="Loading setup…" />;

  const stepIndex = steps.findIndex((s) => s.id === currentId);
  const current = steps[stepIndex];
  const Icon = STEP_META[current?.id]?.icon || Building2;
  // Founder-beta: compute percent off visible steps only (hidden ones don't count).
  const completedVisible = steps.filter((s) =>
    (progress.steps?.[s.id] || "pending") === "complete"
  ).length;
  const percent = steps.length === 0 ? 0 : Math.round(100 * completedVisible / steps.length);
  const currentStatus = progress.steps?.[currentId] || "pending";
  const currentStatusLabel = currentStatus.replace(/_/g, " ");
  const readinessBlockers = readiness?.blockers || [];
  const readinessWarnings = readiness?.warnings || [];
  // FF-05-R001: waiting on someone else (an invitation not yet accepted); shown apart, never counted as done.
  const pendingApprovals = readiness?.pending_approvals || [];
  // Founder C66 (b): horses with no owner (as a CSV import may leave them) stay a to-do until an owner is set.
  const ownerNeeded = readiness?.owner_needed || [];
  const canFinalizeSetup = readiness?.can_finalize === true;
  // FF-05-R010: who has a step, when anyone does.
  const holderOf = (id) => [...(readiness?.required_steps || []), ...(readiness?.optional_steps || [])].find((step) => step.id === id)?.assigned_to;

  const next = () => leave(async () => {
    // Only current saved records establish readiness. A retained private draft
    // cannot mark an otherwise empty required step as operationally complete.
    const ready = await refreshReadiness();
    if (!ready) return false;
    const savedStep = [...(ready.required_steps || []), ...(ready.optional_steps || [])].find((step) => step.id === currentId);
    await setStepStatus(currentId, savedStep?.status === "complete" ? "complete" : "in_progress");
    if (stepIndex < steps.length - 1) return setCurrent(steps[stepIndex + 1].id);
    return true;
  });
  const skip = () => leave(async () => {
    await setStepStatus(currentId, "skipped");
    track("onboarding.step_skipped", { step: currentId });
    if (stepIndex < steps.length - 1) return setCurrent(steps[stepIndex + 1].id);
    return true;
  });
  const back = () => leave(() => stepIndex > 0 ? setCurrent(steps[stepIndex - 1].id) : false);
  const launch = () => leave(async () => {
    if (!canFinalizeSetup) { toast.error("Only a facility admin or barn owner can launch setup."); return false; }
    const attempt = capture();
    try {
      if (!await setStepStatus("review", "complete")) return false;
      const response = await api.post("/onboarding/complete", undefined, config);
      if (!isCurrent(attempt)) return false;
      if (response.data?.readiness) setReadiness(response.data.readiness);
      track("onboarding.completed", { percent: 100 }); toast.success("Barn setup complete!"); navigate("/"); return true;
    } catch (error) {
      if (!isCurrent(attempt)) return false;
      const status = error?.response?.status, detail = error?.response?.data?.detail;
      // FF-05-R001: a refused review step carries no readiness of its own; read the saved one again.
      if (status === 409 && detail?.code === "step_not_complete") { await refreshReadiness().catch(() => null); toast.error(detail.message || "Setup still has required blockers."); }
      else if (status === 409 && detail) { setReadiness(detail); toast.error(detail.message || "Setup still has required blockers."); }
      else if (status === 403) toast.error("Only a facility admin or barn owner can launch setup.");
      else setPageError("Setup completion could not be confirmed. Review the saved setup status before trying again.");
      return false;
    }
  });

  return (
    <div data-testid="onboarding-page" className="max-w-7xl">
      <div className="mb-5"><Logo size={68} circuits={look} /></div>
      <PageHeader
        eyebrow="Guided setup"
        title="Welcome to your barn"
        subtitle="A guided walkthrough to bring your facility online. Private recovery preserves unfinished input; use each editor’s action to save official records."
        action={
          <div className="text-right">
            <div className="label-eyebrow">Setup progress</div>
            <div className="font-display text-3xl text-equine-ink mt-1">{percent}%</div>
          </div>
        }
      />

      <AiWorkflowPanel guidedMigration onRecordsChanged={refreshReadiness} />

      {pageError && <p role="alert" className="mb-4">{pageError}</p>}
      <SetupCompletePanel progress={progress} loadError={loadError || loading} blockers={Array.isArray(readiness?.blockers) ? readiness.blockers : null} />

      {!progress.completed && <SetupAssignmentsCard steps={steps} onChanged={() => refreshReadiness().catch(() => null)} />}
      {readiness && (
        <Card hover={false} className="mb-6" data-testid="setup-readiness-panel">
          <div className="flex flex-col md:flex-row md:items-start md:justify-between gap-4">
            <div>
              <div className="label-eyebrow">Backend Readiness</div>
              <h2 className="font-display text-2xl text-equine-ivory mt-1">
                {readiness.can_complete
                  ? "Ready To Launch"
                  : canFinalizeSetup
                    ? "Required Setup Evidence Needed"
                    : "Read-Only Setup Review"}
              </h2>
              <p className="mt-2 text-sm leading-relaxed text-equine-inkMuted">
                {canFinalizeSetup
                  ? "Facility setup completion is now checked by the server before launch."
                  : "Barn managers can inspect setup readiness, but only a facility admin or barn owner can launch the barn."}
              </p>
              {readiness.generated_at && (
                <p className="mt-1 text-sm text-equine-inkMuted" data-testid="setup-readiness-as-of">
                  Checked {fmtDateTime(readiness.generated_at)} from saved records.
                </p>
              )}
            </div>
            <StatusPill tone={readiness.can_complete ? "success" : canFinalizeSetup ? "warning" : "neutral"}>
              {readiness.can_complete ? "ready" : canFinalizeSetup ? `${readinessBlockers.length} blocker${readinessBlockers.length === 1 ? "" : "s"}` : "view only"}
            </StatusPill>
          </div>
          {readinessBlockers.length > 0 && (
            <div className="mt-4 grid md:grid-cols-2 gap-2" data-testid="setup-readiness-blockers">
              {readinessBlockers.slice(0, 6).map((item) => {
                // FF-05-R004: the server sends `reason`; each blocker opens its step.
                const reachable = steps.some((s) => s.id === item.step_id);
                return (
                  <button
                    type="button"
                    key={item.step_id}
                    onClick={() => reachable && leave(() => setCurrent(item.step_id))}
                    disabled={!reachable || navigating}
                    data-testid={`setup-blocker-${item.step_id}`}
                    className="text-left rounded-xl border border-equine-clay/25 bg-equine-clay/10 px-3 py-2 enabled:hover:border-equine-clay/50 disabled:cursor-default"
                  >
                    <div className="text-sm uppercase tracking-[0.06em] text-equine-ink">{item.label || item.step_id}</div>
                    <div className="text-sm text-equine-inkMuted mt-1">{item.reason || item.message}</div>
                  </button>
                );
              })}
            </div>
          )}
          {readinessWarnings.length > 0 && (
            <div className="mt-3 text-sm text-equine-inkMuted" data-testid="setup-readiness-warnings">
              {readinessWarnings.length} non-blocking setup note{readinessWarnings.length === 1 ? "" : "s"} recorded.
            </div>
          )}
          {pendingApprovals.length > 0 && (
            <div className="mt-3" data-testid="setup-readiness-pending">
              <p className="text-sm text-equine-inkMuted">
                Waiting on {pendingApprovals.length} {pendingApprovals.length === 1 ? "person" : "people"}. These do not count as done until they accept.
              </p>
              <ul className="mt-1 space-y-0.5 text-sm text-equine-inkMuted">
                {pendingApprovals.slice(0, 6).map((item) => (
                  <li key={item.id || item.email} data-testid={`setup-pending-${item.id || item.email}`}>
                    {item.email || "An invitation"}{item.role ? ` (${item.role.replace(/_/g, " ")})` : ""}: {item.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {ownerNeeded.length > 0 && (
            <div className="mt-3" data-testid="setup-readiness-owner-needed">
              <p className="text-sm text-equine-inkMuted">
                Owner needed for {ownerNeeded.length} {ownerNeeded.length === 1 ? "horse" : "horses"}. Choose each owner on the horse's page.
              </p>
              <ul className="mt-1 space-y-0.5 text-sm text-equine-inkMuted">
                {ownerNeeded.slice(0, 6).map((item) => (
                  <li key={item.horse_id} data-testid={`setup-owner-needed-${item.horse_id}`}>
                    <Link className="underline" to={`/horses/${item.horse_id}`}>{item.name || "A horse"}</Link>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Card>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-4 gap-6">
        {/* ───── Stepper ───── */}
        <Card hover={false} className="lg:col-span-1 !p-3 self-start sticky top-24">
          <div className="px-3 py-2">
            <div className="h-1.5 rounded-full bg-equine-soft overflow-hidden">
              <div className="h-full bg-equine-lilac transition-all duration-500" style={{ width: `${percent}%` }} />
            </div>
          </div>
          <ul className="mt-2">
            {steps.map((s) => {
              const Ic = STEP_META[s.id]?.icon || Building2;
              const status = progress.steps?.[s.id] || "pending";
              const isCurrent = s.id === currentId;
              const isDone = status === "complete";
              const isSkipped = status === "skipped";
              return (
                <li key={s.id}>
                  <button
                    onClick={() => leave(() => setCurrent(s.id))}
                    disabled={navigating}
                    data-testid={`step-nav-${s.id}`}
                    className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg transition-all ${
                      isCurrent
                        ? "bg-equine-steel/30 border border-equine-steel/40 text-equine-ivory"
                        : "hover:bg-equine-soft text-equine-inkMuted"
                    }`}
                  >
                    <div className={`w-7 h-7 rounded-full flex items-center justify-center text-sm border ${
                      isDone     ? "bg-equine-sage/20 border-equine-sage text-equine-ink"
                      : isSkipped ? "bg-equine-soft border-equine-graphite text-equine-inkMuted"
                      : isCurrent ? "bg-equine-lilac text-equine-ink border-equine-lilac"
                                  : "bg-equine-soft border-equine-graphite/60 text-equine-inkMuted"
                    }`}>
                      {isDone ? <Check className="w-3.5 h-3.5" /> : <Ic className="w-3.5 h-3.5" />}
                    </div>
                    <span className="text-sm flex-1 text-left">{s.label}{holderOf(s.id) ? ` · ${holderOf(s.id)}` : ""}</span>
                    {!s.required && (
                      <span className={`text-sm tracking-[0.06em] uppercase ${isCurrent ? "text-equine-ink" : "text-equine-inkMuted"}`}>opt</span>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
          <div className="hairline mt-2 pt-3 px-3 pb-1 text-sm text-equine-inkMuted">
            Check each editor’s private recovery status before leaving.
          </div>
          <div
            data-testid="onboarding-reassurance"
            className="px-3 pb-3 pt-1 text-sm text-equine-inkMuted leading-relaxed"
          >
            Most barns revisit Inventory and Operations &amp; Sharing after their first operational week. Nothing here is required to begin running daily care.
          </div>
        </Card>

        {/* ───── Content ───── */}
        <div className="lg:col-span-3">
          <Card hover={false}>
            <div className="flex items-start gap-4 mb-6">
              <div className="w-12 h-12 rounded-2xl bg-equine-steel/25 border border-equine-steel/40 flex items-center justify-center">
                <Icon strokeWidth={1.4} className="text-equine-lilac" />
              </div>
              <div className="flex-1">
                <div className="label-eyebrow">Step {stepIndex + 1} of {steps.length}</div>
                <h2 className="font-display text-3xl text-equine-ivory mt-1">{current?.label}</h2>
              </div>
              <StatusPill tone={
                currentStatus === "complete" ? "success"
                : currentStatus === "skipped" ? "neutral"
                : "info"
              }>
                {currentStatusLabel}
              </StatusPill>
            </div>

            <div key={currentId}>{renderStep(currentId,
                        markEditing,
                        () => navigate("/"), config)}</div>

            <div className="mt-8 pt-6 hairline flex items-center justify-between">
              <button
                onClick={back}
                disabled={navigating || stepIndex === 0}
                data-testid="step-back"
                className="btn-secondary disabled:opacity-40 inline-flex items-center gap-2"
              >
                <ChevronLeft className="w-4 h-4" /> Back
              </button>
              <div className="flex items-center gap-2">
                {!current?.required && (
                  <button onClick={skip} disabled={navigating} data-testid="step-skip" className="btn-secondary">
                    Skip for now
                  </button>
                )}
                {currentId === "review" ? (
                  <button
                    onClick={launch}
                    disabled={navigating || !canFinalizeSetup}
                    data-testid="step-finish"
                    className="btn-primary disabled:opacity-40 disabled:cursor-not-allowed inline-flex items-center gap-2"
                  >
                    Launch barn <Rocket className="w-4 h-4" />
                  </button>
                ) : (
                  <button onClick={next} disabled={navigating} data-testid="step-next" className="btn-primary inline-flex items-center gap-2">
                    Continue <ChevronRight className="w-4 h-4" />
                  </button>
                )}
              </div>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
