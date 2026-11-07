import React from "react";
import { Check, CircleAlert, TriangleAlert } from "lucide-react";
import FeatureHomeTitle from "./FeatureHomeTitle";
import BackLink from "./BackLink";

export const PageHeader = ({ eyebrow, title, subtitle, action }) => (
  <div className="flex items-end justify-between mb-10 gap-4 flex-wrap">
    <div className="max-w-2xl">
      <BackLink />
      {eyebrow && <div className="label-eyebrow mb-3">{eyebrow}</div>}
      <h1 className="font-display text-4xl sm:text-5xl lg:text-[56px] text-equine-ivory leading-[1.05]"><FeatureHomeTitle>{title}</FeatureHomeTitle></h1>
      {subtitle && <p className="mt-4 text-equine-inkMuted text-[15.5px] leading-relaxed">{subtitle}</p>}
    </div>
    {action}
  </div>
);

export const SectionEyebrow = ({ children, action }) => (
  <div className="section-eyebrow">
    <div className="label-eyebrow whitespace-nowrap">{children}</div>
    <div className="line" />
    {action}
  </div>
);

export const Card = ({ children, className = "", hover = true, elevated = false, ...rest }) => (
  <div className={`${elevated ? "equine-card-elevated" : "equine-card"} ${hover && !elevated ? "equine-card-hover" : ""} p-6 ${className}`} {...rest}>
    {children}
  </div>
);

export const Stat = ({ label, value, accent = "ivory", caption, testid, icon: Icon }) => {
  const colors = {
    ivory: "text-equine-ivory",
    sage: "text-equine-sage",
    amber: "text-equine-amber",
    clay: "text-equine-clay",
    brass: "text-equine-icyLight",
    steel: "text-equine-lilac",
    ice: "text-equine-icy",
    lilac: "text-equine-lilac",
  };
  return (
    <Card data-testid={testid}>
      <div className="flex items-start justify-between mb-3">
        <div className="label-eyebrow">{label}</div>
        {Icon && <Icon strokeWidth={1.4} className="text-equine-icy/60 w-4 h-4" />}
      </div>
      <div className={`font-display text-[44px] leading-none ${colors[accent]}`}>{value}</div>
      {caption && <div className="mt-2.5 text-[11.5px] text-equine-platinum/55 tracking-wide">{caption}</div>}
    </Card>
  );
};

// The jewel ladder (founder, 7 Nov): every label is a tinted pill in its own deep ink, and only urgency adds weight.
// `urgent` is the one solid label, for something a person must act on now. `warning` adds an amber edge. The colours
// live in index.css, keyed on data-tone, and sit outside the brand colours by the founder's decision.
// Three tones carry an icon so they read without colour. The others mean different things on different screens
// (critical is "expired" on one and "stall rest" on another), so a dot in their ink marks them rather than a picture
// that could mislead.
const STATUS_ICONS = { urgent: TriangleAlert, warning: CircleAlert, success: Check };
const STATUS_TONES = ["urgent", "warning", "success", "critical", "info", "brass", "saddle", "neutral"];

export const StatusPill = ({ tone = "info", children, dot, surface, ...rest }) => {
  // `dot` is still accepted from older callers and kept off the span. surface="dark" rings the solid label on a navy
  // panel; surface="photo" rings every label, because a pale patch of photo can match a tint.
  const known = STATUS_TONES.includes(tone) ? tone : "neutral";     // a tone not listed here reads as neutral, never as no styling
  const backing = { dark: " status-label-dark", photo: " status-label-photo" }[surface] || "";
  const Icon = STATUS_ICONS[known];
  return (
    <span className={`status-label${backing}`} data-tone={known} {...rest}>
      {Icon ? <Icon className="status-label-icon" aria-hidden="true" strokeWidth={2.25} /> : <span className="status-label-dot" aria-hidden="true" />}
      {children}
    </span>
  );
};

export const Empty = ({ children }) => (
  <Card hover={false} className="text-center py-14 text-equine-platinum/60">{children}</Card>
);
