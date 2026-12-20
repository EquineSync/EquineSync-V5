// The public site's own pages: How it works, Pricing and Join. Founder, 14 Dec
// 2026: each link opens a page of its own, "even if the information is
// repeated", rather than scrolling the home page. The sections are the home
// page's own (pages/Landing.jsx), so the two cannot drift apart.
import React from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import LeadForm from "../components/LeadForm";
import {
  LandingDifferences, LandingFeatures, LandingPillars, LandingShowcase,
} from "../components/landing/LandingSections";
import { RoleSwitcher } from "../components/landing/RoleShowcase";
import {
  CapabilityMatrix, JoinSection, MarketingShell, MEMBERSHIP_NOTE, PageIntro, PricingSection,
} from "./Landing";

function JoinBand() {
  return (
    <section className="bg-equine-lavender text-equine-charcoal">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-16 flex flex-wrap items-center justify-between gap-6">
        <h2 className="es-hero text-3xl md:text-4xl max-w-2xl">However you fit into the equine world, there's a place for you.</h2>
        <Link
          to="/join"
          className="group inline-flex items-center gap-2 rounded-full bg-equine-lilac px-7 py-3.5 text-[16px] font-semibold text-equine-charcoal hover:bg-white transition-colors"
          data-testid="join-band-link"
        >
          Join EquineSync <ArrowRight className="w-4 h-4" aria-hidden="true" />
        </Link>
      </div>
    </section>
  );
}

export function HowItWorksPage() {
  return (
    <MarketingShell title="How it works" testId="how-it-works-page">
      <PageIntro eyebrow="How it works" title="The operating system for the life of a horse.">
        The six promises EquineSync keeps, what owners, riders, barns, trainers and care providers each
        see, everything it does, and what is ready the day you sign in.
      </PageIntro>
      {/* The six pillars lead (founder, 20 Dec 2026: they set this page's order). */}
      <LandingPillars />
      <LandingShowcase />
      <RoleSwitcher />
      <LandingFeatures />
      <LandingDifferences />
      <CapabilityMatrix />
      <JoinBand />
    </MarketingShell>
  );
}

export function PricingPage() {
  return (
    <MarketingShell title="Pricing" testId="pricing-page">
      <PageIntro eyebrow="Pricing" title="Pricing that respects your time.">
        {MEMBERSHIP_NOTE}
      </PageIntro>
      <PricingSection showHeading={false} />
      <LeadForm />
    </MarketingShell>
  );
}

export function JoinPage() {
  return (
    <MarketingShell title="Join" testId="join-page">
      <PageIntro eyebrow="Join EquineSync" title="Find your way in.">
        Owners, riders and their families, barns, trainers, vets, farriers, bodyworkers and other care
        providers can all join here. However you fit into the equine world, there's a place for you.
      </PageIntro>
      <JoinSection showHeading={false} />
    </MarketingShell>
  );
}
