import React from "react";
import { Link } from "react-router-dom";
import { Card } from "../Primitives";
import { Sparkles, ChevronRight, Check, Circle } from "lucide-react";
import { STEP_META } from "../../lib/onboardingMeta";
import { SETUP_ROUTE } from "../../lib/roleLanding";

/**
 * SetupConciergeCard — surfaces incomplete onboarding on the dashboard.
 * Renders only when an admin/manager has progress < 100%. Each tile deep-links
 * back into the facility setup route to resume the wizard at the right step.
 */
const SetupConciergeCard = ({ progress, steps }) => {
  if (!progress || progress.completed || (progress.percent ?? 0) >= 100) return null;
  if (!steps?.length) return null;
  // FF-02-R006 (IDENTITY_FEATURES=onboarding_gates): when the server names the step to resume, each step is a gate of
  // its own: no share of a total is shown, Resume opens that step, and each step opens itself.
  const gates = Object.prototype.hasOwnProperty.call(progress, "resume_step");
  const stepLink = (id) => (gates && id ? `${SETUP_ROUTE}?step=${encodeURIComponent(id)}` : SETUP_ROUTE);

  return (
    <Card elevated hover={false} className="mb-10 animate-fade-in" data-testid="setup-checklist-card">
      <div className="flex items-start gap-4 mb-5">
        <div className="w-12 h-12 rounded-2xl bg-gradient-to-br from-equine-lilac to-equine-lilac flex items-center justify-center flex-shrink-0 shadow-lg">
          <Sparkles strokeWidth={1.4} className="text-equine-black" />
        </div>
        <div className="flex-1 min-w-0">
          {/* FF-05-R011: self-service setup; no staffed service or first-week deliverables are promised. */}
          <div className="label-eyebrow">Guided Setup</div>
          <div className="flex items-end justify-between gap-4 flex-wrap">
            <h3 className="font-display text-3xl text-equine-ink mt-1">
              Finish Setting Up Your Barn
            </h3>
            <Link
              to={stepLink(progress.resume_step)}
              data-testid="resume-setup"
              className="btn-primary !py-2 !px-4 text-sm inline-flex items-center gap-2 whitespace-nowrap"
            >
              Resume <ChevronRight className="w-4 h-4" />
            </Link>
          </div>
          {!gates && <div className="mt-3 flex items-center gap-4" data-testid="setup-progress-bar">
            <div className="flex-1 h-1.5 bg-equine-soft rounded-full overflow-hidden max-w-md">
              <div
                className="h-full bg-gradient-to-r from-equine-lilac to-equine-lavender transition-all duration-500"
                style={{ width: `${progress.percent}%` }}
              />
            </div>
            <span className="text-equine-inkMuted text-sm">
              {progress.percent}% complete
            </span>
          </div>}
          <p className="mt-2 text-equine-inkMuted text-sm" data-testid="setup-self-service-note">
            You set this up yourself, at your own pace. For help, <Link to="/support" className="underline underline-offset-4">contact support</Link>.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2">
        {steps.map((s) => {
          const status = progress.steps?.[s.id] || "pending";
          const Ic = STEP_META[s.id]?.icon || Circle;
          const isDone = status === "complete";
          const isSkipped = status === "skipped";
          const isInProgress = status === "in_progress";
          const tone = isDone ? "border-equine-sage/40 bg-equine-sage/10"
            : isInProgress ? "border-equine-lilac/40 bg-equine-lilac/10"
            : isSkipped ? "border-equine-graphite/40 bg-equine-soft"
            : "border-equine-graphite/30 bg-equine-soft/60";
          return (
            <Link
              to={stepLink(s.id)}
              key={s.id}
              data-testid={`checklist-${s.id}`}
              className={`px-3 py-2.5 rounded-xl border transition-all duration-200 hover:border-equine-lilac hover:bg-equine-surface flex items-center gap-2.5 tap-44 ${tone}`}
            >
              {isDone
                ? <Check strokeWidth={2} className="w-4 h-4 text-equine-sage flex-shrink-0" />
                : isSkipped
                  ? <Circle strokeWidth={1.5} className="w-4 h-4 text-equine-inkMuted flex-shrink-0" />
                  : <Ic strokeWidth={1.5} className={`w-4 h-4 flex-shrink-0 ${isInProgress ? "text-equine-lavender" : "text-equine-inkMuted"}`} />
              }
              <div className="min-w-0 flex-1">
                <div className="text-sm leading-snug text-equine-ink break-words">
                  {STEP_META[s.id]?.label || s.label}
                </div>
                <div className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted">
                  {status.replace("_", " ")}
                </div>
              </div>
            </Link>
          );
        })}
      </div>

      {/* Reassuring, non-pressuring guidance. Avoid checklist guilt. */}
      <div
        data-testid="setup-guidance"
        className="mt-5 pt-4 border-t border-equine-hairline/60 text-sm text-equine-inkMuted leading-relaxed"
      >
        Many barns begin with <span className="text-equine-ink">Horses</span> and{" "}
        <span className="text-equine-ink">Feed Templates</span>, then expand from there.
        You can complete the remaining steps any time from Settings — nothing is locked or required to start operations.
      </div>
    </Card>
  );
};

export default SetupConciergeCard;
