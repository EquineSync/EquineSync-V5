import React from "react";
import { Link } from "react-router-dom";
import horseDark from "../assets/brand/icon_horse_dark.png";
import { BRAND_FOOTLINE } from "../lib/landingContent";
import { Logo } from "./Logo";

/**
 * The frame of the sign-up and password pages: the public site's lilac ground without its menu. The app shows these
 * pages too, so the site's header, with its Pricing link, is not used here. Text on the ground itself is charcoal
 * (inkMuted is under 4.5:1 on lilac); muted text belongs on a white card.
 *
 * `logo={false}` is for a page that draws its own.
 */
export function AccountShell({ testId, logo = true, link, width = "max-w-6xl", children }) {
  return (
    <div className="es-light min-h-screen w-full flex flex-col bg-gradient-to-b from-equine-lavender via-equine-lilacMist to-equine-frost text-equine-charcoal font-sans"
      style={{ paddingTop: "env(safe-area-inset-top)" }} data-testid={testId}>
      <header className={`w-full ${width} mx-auto px-6 md:px-12 py-5 flex items-center justify-between gap-4`}>
        {logo ? (
          <div className="min-w-0">
            <div className="md:hidden"><Logo size={36} wordmarkSize={24} withTagline={false} /></div>
            <div className="hidden md:block [&_.es-tagline]:whitespace-nowrap"><Logo size={60} wordmarkSize={30} taglineSize={15} /></div>
          </div>
        ) : <span />}
        {link && (
          <Link to={link.to} data-testid={link.testId}
            className="text-[15px] text-equine-charcoal hover:underline underline-offset-[6px] decoration-2 whitespace-nowrap">
            {link.label}
          </Link>
        )}
      </header>
      {children}
    </div>
  );
}

/** The white card a single form sits on. */
export function AccountCard({ className = "", children }) {
  return (
    <div className={`bg-equine-surface border border-equine-lilac/60 rounded-2xl shadow-[0_18px_48px_-28px_rgba(30,33,40,0.35)] ${className}`}>
      {children}
    </div>
  );
}

/** The wide-screen panel beside the sign-in and invitation forms. */
export function AccountPanel({ eyebrow, title, children }) {
  return (
    <div className="relative hidden min-w-0 lg:block overflow-hidden bg-gradient-to-b from-equine-lavender to-equine-lilacMist">
      <img src={horseDark} alt="" aria-hidden="true" className="absolute inset-0 m-auto w-2/3 max-w-md object-contain opacity-[0.08]" />
      <div className="relative h-full min-w-0 flex flex-col justify-between gap-8 p-8 xl:p-12 text-equine-charcoal [overflow-wrap:anywhere]">
        <div className="es-logo-frame [&_.es-tagline]:whitespace-nowrap"><Logo size={60} wordmarkSize={30} taglineSize={15} /></div>
        <div className="min-w-0 max-w-md">
          <div className="es-label mb-5">{eyebrow}</div>
          <h2 className="es-display">{title}</h2>
          <p className="es-body mt-6 leading-relaxed">{children}</p>
        </div>
        <div className="es-label">© EquineSync · {BRAND_FOOTLINE}</div>
      </div>
    </div>
  );
}
