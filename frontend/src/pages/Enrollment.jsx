import React from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  ArrowRight, Baby, Building2, HeartHandshake, HelpCircle, Hammer, Search, ShieldCheck, Sparkles,
  Stethoscope, UserRound, Users,
} from "lucide-react";
import { AccountShell } from "../components/AccountShell";
import { BUTTON_PRIMARY } from "../lib/siteButtons";
import { ENROLLMENT_PATHS, LEASEE_INVITE_RULE, LIMITED_INDIVIDUAL_OWNER_TRIAL } from "../lib/enrollmentPaths";

// FD-2026-09-09-30 — the public selector lists the founder's thirteen
// profile types in order (frontend/src/lib/enrollmentPaths.js mirrors
// backend/core/signup_profile_types.py). Riders over 18 and parents or
// guardians sign up here into the limited trial with their facility contact;
// staff without an invite keep the limited individual-owner fallback below.
const ICONS = {
  horse_owner: UserRound,
  horse_trainer: HeartHandshake,
  horse_trainer_lesson_program: Users,
  equine_facility_owner: Building2,
  equine_facility_manager: Building2,
  veterinarian_equine_health_professional: Stethoscope,
  farrier: Hammer,
  bodyworker: Sparkles,
  other_equine_service_provider: HelpCircle,
  rider_lesson_participant: UserRound,
  parent_guardian_of_rider: Baby,
  prospective_horse_owner: Search,
  other: HelpCircle,
};

export default function Enrollment() {
  const [params] = useSearchParams();
  const highlighted = params.get("path") || params.get("profile_type") || params.get("role");

  return (
    <AccountShell testId="enrollment-page" link={{ to: "/login", label: "Sign In", testId: "enrollment-signin" }}>
      <main className="w-full max-w-6xl mx-auto px-6 md:px-12 pb-20">
        <section className="pt-8 md:pt-14 pb-8">
          <div className="text-[15px] font-semibold mb-4">
            Join <span className="normal-case">EquineSync</span>
          </div>
          <h1 className="es-hero text-4xl md:text-5xl leading-[1.1] max-w-3xl">
            Choose the profile type that matches how you care for horses.
          </h1>
          <p className="mt-5 text-[17px] leading-relaxed max-w-2xl">
            Start with the type that fits you. EquineSync will guide the right account setup
            and workspace access from there.
          </p>
        </section>

        <section className="grid grid-cols-1 md:grid-cols-2 gap-4" aria-label="Enrollment paths" data-testid="profile-type-grid">
          {ENROLLMENT_PATHS.map((path, index) => {
            const Icon = ICONS[path.id] || UserRound;
            const selected = highlighted === path.id || highlighted === path.role;
            return (
              <Link
                key={path.id}
                to={path.signupPath}
                className={`group rounded-2xl border p-5 md:p-6 bg-equine-surface transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-charcoal ${
                  selected ? "border-equine-charcoal" : "border-equine-lilac/60 hover:border-equine-charcoal"
                }`}
                data-testid={`enrollment-path-${path.id}`}
                data-profile-type-order={index + 1}
              >
                <div className="flex items-start gap-4">
                  <div className="w-11 h-11 rounded-xl border border-equine-lilac bg-equine-lilacMist flex items-center justify-center flex-shrink-0">
                    <Icon className="w-5 h-5 text-equine-charcoal" strokeWidth={1.7} />
                  </div>
                  <div className="min-w-0">
                    <div className="font-display text-2xl text-equine-ink">
                      {path.label}
                    </div>
                    <div className="mt-1 text-[15px] text-equine-inkMuted">
                      {path.audience}
                    </div>
                  </div>
                </div>
                <p className="mt-5 text-[15px] text-equine-inkMuted leading-relaxed">{path.summary}</p>
                <div className="mt-5">
                  <div className="text-[15px] font-semibold text-equine-ink mb-2">
                    Setup Details
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {path.criticalData.map((item) => (
                      <span
                        key={item}
                        className="rounded-full border border-equine-lilac/60 bg-equine-black px-3 py-1 text-[15px] text-equine-inkMuted"
                      >
                        {item}
                      </span>
                    ))}
                  </div>
                </div>
                <div className="mt-6 flex items-center justify-between gap-3">
                  <span className="text-[15px] leading-relaxed text-equine-inkMuted max-w-md">
                    {path.availabilityNote}
                  </span>
                  <span className="inline-flex items-center gap-2 text-[15px] font-semibold text-equine-ink">
                    Continue <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" />
                  </span>
                </div>
              </Link>
            );
          })}
        </section>

        <section
          className="mt-6 rounded-2xl border border-equine-lilac/60 bg-equine-surface p-5 md:p-6"
          data-testid="assisted-trial-guidance"
        >
          <div className="flex items-start gap-4">
            <div className="w-11 h-11 rounded-xl border border-equine-lilac bg-equine-lilacMist flex items-center justify-center flex-shrink-0">
              <ShieldCheck className="w-5 h-5 text-equine-charcoal" strokeWidth={1.7} />
            </div>
            <div className="min-w-0 flex-1">
              <div className="font-display text-2xl text-equine-ink">
                Barn staff without an invite?
              </div>
              <p className="mt-2 text-[15px] text-equine-inkMuted leading-relaxed max-w-3xl">
                Staff accounts remain invitation-based; they normally come from a trainer, barn manager, or barn owner.
                Riders over 18 and parents or guardians have their own profile types above.
                Without an invite, staff can start a limited seven-day individual-owner trial by providing
                contact information for their boarding facility, trainer, or equine provider.
              </p>
              <div className="mt-4 flex flex-wrap items-center gap-3">
                <Link
                  to={LIMITED_INDIVIDUAL_OWNER_TRIAL.signupPath}
                  className={`${BUTTON_PRIMARY} px-5 py-2.5 text-[15px]`}
                  data-testid="limited-owner-trial-link"
                >
                  Start Limited Trial <ArrowRight className="w-4 h-4" />
                </Link>
                <span className="text-[15px] text-equine-inkMuted">
                  Limited access only; invite-based role access remains separate.
                </span>
              </div>
            </div>
          </div>
        </section>

        <section
          className="mt-4 rounded-2xl border border-equine-lilac/60 bg-equine-surface p-5 md:p-6"
          data-testid="leasee-invite-guidance"
        >
          <div className="text-[15px] font-semibold text-equine-ink mb-2">
            Leasee Access
          </div>
          <p className="text-[15px] text-equine-inkMuted leading-relaxed">
            {LEASEE_INVITE_RULE.summary} {LEASEE_INVITE_RULE.availabilityNote} Leasee access is not opened as a public enrollment path.
          </p>
        </section>
      </main>
    </AccountShell>
  );
}
