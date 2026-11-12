import React, { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { Logo } from "../components/Logo";
import { Check, ArrowRight } from "lucide-react";
import {
  BILLING_CYCLES, CYCLE_LABEL, CYCLE_SUFFIX, availableCycles, cycleSavingsPct, effectiveCycle, formatCents,
  planOffersCycle, priceCentsForCycle, sortPlans,
} from "../lib/subscriptionBilling";
import { api } from "../lib/api";
import LeadForm from "../components/LeadForm";
import { PUBLIC_CAPABILITY_MATRIX } from "../lib/businessWorkflow";
import { HERO_FEATURES } from "../lib/landingContent";
import { PhoneFrame } from "../components/landing/DeviceFrame";
import {
  HERO_CAPTURE, LandingDifferences, LandingFeatures, LandingFounderNote, LandingPrinciples, LandingShowcase,
} from "../components/landing/LandingSections";
import ownerJpg from "../assets/landing/owner.jpg";
import ownerWebp from "../assets/landing/owner.webp";
import barnJpg from "../assets/landing/barn.jpg";
import barnWebp from "../assets/landing/barn.webp";
import providerJpg from "../assets/landing/provider.jpg";
import providerWebp from "../assets/landing/provider.webp";
import trainerJpg from "../assets/landing/trainer.jpg";
import trainerWebp from "../assets/landing/trainer.webp";

const ROLE_CARDS = [
  {
    id: "horse_owner",
    label: "Individual Horse Owner",
    blurb: "Build a horse ledger and passport with care records, appointments, documents, reminders, and shared updates.",
    image: ownerJpg,
    imageWebp: ownerWebp,
  },
  {
    id: "barn_owner",
    label: "Barn Owner / Manager",
    blurb: "Run a facility workspace for horses, stalls, staff tasks, owner updates, billing, and records.",
    image: barnJpg,
    imageWebp: barnWebp,
  },
  {
    id: "service_provider",
    label: "Service Provider",
    blurb: "Create a reviewed profile for vet, farrier, bodywork, and care services with scoped client access.",
    image: providerJpg,
    imageWebp: providerWebp,
  },
  {
    id: "trainer",
    label: "Trainer",
    blurb: "Start with reviewed trainer intake, assigned-horse visibility, training notes, plans, and lesson workflows.",
    image: trainerJpg,
    imageWebp: trainerWebp,
  },
];

// Phase 15.G round-2 (Codex blocker #3): Landing's pricing band is now
// SOURCED EXCLUSIVELY from `/api/billing/plans-public`. We no longer carry
// any prices, plan names, or descriptions in static frontend code — if
// that catalog changes server-side, this page reflects it immediately.
// The only thing kept locally is *marketing bullet copy*, keyed by
// tier_code, since the public API intentionally does not carry it. If the
// API call fails the page shows a graceful "pricing temporarily
// unavailable" state with a Contact-Sales CTA — it does NOT show stale
// hard-coded prices.
const LANDING_BULLETS_BY_TIER = {
  free: [
    "Included with subscribed barns",
    "Approved updates, invoices, photos & documents",
    "Owner requests and barn messaging",
  ],
  individual_owner: [
    null,
    "Feed, supplement, vet & farrier records",
    "Training notes, calendar, emergency profile",
  ],
  service_provider_free: [
    "Granted horses, appointments and certificate uploads",
    "Visit invoices paid through EquineSync",
    "No charge: barns and owners share their horses with you",
  ],
  service_provider_premium: [
    null,   // the catalogue's price line (buildLandingLimitBullet)
    "Everything in invited access",
    "Client visit notes, documents, reporting and messaging",
    "Client invites, care reminders, recurring and branded invoices",
  ],
  private_owner_plus: [
    null,
    "Helper profile, document vault, QR stall cards",
    "Basic inventory and emergency mode",
  ],
  starter_barn: [
    null,
    "Feed, turnout, owner updates and billing",
    "Client owner portal accounts included",
  ],
  advanced_barn: [
    null,
    "Staff tasks, inventory, rehab and alerts",
    "Internal messaging and basic reports",
  ],
  elite_barn: [
    null,
    "Advanced reporting and permissions",
    "Contracts, signatures and branded portal",
  ],
  trainer_no_lesson: [
    null,
    "Training logs, plans and owner updates",
    "Ride calendar, documents and basic billing",
  ],
  trainer_lesson_15: [
    null,
    "Lesson scheduling, notes and packages",
    "Parent portal and lesson horse workload",
  ],
  trainer_lesson_50: [
    null,
    "Attendance, waivers and progress reports",
    "Lesson billing and revenue reports",
  ],
  enterprise: [
    "100+ horses and multi-location support",
    "Dedicated account manager and SSO options",
    "Custom onboarding, API access and migration",
  ],
  community_program: [
    "Nonprofit, education and rescue programs",
    "30-50% discount or custom quote",
    "Polished Community Program support",
  ],
};
const LANDING_POPULAR_BY_TIER = { advanced_barn: true };
const HIDDEN_LANDING_PRICING_TIERS = new Set([
  "starter",
  "professional",
]);

const CONTACT_SALES_MAILTO = "mailto:sales@equinesync.com?subject=EquineSync%20custom%20plan%20enquiry";
// FD-2026-09-09-30: role links open the first profile type that creates the role.
const LANDING_ROLE_SIGNUP_PATHS = {
  horse_owner: "/signup?profile_type=horse_owner&role=horse_owner",
  barn_owner: "/signup?profile_type=equine_facility_owner&role=barn_owner",
  service_provider: "/signup?profile_type=veterinarian_equine_health_professional&role=service_provider",
  trainer: "/signup?profile_type=horse_trainer&role=trainer",
};

const buildLandingLimitBullet = (plan) => {
  const limits = plan.feature_limits || {};
  const parts = [];
  // FF-45-R002: the Provider plan's first line is the catalogue's own prices,
  // for exactly the periods it offers (USD), never a static figure; invited
  // access keeps its own bullets.
  if (plan.tier_code === "service_provider_free") {
    return null;
  }
  if (plan.tier_code === "service_provider_premium") {
    const priced = BILLING_CYCLES.filter((c) => planOffersCycle(plan, c));
    return priced.length
      ? `${priced.map((c) => `${formatCents(priceCentsForCycle(plan, c))} ${CYCLE_SUFFIX[c]}`).join(" or ")} (USD)`
      : null;
  }
  if (limits.horses != null) {
    parts.push(`Up to ${limits.horses} horse${limits.horses === 1 ? "" : "s"}`);
  }
  if (plan.tier_code === "free") {
    parts.push("1 invited owner profile");
  } else if (plan.tier_code === "individual_owner") {
    parts.push("1 owner profile");
  } else if (plan.tier_code === "private_owner_plus") {
    parts.push("1 additional profile");
  } else if (limits.users != null) {
    parts.push(`${limits.users} user${limits.users === 1 ? "" : "s"}`);
  }
  return parts.length ? parts.join(" · ") : null;
};

const signupPathForTier = (tierCode) => {
  const encodedTier = encodeURIComponent(tierCode || "");
  if ((tierCode || "").startsWith("service_provider")) {
    return `${LANDING_ROLE_SIGNUP_PATHS.service_provider}&tier=${encodedTier}`;
  }
  if ((tierCode || "").startsWith("trainer")) {
    return `${LANDING_ROLE_SIGNUP_PATHS.trainer}&tier=${encodedTier}`;
  }
  if ((tierCode || "").includes("barn")) {
    return `${LANDING_ROLE_SIGNUP_PATHS.barn_owner}&tier=${encodedTier}`;
  }
  if (tierCode === "individual_owner" || tierCode === "private_owner_plus") {
    return `${LANDING_ROLE_SIGNUP_PATHS.horse_owner}&tier=${encodedTier}`;
  }
  return "/enroll";
};

export default function Landing() {
  const navigate = useNavigate();
  const { user, loading } = useAuth();
  const [billingCycle, setBillingCycle] = useState("monthly");
  // Phase 15.G round-2: track loading + error states. Static prices are
  // no longer used as a fallback — if the public catalog is unreachable
  // we show a graceful unavailable state with a Contact-Sales CTA.
  const [livePlans, setLivePlans] = useState(null);
  const [plansError, setPlansError] = useState(false);

  useEffect(() => {
    if (user && !loading) navigate("/dashboard", { replace: true });
  }, [user, loading, navigate]);

  // A link from another page can name a section (/#see-it-work). The router
  // changes the route without scrolling, so the section is found once the
  // page has rendered.
  useEffect(() => {
    const id = window.location.hash.slice(1);
    if (id) document.getElementById(id)?.scrollIntoView?.();
  }, []);

  // Fetch the unauthenticated public plan catalog.
  useEffect(() => {
    let cancelled = false;
    api.get("/billing/plans-public")
      .then((r) => {
        if (cancelled) return;
        const sorted = sortPlans(Array.isArray(r.data) ? r.data : []).filter(
          (plan) => !HIDDEN_LANDING_PRICING_TIERS.has(plan.tier_code)
        );
        if (sorted.length === 0) {
          setPlansError(true);
          setLivePlans([]);
          return;
        }
        setLivePlans(sorted);
        setPlansError(false);
      })
      .catch(() => {
        if (cancelled) return;
        setLivePlans([]);
        setPlansError(true);
      });
    return () => { cancelled = true; };
  }, []);

  const plansForCycle = useMemo(() => {
    // Source of truth: the public catalog. We do NOT fall back to static
    // prices — see plansError empty state below. The static map only
    // contributes marketing bullets keyed by tier_code; bullet 1 is
    // derived live from `feature_limits` when present.
    if (!livePlans) return [];
    return livePlans.map((p) => {
      const fallbackBullets = (LANDING_BULLETS_BY_TIER[p.tier_code] || []).slice();
      const baseBullets = fallbackBullets.slice();
      const limitsBullet = buildLandingLimitBullet(p);
      if (limitsBullet) baseBullets[0] = limitsBullet;
      // Drop any placeholder slots that didn't get filled.
      const bullets = baseBullets.filter(Boolean);
      return {
        ...p,
        description:
          p.tier_code === "private_owner_plus"
            ? "Includes everything in Individual Horse Owner, plus one additional profile and private-owner tools for multi-horse setups."
            : p.description,
        bullets,
        popular: !!LANDING_POPULAR_BY_TIER[p.tier_code],
      };
    });
  }, [livePlans]);

  // The toggle offers every cycle some plan prices (monthly, six-month on the
  // tiers Apple's price ceiling gave one, annual); a card whose plan does not
  // price the chosen cycle shows its monthly price (effectiveCycle).
  const toggleCycles = useMemo(() => {
    const cycles = availableCycles(livePlans || []);
    return cycles.length ? cycles : ["monthly", "annual"];
  }, [livePlans]);

  const goToEnrollment = (roleId) => {
    navigate(roleId ? LANDING_ROLE_SIGNUP_PATHS[roleId] || "/enroll" : "/enroll");
  };

  return (
    <div className="min-h-screen w-full bg-equine-navyDeep text-white font-sans" data-testid="landing-page">
      {/* Top nav */}
      {/* The header sits below the status bar or Dynamic Island in the native
          shell (viewport-fit=cover makes the inset real), and on a phone the
          brand is compact so the wordmark, tagline and the two actions never
          wrap (10 Oct 2026, seen on the first simulator run). */}
      <header
        className="px-5 md:px-12 py-4 md:py-6 flex items-center justify-between gap-3 max-w-7xl mx-auto"
        style={{ paddingTop: "max(1rem, env(safe-area-inset-top))" }}
      >
        <div className="md:hidden min-w-0">
          <span className="hidden min-[360px]:block">
            <Logo onNavy size={34} wordmarkSize={16} withTagline={false} />
          </span>
          <span className="min-[360px]:hidden">
            <Logo onNavy size={36} withText={false} />
          </span>
        </div>
        {/* Primary Logo (brand guide, Logo Usage System): horse mark, wordmark
            beneath it, tagline beneath that. Sizes sit in the guide's spacious
            band - wordmark 48-64px desktop, tagline 18-20px. The former
            taglineSize={9.5} is dropped: the guide forbids restoring the
            8.5-9.5px tagline, and the component clamped it to 14px anyway. */}
        <div className="hidden md:block">
          <Logo onNavy variant="stacked" size={192} wordmarkSize={48} taglineSize={18} />
        </div>
        <nav className="flex items-center gap-3.5 md:gap-6 shrink-0 pl-3 md:pl-0">
          <a
            href="#see-it-work"
            className="hidden lg:inline text-[13px] tracking-wide text-white/70 hover:text-white transition-colors"
            data-testid="nav-how-it-works"
          >
            How it works
          </a>
          <Link
            to="/our-story"
            className="hidden md:inline text-[13px] tracking-wide text-white/70 hover:text-white transition-colors"
            data-testid="nav-our-story"
          >
            Our story
          </Link>
          <a
            href="#pricing"
            className="hidden sm:inline text-[13px] tracking-wide text-white/70 hover:text-white transition-colors"
            data-testid="nav-pricing"
          >
            Pricing
          </a>
          <Link
            to="/login"
            className="text-[12.5px] md:text-[13px] tracking-wide text-white/70 hover:text-white transition-colors whitespace-nowrap"
            data-testid="nav-signin"
          >
            Sign in
          </Link>
          <button
            onClick={() => goToEnrollment()}
            className="bg-equine-lavenderSoft text-equine-navyDeep hover:bg-white transition-colors px-3.5 md:px-5 py-1.5 md:py-2 text-[12.5px] md:text-[13px] tracking-wide font-medium rounded-full whitespace-nowrap"
            data-testid="nav-join-cta"
          >
            Join EquineSync
          </button>
        </nav>
      </header>

      {/* Hero. Product-led: the words say what EquineSync is for, the phone
          shows it working, and the row beneath names what is inside. It sits
          on the brand's graphite-to-navy gradient rather than over a
          photograph, so the text needs no scrim and the product screen is the
          only image competing for attention. */}
      <section className="relative overflow-hidden bg-gradient-to-br from-equine-navyDeep via-equine-navyDeep to-equine-navy" data-testid="landing-hero">
        <div className="relative max-w-7xl mx-auto px-6 md:px-12 pt-12 pb-16 md:pt-16 md:pb-24">
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-10 items-center">
            <div className="lg:col-span-7">
              <div className="text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft font-medium mb-6">
                For owners, barns, trainers, vets and farriers
              </div>
              <h1 className="es-hero text-5xl md:text-6xl xl:text-7xl leading-[1.04] text-white">
                Everyone who cares for your horse,{" "}
                <em className="es-hero-accent">on the same page</em>.
              </h1>
              <p className="mt-7 text-lg md:text-xl text-white/75 leading-relaxed max-w-2xl">
                EquineSync puts the horse first. Owners, boarding barns, trainers, vets and farriers
                work from one shared record of what was planned, what was done and what changed,
                so nobody is left guessing. The horse ledger and horse passport keep that story
                whole when a horse moves barns or changes hands, and the app keeps working in a
                barn aisle with no signal.
              </p>
              <div className="mt-9 flex flex-wrap items-center gap-4">
                <button
                  onClick={() => goToEnrollment()}
                  className="group bg-white text-equine-navyDeep hover:bg-equine-lavenderSoft transition-all px-8 py-4 text-[14px] tracking-wide font-medium rounded-full inline-flex items-center gap-2"
                  data-testid="hero-join-cta"
                >
                  Join EquineSync
                  <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" />
                </button>
                <a
                  href="#see-it-work"
                  className="text-[14px] tracking-wide text-white hover:text-equine-lavenderSoft transition-colors px-6 py-4 rounded-full border border-white/25 hover:border-equine-lavenderSoft/60"
                  data-testid="hero-see-it-work"
                >
                  See it work
                </a>
                <Link
                  to="/login"
                  className="text-[14px] tracking-wide text-white/80 hover:text-white transition-colors px-2 py-4"
                  data-testid="hero-signin-link"
                >
                  Already a member? Sign in →
                </Link>
              </div>
            </div>
            <figure className="lg:col-span-5">
              <PhoneFrame
                {...HERO_CAPTURE}
                eager
                alt="The EquineSync owner portal on a phone, scrolling to today's updates from the barn about two horses, Juniper and Atlas."
              />
              <figcaption className="mt-4 text-center text-[12.5px] tracking-wide text-white/65">
                An owner's view of the day. Sample barn.
              </figcaption>
            </figure>
          </div>

          <div className="mt-14 md:mt-16 border-t border-white/10 pt-8" data-testid="landing-hero-features">
            <div className="text-[11px] tracking-[0.28em] uppercase text-white/65 font-medium mb-4">
              What is inside
            </div>
            <ul className="flex flex-wrap gap-2.5">
              {HERO_FEATURES.map((feature) => (
                <li
                  key={feature}
                  className="rounded-full border border-white/15 bg-white/[0.06] px-3.5 py-1.5 text-[13px] tracking-wide text-white/85"
                >
                  {feature}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>

      <LandingPrinciples />
      <LandingShowcase />
      <LandingFeatures />
      <LandingDifferences />
      <LandingFounderNote />

      {/* Public capability matrix */}
      <section className="border-b border-white/10 bg-equine-navyDeep text-white">
        <div className="max-w-7xl mx-auto px-6 md:px-12 py-20">
          <div className="max-w-3xl mb-10">
            <div className="text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft font-medium mb-4">
              What you can use today
            </div>
            <h2 className="es-hero text-4xl md:text-5xl text-white">
              Straight answers about what's ready now, and what still needs setting up.
            </h2>
            <p className="mt-5 text-[15px] md:text-base leading-relaxed text-white/65 max-w-2xl">
              We would rather tell you plainly what EquineSync does today than promise what it might do later. Here is where each part of the platform stands.
            </p>
          </div>

          <div className="overflow-hidden rounded-2xl border border-white/10 bg-white/[0.04]" data-testid="landing-capability-matrix">
            {PUBLIC_CAPABILITY_MATRIX.map(([name, status, note]) => (
              <div key={name} className="grid grid-cols-1 md:grid-cols-12 gap-3 border-b border-white/10 last:border-b-0 p-5">
                <div className="md:col-span-3 font-display text-xl text-white">{name}</div>
                <div className="md:col-span-2">
                  <span className="inline-flex rounded-full border border-equine-lavenderSoft/30 bg-equine-lavenderSoft/10 px-3 py-1 text-[11px] uppercase tracking-[0.18em] text-equine-lavenderSoft">
                    {status}
                  </span>
                </div>
                <div className="md:col-span-7 text-[13.5px] leading-relaxed text-white/65">{note}</div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Role bento grid */}
      <section className="max-w-7xl mx-auto px-6 md:px-12 py-24">
        <div className="mb-14 max-w-2xl">
          <div className="text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft font-medium mb-4">
            Join as
          </div>
          <h2 className="es-hero text-4xl md:text-5xl text-white">
            Four public paths. Invitation-only barn roles.
          </h2>
          <p className="mt-5 text-[15px] leading-relaxed text-white/65">
            Public signup supports owners, trainers, facility owners and managers, service providers,
            riders over 18, parents and guardians, and prospective owners.
            Staff accounts remain invitation-based.
          </p>
        </div>
        <div className="grid grid-cols-1 gap-5 md:gap-6">
          {ROLE_CARDS.map((card) => (
            <button
              key={card.id}
              onClick={() => goToEnrollment(card.id)}
              className="group relative overflow-hidden text-left bg-equine-navy/60 hover:bg-equine-navy border border-white/5 hover:border-equine-lavenderSoft/40 transition-all duration-500 rounded-2xl min-h-[300px] md:min-h-[340px] flex flex-col justify-center p-7 md:p-10"
              data-testid={`role-card-${card.id}`}
            >
              <picture className="contents">
                <source srcSet={card.imageWebp} type="image/webp" />
                <img
                  src={card.image}
                  alt=""
                  className="absolute inset-0 w-full h-full object-cover group-hover:scale-105 transition-transform duration-700"
                />
              </picture>
              {/* The card is a full-width band, so its scrim runs left to
                  right like the hero's: a dark bed under the caption, opening
                  on the right where these landscape photographs have room to
                  read. It only clears to transparent from `lg` up - below
                  that the caption spans most of the card and there is no open
                  side to give back. Measured over all four images at
                  375 / 768 / 1024 / 1440 / 1920, every label, caption and
                  call to action clears WCAG AA. */}
              <div className="absolute inset-0 bg-gradient-to-r from-equine-navyDeep/[0.94] via-equine-navyDeep/[0.88] lg:via-equine-navyDeep/[0.84] via-[62%] lg:via-[55%] to-equine-navyDeep/[0.88] lg:to-transparent" />
              {/* Square brand mark as a quiet texture behind the caption.
                  Decorative, so it is hidden from assistive technology and
                  takes no pointer events. */}
              <div className="pointer-events-none absolute bottom-5 right-5 opacity-10" aria-hidden="true">
                <Logo variant="icon" tone="dark" size={64} linkTo={null} />
              </div>
              <div className="relative">
                <div className="font-display text-2xl md:text-3xl text-white group-hover:text-equine-lavenderSoft transition-colors">
                  {card.label}
                </div>
                <div className="mt-3 text-[14px] text-white/65 leading-relaxed max-w-md xl:max-w-lg">{card.blurb}</div>
                <div className="mt-5 inline-flex items-center gap-1.5 text-[12px] tracking-wide text-white/80 group-hover:text-equine-lavenderSoft transition-colors">
                  Join as {card.label} <ArrowRight className="w-3.5 h-3.5" />
                </div>
              </div>
            </button>
          ))}
        </div>
      </section>

      {/* Pricing band */}
      <section id="pricing" className="border-t border-white/10 bg-equine-navy/30">
        <div className="max-w-7xl mx-auto px-6 md:px-12 py-24">
          <div className="mb-10 flex flex-wrap items-end justify-between gap-6">
            <div className="max-w-2xl">
              <div className="text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft font-medium mb-4">
                Membership
              </div>
              <h2 className="es-hero text-4xl md:text-5xl text-white">
                Pricing that respects your time.
              </h2>
              <p className="mt-4 text-white/65 text-[15px] leading-relaxed">
                Invited owners and service providers start at no charge; a provider sees the horses their barns and
                owners share. Your first paid subscription includes a
                <span className="text-equine-lavenderSoft font-medium"> 14-day free trial</span>; a provider who joined
                through an invite upgrades without one. Cancel anytime.
              </p>
            </div>
            {/* Monthly / Annual toggle */}
            <div
              className="inline-flex bg-white/5 border border-white/10 rounded-full p-0.5"
              data-testid="landing-cycle-toggle"
              role="tablist"
              aria-label="Billing cycle"
            >
              {toggleCycles.map((c) => (
                <button
                  key={c}
                  type="button"
                  onClick={() => setBillingCycle(c)}
                  data-testid={`landing-cycle-${c}`}
                  className={`px-4 py-2 text-[12px] tracking-wide uppercase rounded-full transition-colors ${
                    billingCycle === c
                      ? "bg-equine-lavenderSoft text-equine-navyDeep"
                      : "text-white/65 hover:text-white"
                  }`}
                >
                  {CYCLE_LABEL[c]}
                </button>
              ))}
            </div>
          </div>

          {/* Loading state (livePlans === null) → Skeleton */}
          {livePlans === null && (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6" data-testid="pricing-loading">
              {[0, 1, 2, 3].map((i) => (
                <div
                  key={i}
                  className="bg-equine-navy/40 border border-white/5 rounded-2xl p-8 min-h-[420px] animate-pulse"
                />
              ))}
            </div>
          )}

          {/* Error / empty catalog state — graceful unavailable; no static prices */}
          {plansError && livePlans !== null && plansForCycle.length === 0 && (
            <div
              className="bg-equine-navy/40 border border-equine-lavenderSoft/30 rounded-2xl p-10 text-center"
              data-testid="pricing-unavailable"
            >
              <div className="text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft/80 font-medium mb-3">
                Membership
              </div>
              <h3 className="font-display text-3xl text-white font-medium">
                Pricing is temporarily unavailable.
              </h3>
              <p className="mt-3 text-white/65 text-[14px] max-w-md mx-auto">
                We&apos;re refreshing the public catalog. Reach out and our team will walk
                you through the right plan in minutes.
              </p>
              <a
                href={CONTACT_SALES_MAILTO}
                className="mt-6 inline-flex items-center gap-2 bg-equine-lavenderSoft text-equine-navyDeep hover:bg-white transition-colors px-6 py-3 text-[13px] tracking-wide font-medium rounded-full"
                data-testid="pricing-contact-sales-cta"
              >
                Contact sales <ArrowRight className="w-3.5 h-3.5" />
              </a>
            </div>
          )}

          {/* Loaded catalog — render cards from the public endpoint only */}
          {plansForCycle.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6" data-testid="pricing-grid">
            {plansForCycle.map((tier) => {
              const popular = !!tier.popular;
              const contactSales = !!tier.contact_sales;
              const cardCycle = effectiveCycle(tier, billingCycle);
              const priceCents = priceCentsForCycle(tier, cardCycle);
              const isFree = priceCents === 0;
              const cycleLabel = CYCLE_SUFFIX[cardCycle];
              const savings = cycleSavingsPct(tier, cardCycle);

              return (
                <div
                  key={tier.tier_code}
                  className={`relative bg-equine-navy/60 border ${
                    popular ? "border-equine-lavenderSoft/50 shadow-[0_0_60px_-20px_rgba(199,182,217,0.4)]" : "border-white/5"
                  } rounded-2xl p-8 flex flex-col`}
                  data-testid={`pricing-card-${tier.tier_code}`}
                >
                  {popular && (
                    <span className="absolute top-5 right-5 text-[10px] tracking-[0.2em] uppercase text-equine-lavenderSoft bg-equine-lavenderSoft/10 border border-equine-lavenderSoft/30 px-2.5 py-1 rounded-full">
                      Most popular
                    </span>
                  )}
                  <div className="text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft/80 font-medium mb-3">
                    {tier.name}
                  </div>

                  {contactSales ? (
                    <div className="font-display text-4xl text-white font-medium">
                      Let&apos;s talk
                    </div>
                  ) : (
                    <div className="font-display text-5xl text-white font-medium">
                      {formatCents(priceCents)}
                      <span className="text-[14px] text-white/50 font-sans tracking-wide ml-2">{cycleLabel}</span>
                    </div>
                  )}

                  {cardCycle !== "monthly" && savings != null && (
                    <div
                      className="mt-2 text-[11px] tracking-[0.2em] uppercase text-equine-lavenderSoft"
                      data-testid={`pricing-savings-${tier.tier_code}`}
                    >
                      Save {savings}% vs. monthly
                    </div>
                  )}

                  <p className="mt-4 text-[13.5px] text-white/65 leading-relaxed">{tier.description}</p>

                  <ul className="mt-6 space-y-2.5 text-[13px] text-white/70 flex-1">
                    {(tier.bullets || []).map((b) => (
                      <li key={b} className="flex items-start gap-2">
                        <Check className="w-3.5 h-3.5 mt-0.5 text-equine-lavenderSoft flex-shrink-0" />
                        <span>{b}</span>
                      </li>
                    ))}
                  </ul>

                  {contactSales ? (
                    <a
                      href={CONTACT_SALES_MAILTO}
                      className="mt-8 w-full text-center bg-white/5 text-white hover:bg-white/10 border border-white/10 transition-colors py-3 text-[13px] tracking-wide font-medium rounded-full inline-flex items-center justify-center gap-1.5"
                      data-testid={`pricing-cta-${tier.tier_code}`}
                    >
                      Contact sales <ArrowRight className="w-3.5 h-3.5" />
                    </a>
                  ) : (
                    <button
                      onClick={() => navigate(signupPathForTier(tier.tier_code))}
                      className={`mt-8 w-full ${
                        popular
                          ? "bg-equine-lavenderSoft text-equine-navyDeep hover:bg-white"
                          : "bg-white/5 text-white hover:bg-white/10 border border-white/10"
                      } transition-colors py-3 text-[13px] tracking-wide font-medium rounded-full`}
                      data-testid={`pricing-cta-${tier.tier_code}`}
                    >
                      {tier.tier_code === "service_provider_free"
                        ? "Start with invited access"
                        : isFree ? "Start free" : `Start ${tier.name}`}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
          )}
        </div>
      </section>

      <LeadForm />

      {/* Footer */}
      <footer className="border-t border-white/10 py-10 px-6 md:px-12">
        {/* Primary Logo closes the page the way the header opens it. Unlinked:
            the header already carries the home link, and this is a sign-off. */}
        <div className="max-w-7xl mx-auto mb-8 flex justify-center">
          <Logo onNavy variant="stacked" align="center" size={120} wordmarkSize={30} taglineSize={15} linkTo={null} />
        </div>
        <div className="max-w-7xl mx-auto flex flex-col md:flex-row items-center justify-between gap-4 text-[12px] tracking-wide text-white/65">
          <div>© EquineSync · Built by horse owners and equestrians for the people and facilities who care for horses</div>
          <div className="flex gap-6">
            <Link to="/our-story" className="hover:text-white transition-colors" data-testid="footer-our-story">Our story</Link>
            <Link to="/login" className="hover:text-white transition-colors" data-testid="footer-signin">Sign in</Link>
            <button onClick={() => goToEnrollment()} className="hover:text-white transition-colors" data-testid="footer-join">Join</button>
          </div>
        </div>
      </footer>
    </div>
  );
}
