import React from "react";
import { Logo } from "./Logo";
import { useLook } from "../lib/looks";

/**
 * Phase 8C — calm branded loading state.
 * Icon-only EquineSync mark with a slow (~2.5s) opacity pulse + label.
 * Used sparingly on the highest-traffic loaders (Onboarding, Reports, Dashboard).
 */
export const BrandLoader = ({ label = "Loading…", tone }) => {
  const look = useLook();
  return (
    <div
      className="py-16 flex flex-col items-center justify-center gap-4"
      data-testid="brand-loader"
    >
      {/* size 80: the icon-only art has ~40% transparent margin, so 80px renders a true >=48px detailed mark (Guide 22 min). */}
      <div className="animate-pulse" style={{ animationDuration: "2.5s" }}>
        <Logo variant="icon" size={80} tone={tone} circuits={look} />
      </div>
      <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted">
        {label}
      </div>
    </div>
  );
};
