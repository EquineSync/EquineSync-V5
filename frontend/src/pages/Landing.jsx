import React, { useEffect, useLayoutEffect, useMemo, useState } from "react";
import { Link, Navigate, NavLink, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { Logo } from "../components/Logo";
import { Check, ArrowRight } from "lucide-react";
import HeroLogo from "../components/landing/HeroLogo";
import {
  BILLING_CYCLES, CYCLE_LABEL, CYCLE_SUFFIX, availableCycles, cycleSavingsPct, effectiveCycle, formatCents,
  planOffersCycle, priceCentsForCycle, sortPlans,
} from "../lib/subscriptionBilling";
import { api } from "../lib/api";
import LeadForm from "../components/LeadForm";
import { PUBLIC_CAPABILITY_MATRIX } from "../lib/businessWorkflow";
import { FOUNDER_STORY, HERO_FEATURES, SIGN_IN_PANEL } from "../lib/landingContent";
import { PhoneFrame } from "../components/landing/DeviceFrame";
import {
  EYEBROW, HERO_CAPTURE, LandingDifferences, LandingPrinciples, LandingShowcase,
} from "../components/landing/LandingSections";
import { RoleSwitcher } from "../components/landing/RoleShowcase";
import ownerJpg from "../assets/landing/owner.jpg";
import ownerWebp from "../assets/landing/owner.webp";
import barnJpg from "../assets/landing/barn.jpg";
import barnWebp from "../assets/landing/barn.webp";
import providerJpg from "../assets/landing/provider.jpg";
import providerWebp from "../assets/landing/provider.webp";
import trainerJpg from "../assets/landing/trainer.jpg";
import trainerWebp from "../assets/landing/trainer.webp";
import storyRibbonsJpg from "../assets/story/zoe-valencia-ribbons.jpg";
import storyRibbonsWebp from "../assets/story/zoe-valencia-ribbons.webp";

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
    blurb: "Run your barn in one place: horses, stalls, staff tasks, owner updates, billing and records.",
    image: barnJpg,
    imageWebp: barnWebp,
  },
  {
    id: "service_provider",
    label: "Vet, Farrier or Other Provider",
    blurb: "A profile for vet, farrier, bodywork and other care services, with access only to the horses you are granted.",
    image: providerJpg,
    imageWebp: providerWebp,
  },
  {
    id: "trainer",
    label: "Trainer",
    blurb: "See the horses you train, keep training notes and plans, and run your lessons.",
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
    "Onboarding support for community programs",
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
  // A plan that adds no horses of its own (the invited owner portal
  // carries a limit of 0) says nothing here rather than "Up to 0 horses".
  if (limits.horses > 0) {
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

// Lilac air (founder, 14 Dec 2026): the public site is light and lilac-led,
// with no navy blocks; "the brand should give off a feeling of relief". Text
// on lavender is charcoal only. Every link opens its own page rather than
// scrolling this one ("it feels cheap when a click leads to the page
// scrolling down a few notches"), so the header and footer link to routes.
const SITE_NAV = [
  { to: "/how-it-works", label: "How it works", testId: "nav-how-it-works" },
  { to: "/our-story", label: "Our story", testId: "nav-our-story" },
  { to: "/pricing", label: "Pricing", testId: "nav-pricing" },
];

const BUTTON_PRIMARY =
  "group inline-flex items-center justify-center gap-2 rounded-full bg-equine-lilac text-equine-charcoal hover:bg-equine-lavender transition-colors font-semibold";
const BUTTON_OUTLINE =
  "inline-flex items-center justify-center gap-2 rounded-full border-[1.5px] border-equine-charcoal text-equine-charcoal hover:bg-equine-lilacMist transition-colors font-semibold";

const navLinkClass = ({ isActive }) =>
  `text-[15px] md:text-base text-equine-charcoal hover:underline underline-offset-[6px] decoration-2 ${isActive ? "underline" : ""}`;

export function SiteHeader() {
  return (
    <header className="bg-equine-lavender" style={{ paddingTop: "env(safe-area-inset-top)" }} data-testid="site-header">
      <div className="px-5 md:px-12 py-3 md:py-5 flex items-center justify-between gap-3 max-w-7xl mx-auto">
        <div className="md:hidden min-w-0">
          <span className="hidden min-[360px]:block">
            <Logo size={34} wordmarkSize={24} withTagline={false} />
          </span>
          <span className="min-[360px]:hidden">
            <Logo size={36} withText={false} />
          </span>
        </div>
        {/* Horizontal lockup (website review, 14 Dec 2026): the stacked
            logo at 192px dwarfed the menu beside it. */}
        <div className="hidden md:block [&_.es-tagline]:whitespace-nowrap">
          <Logo size={60} wordmarkSize={30} taglineSize={15} />
        </div>
        <nav className="flex items-center gap-4 md:gap-7 shrink-0 pl-3 md:pl-0" aria-label="Main">
          {SITE_NAV.map((item) => (
            <NavLink key={item.to} to={item.to} className={(state) => `hidden md:inline ${navLinkClass(state)}`} data-testid={item.testId}>
              {item.label}
            </NavLink>
          ))}
          <Link to="/login" className="hidden md:inline text-base text-equine-charcoal hover:underline underline-offset-[6px] decoration-2 whitespace-nowrap" data-testid="nav-signin">
            Sign in
          </Link>
          <Link to="/join" className={`${BUTTON_PRIMARY} px-4 md:px-5 py-2 md:py-2.5 text-[14px] md:text-[15px] whitespace-nowrap`} data-testid="nav-join-cta">
            Join EquineSync
          </Link>
        </nav>
      </div>
      {/* On a phone the page links and Sign in sit on their own row, so none
          is hidden and the logo keeps its room beside the Join button. */}
      <nav className="md:hidden flex flex-wrap justify-center gap-x-5 gap-y-2 px-5 pb-3" aria-label="Pages">
        {SITE_NAV.map((item) => (
          <NavLink key={item.to} to={item.to} className={navLinkClass}>
            {item.label}
          </NavLink>
        ))}
        <Link to="/login" className="text-[15px] text-equine-charcoal hover:underline underline-offset-[6px] decoration-2" data-testid="nav-signin-mobile">
          Sign in
        </Link>
      </nav>
    </header>
  );
}

export function SiteFooter() {
  return (
    <footer className="bg-equine-lavender text-equine-charcoal py-12 px-6 md:px-12" data-testid="site-footer">
      <div className="max-w-7xl mx-auto grid grid-cols-1 md:grid-cols-2 gap-8 items-end">
        <Logo variant="stacked" size={110} wordmarkSize={28} taglineSize={15} linkTo={null} />
        <nav className="flex flex-wrap gap-x-6 gap-y-3 md:justify-end text-[15px]" aria-label="Footer">
          {SITE_NAV.map((item) => (
            <Link key={item.to} to={item.to} className="hover:underline underline-offset-4">{item.label}</Link>
          ))}
          <Link to="/join" className="hover:underline underline-offset-4" data-testid="footer-join">Join</Link>
          <Link to="/login" className="hover:underline underline-offset-4" data-testid="footer-signin">Sign in</Link>
          <Link to="/terms" className="hover:underline underline-offset-4">Terms</Link>
          <Link to="/privacy" className="hover:underline underline-offset-4">Privacy</Link>
        </nav>
      </div>
      <div className="max-w-7xl mx-auto mt-8 pt-5 border-t border-equine-charcoal/15 text-sm">
        © EquineSync · Built by horse owners and equestrians for the people and facilities who care for horses
      </div>
    </footer>
  );
}

// The frame every public page shares. Each page opens at its top, as a new
// page does, and names itself in the browser tab.
export function MarketingShell({ title, testId, children }) {
  useLayoutEffect(() => {
    window.scrollTo?.(0, 0);
  }, [title]);
  useEffect(() => {
    if (!title) return undefined;
    const previous = document.title;
    document.title = `${title} | EquineSync`;
    return () => { document.title = previous; };
  }, [title]);
  return (
    <div className="es-light min-h-screen w-full bg-equine-frost text-equine-ink font-sans" data-testid={testId}>
      <SiteHeader />
      <main>{children}</main>
      <SiteFooter />
    </div>
  );
}

// The opening band of a page other than the home page.
export function PageIntro({ eyebrow, title, children, testId }) {
  return (
    <section className="bg-gradient-to-b from-equine-lavender via-equine-lilacMist to-equine-frost" data-testid={testId}>
      <div className="max-w-7xl mx-auto px-6 md:px-12 pt-12 md:pt-16 pb-12 md:pb-16">
        <div className="text-sm tracking-[0.04em] text-equine-charcoal font-semibold mb-5">{eyebrow}</div>
        <h1 className="es-hero text-4xl md:text-6xl leading-[1.05] text-equine-charcoal max-w-4xl">{title}</h1>
        {children && <div className="mt-6 text-lg md:text-xl leading-relaxed text-equine-charcoal max-w-2xl">{children}</div>}
      </div>
    </section>
  );
}

// The home page's way into the founder's story: a photograph, the opening of
// the story, and a link to the whole of it on its own page.
export function StoryTeaser() {
  return (
    <section className="bg-equine-lavender text-equine-charcoal" data-testid="landing-story-teaser">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24 grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-14 items-center">
        <figure className="lg:col-span-5 m-0">
          <picture className="contents">
            <source srcSet={storyRibbonsWebp} type="image/webp" />
            <img src={storyRibbonsJpg} alt="Zoe beside Valencia, who wears two blue first-place ribbons" loading="lazy" decoding="async" className="w-full aspect-[4/3] object-cover rounded-2xl" />
          </picture>
          <figcaption className="mt-3 text-sm">Zoe and Valencia with their first-place ribbons.</figcaption>
        </figure>
        <div className="lg:col-span-7">
          <div className="text-sm tracking-[0.04em] font-semibold mb-4">{FOUNDER_STORY.eyebrow}</div>
          <h2 className="es-hero text-4xl md:text-5xl">{FOUNDER_STORY.title}</h2>
          <p className="mt-6 text-lg leading-relaxed max-w-2xl">{FOUNDER_STORY.paragraphs[0]}</p>
          <Link to="/our-story" className={`${BUTTON_OUTLINE} mt-8 px-6 py-3 text-[15px]`} data-testid="story-teaser-link">
            Read the full story <ArrowRight className="w-4 h-4" aria-hidden="true" />
          </Link>
        </div>
      </div>
    </section>
  );
}

export function CapabilityMatrix() {
  return (
    <section className="bg-white text-equine-ink">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20">
        <div className="max-w-3xl mb-10">
          <div className={EYEBROW}>
            Getting started
          </div>
          <h2 className="es-hero text-4xl md:text-5xl text-equine-ink">
            What's there the moment you sign in, and what needs your setup first.
          </h2>
          <p className="mt-5 text-[15px] md:text-base leading-relaxed text-equine-inkMuted max-w-2xl">
            Some of it simply needs your horses, your people or your payment provider before it can do its job.
          </p>
        </div>

        <div className="overflow-hidden rounded-2xl border border-equine-hairline bg-white" data-testid="landing-capability-matrix">
          {PUBLIC_CAPABILITY_MATRIX.map(([name, status, note]) => (
            <div key={name} className="grid grid-cols-1 md:grid-cols-12 gap-3 border-b border-equine-hairline last:border-b-0 p-5">
              <div className="md:col-span-3 font-display text-xl text-equine-ink">{name}</div>
              <div className="md:col-span-2">
                <span className={`inline-flex rounded-full px-3 py-1 text-[13px] font-semibold ${status === "Ready to use" ? "bg-equine-iceMist text-equine-deepIce" : "bg-equine-lilacMist text-equine-charcoal"}`}>
                  {status}
                </span>
              </div>
              <div className="md:col-span-7 text-base leading-relaxed text-equine-inkMuted">{note}</div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

export function JoinSection({ showHeading = true }) {
  const navigate = useNavigate();
  const goToEnrollment = (roleId) => {
    navigate(roleId ? LANDING_ROLE_SIGNUP_PATHS[roleId] || "/enroll" : "/enroll");
  };
  return (
    <section className="bg-equine-lilacMist text-equine-charcoal" data-testid="landing-join">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
        <div className={showHeading ? "mb-12 max-w-2xl" : "mb-10 max-w-2xl"}>
          {showHeading && (
            <>
              <div className="text-sm tracking-[0.04em] text-equine-deepIce font-semibold mb-4">
                Join as
              </div>
              <h2 className="es-hero text-4xl md:text-5xl text-equine-charcoal">
                Public sign-up for every role. Barn staff join by invitation.
              </h2>
            </>
          )}
          <p className="mt-5 text-base leading-relaxed text-equine-charcoal">
            Public signup supports owners, trainers, facility owners and managers, service providers,
            riders over 18, parents and guardians, and prospective owners.
            Staff accounts remain invitation-based.
          </p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
          {ROLE_CARDS.map((card) => (
            <button
              key={card.id}
              onClick={() => goToEnrollment(card.id)}
              className="group text-left bg-white rounded-2xl overflow-hidden border border-equine-hairline hover:shadow-[0_18px_40px_-24px_rgba(60,50,90,0.45)] hover:-translate-y-0.5 motion-reduce:hover:translate-y-0 transition-all flex flex-col"
              data-testid={`role-card-${card.id}`}
            >
              <picture className="contents">
                <source srcSet={card.imageWebp} type="image/webp" />
                <img src={card.image} alt="" loading="lazy" decoding="async" className="w-full h-40 object-cover" />
              </picture>
              <div className="p-6 flex flex-col gap-3 flex-1">
                <div className="font-display text-2xl leading-snug">{card.label}</div>
                <div className="text-[15px] leading-relaxed">{card.blurb}</div>
                <div className="mt-auto pt-2 inline-flex items-center gap-1.5 text-[15px] font-semibold">
                  Join as {card.label} <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
                </div>
              </div>
            </button>
          ))}
        </div>
        <p className="mt-8 text-base">
          A rider, a parent or guardian, a bodyworker, a prospective owner or something else?{" "}
          <button type="button" onClick={() => goToEnrollment()} className="font-semibold underline underline-offset-4" data-testid="join-every-way">
            See every way to join
          </button>
        </p>
      </div>
    </section>
  );
}

const MEMBERSHIP_NOTE = (
  <>
    Invited owners and service providers start at no charge; a provider sees the horses their barns and
    owners share. Your first paid subscription includes a
    <span className="font-semibold"> 14-day free trial</span>; a provider who joined
    through an invite upgrades without one. Cancel anytime.
  </>
);

export function PricingSection({ showHeading = true }) {
  const navigate = useNavigate();
  const [billingCycle, setBillingCycle] = useState("monthly");
  // Phase 15.G round-2: track loading + error states. Static prices are
  // no longer used as a fallback — if the public catalog is unreachable
  // we show a graceful unavailable state with a Contact-Sales CTA.
  const [livePlans, setLivePlans] = useState(null);
  const [plansError, setPlansError] = useState(false);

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

  return (
    <section id="pricing" className="bg-equine-frost text-equine-ink">
      <div className={`max-w-7xl mx-auto px-6 md:px-12 ${showHeading ? "py-24" : "pt-4 pb-24"}`}>
        <div className="mb-10 flex flex-wrap items-end justify-between gap-6">
          {showHeading ? (
            <div className="max-w-2xl">
              <div className={EYEBROW}>
                Membership
              </div>
              <h2 className="es-hero text-4xl md:text-5xl text-equine-ink">
                Pricing that respects your time.
              </h2>
              <p className="mt-4 text-equine-inkMuted text-[15px] leading-relaxed">{MEMBERSHIP_NOTE}</p>
            </div>
          ) : <div />}
          {/* Monthly / Annual toggle */}
          <div
            className="inline-flex bg-white border border-equine-field rounded-full p-0.5"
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
                className={`px-4 py-2 text-sm font-medium rounded-full transition-colors ${
                  billingCycle === c
                    ? "bg-equine-charcoal text-white"
                    : "text-equine-ink hover:bg-equine-lilacMist"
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
                className="bg-white border border-equine-hairline rounded-2xl p-8 min-h-[420px] animate-pulse motion-reduce:animate-none"
              />
            ))}
          </div>
        )}

        {/* Error / empty catalog state — graceful unavailable; no static prices */}
        {plansError && livePlans !== null && plansForCycle.length === 0 && (
          <div
            className="bg-white border-2 border-equine-lilac rounded-2xl p-10 text-center"
            data-testid="pricing-unavailable"
          >
            <div className="text-sm tracking-[0.04em] text-equine-deepIce font-semibold mb-3">
              Membership
            </div>
            <h3 className="font-display text-3xl text-equine-ink font-medium">
              Pricing is temporarily unavailable.
            </h3>
            <p className="mt-3 text-equine-inkMuted text-[15px] max-w-md mx-auto">
              We&apos;re refreshing the public catalog. Reach out and our team will walk
              you through the right plan in minutes.
            </p>
            <a
              href={CONTACT_SALES_MAILTO}
              className={`${BUTTON_PRIMARY} mt-6 px-6 py-3 text-[15px]`}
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
                className={`relative bg-white ${
                  popular ? "border-2 border-equine-lilac shadow-[0_18px_40px_-24px_rgba(60,50,90,0.45)]" : "border border-equine-hairline"
                } rounded-2xl p-8 flex flex-col`}
                data-testid={`pricing-card-${tier.tier_code}`}
              >
                {popular && (
                  <span className="absolute top-5 right-5 text-[13px] font-semibold text-equine-charcoal bg-equine-lilacMist px-2.5 py-1 rounded-full">
                    Most popular
                  </span>
                )}
                <div className="text-sm tracking-[0.04em] text-equine-deepIce font-semibold mb-3">
                  {tier.name}
                </div>

                {contactSales ? (
                  <div className="font-display text-4xl text-equine-ink font-medium">
                    Let&apos;s talk
                  </div>
                ) : (
                  <div className="font-display text-5xl text-equine-ink font-medium">
                    {formatCents(priceCents)}
                    <span className="text-[14px] text-equine-inkMuted font-sans tracking-wide ml-2">{cycleLabel}</span>
                  </div>
                )}

                {cardCycle !== "monthly" && savings != null && (
                  <div
                    className="mt-2 text-[13px] font-semibold text-equine-deepIce"
                    data-testid={`pricing-savings-${tier.tier_code}`}
                  >
                    Save {savings}% vs. monthly
                  </div>
                )}

                <p className="mt-4 text-base text-equine-inkMuted leading-relaxed">{tier.description}</p>

                <ul className="mt-6 space-y-2.5 text-[15px] text-equine-ink flex-1">
                  {(tier.bullets || []).map((b) => (
                    <li key={b} className="flex items-start gap-2">
                      <Check className="w-3.5 h-3.5 mt-1 text-equine-deepIce flex-shrink-0" />
                      <span>{b}</span>
                    </li>
                  ))}
                </ul>

                {contactSales ? (
                  <a
                    href={CONTACT_SALES_MAILTO}
                    className={`${BUTTON_OUTLINE} mt-8 w-full py-3 text-[15px]`}
                    data-testid={`pricing-cta-${tier.tier_code}`}
                  >
                    Contact sales <ArrowRight className="w-3.5 h-3.5" />
                  </a>
                ) : (
                  <button
                    onClick={() => navigate(signupPathForTier(tier.tier_code))}
                    className={`mt-8 w-full ${popular ? BUTTON_PRIMARY : BUTTON_OUTLINE} py-3 text-[15px]`}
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
  );
}

export { MEMBERSHIP_NOTE };

function PricingTeaser() {
  return (
    <section className="bg-white text-equine-ink" data-testid="landing-pricing-teaser">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-16 flex flex-wrap items-center justify-between gap-6">
        <div className="max-w-2xl">
          <div className={EYEBROW}>Pricing</div>
          <h2 className="es-hero text-3xl md:text-4xl text-equine-ink">Plans for owners, barns, trainers, providers and programs.</h2>
        </div>
        <Link to="/pricing" className={`${BUTTON_OUTLINE} px-6 py-3 text-[15px]`} data-testid="pricing-teaser-link">
          See pricing <ArrowRight className="w-4 h-4" aria-hidden="true" />
        </Link>
      </div>
    </section>
  );
}

// Older links named a section of this page (/#pricing, /#see-it-work). Each
// of those now has a page of its own, so such a link is sent there.
const LEGACY_SECTIONS = {
  pricing: "/pricing",
  "see-it-work": "/how-it-works",
  features: "/how-it-works",
  "for-your-role": "/how-it-works",
};

export default function Landing() {
  const navigate = useNavigate();
  const { user, loading } = useAuth();

  useEffect(() => {
    if (user && !loading) navigate("/dashboard", { replace: true });
  }, [user, loading, navigate]);

  // Rendered, not called from an effect: the router ignores a navigate()
  // made while the page is first rendering.
  const legacyTarget = LEGACY_SECTIONS[window.location.hash.slice(1)];
  if (legacyTarget) return <Navigate to={legacyTarget} replace />;

  return (
    <MarketingShell testId="landing-page">
      {/* Hero. The logo is the opening moment: centred, large, with light
          running along its sync lines. The promise and the way in sit under
          it; the product follows, words beside a phone that shows it working.
          A lavender fade, so the page starts light. */}
      <section className="relative overflow-hidden bg-gradient-to-b from-equine-lavender via-equine-lilacMist to-equine-frost" data-testid="landing-hero">
        <div className="relative max-w-7xl mx-auto px-6 md:px-12 pt-8 pb-16 md:pt-10 md:pb-24">
          <div className="max-w-4xl mx-auto text-center">
            <HeroLogo />
            <h1 className="es-hero mt-9 text-4xl md:text-5xl leading-[1.08] text-equine-charcoal">
              Everyone who cares for your horse,{" "}
              <span className="inline-block"><em className="es-hero-accent">on the same page</em>.</span>
            </h1>
            <div className="mt-8 flex flex-wrap items-center justify-center gap-4">
              <Link to="/join" className={`${BUTTON_PRIMARY} px-8 py-4 text-[16px]`} data-testid="hero-join-cta">
                Join EquineSync
                <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" />
              </Link>
              <Link to="/how-it-works" className={`${BUTTON_OUTLINE} px-6 py-4 text-[16px]`} data-testid="hero-see-it-work">
                See it work
              </Link>
              <Link
                to="/login"
                className="text-[15px] text-equine-charcoal hover:underline underline-offset-4 px-2 py-4"
                data-testid="hero-signin-link"
              >
                Already a member? Sign in →
              </Link>
            </div>
          </div>

          <div className="mt-16 md:mt-20 grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-10 items-center">
            <div className="lg:col-span-7">
              <div className="text-sm tracking-[0.04em] text-equine-charcoal font-semibold">
                {SIGN_IN_PANEL.eyebrow}
              </div>
              <p className="mt-3 font-display italic text-3xl md:text-4xl leading-tight text-equine-charcoal" data-testid="landing-welcome">
                {SIGN_IN_PANEL.welcome}
              </p>
              <p className="mt-7 text-lg md:text-xl text-equine-charcoal leading-relaxed max-w-2xl">
                EquineSync puts the horse first. Owners, riders, boarding barns, trainers, vets, farriers and
                bodyworkers work from one shared record of what was planned, what was done and what changed,
                so nobody is left guessing. The horse ledger and horse passport keep that story
                whole when a horse moves barns or changes hands, and the app keeps working in a
                barn aisle with no signal.
              </p>
            </div>
            <figure className="lg:col-span-5">
              <PhoneFrame
                {...HERO_CAPTURE}
                label="an owner's view of the day"
                eager
                alt="The EquineSync owner portal on a phone, scrolling to today's updates from the barn about two horses, Juniper and Atlas."
              />
              <figcaption className="mt-4 text-center text-sm text-equine-charcoal">
                An owner's view of the day. Sample barn.
              </figcaption>
            </figure>
          </div>

          <div className="mt-14 md:mt-16 border-t border-equine-charcoal/10 pt-8" data-testid="landing-hero-features">
            <div className="text-sm tracking-[0.04em] text-equine-charcoal font-semibold mb-4">
              What's inside
            </div>
            <ul className="flex flex-wrap gap-2.5">
              {HERO_FEATURES.map((feature) => (
                <li
                  key={feature}
                  className="rounded-full border border-equine-hairline bg-white px-3.5 py-1.5 text-sm text-equine-charcoal"
                >
                  {feature}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>

      <LandingPrinciples />
      <StoryTeaser />
      <LandingShowcase />
      <RoleSwitcher />
      <LandingDifferences />
      <JoinSection />
      <PricingTeaser />
      <LeadForm />
    </MarketingShell>
  );
}

