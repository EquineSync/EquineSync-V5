import React from "react";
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

export const StatusPill = ({ tone = "info", children, dot, surface, ...rest }) => {
  // Plain words in one ink with a small brand-colour dot (founder, 5 Nov). The words carry the meaning; the dot only supports them.
  // Every label has a dot now, so `dot` is taken out here only to keep it off the span.
  // surface="photo" adds a Frost White backing, because no text colour is safe on an unknown image. surface="dark" is for a navy panel.
  const dotColor = {
    success: "bg-[var(--es-success)]", warning: "bg-[var(--es-warning)]", critical: "bg-[var(--es-critical)]",
    info: "bg-[var(--es-silver-blue)]", brass: "bg-[var(--status-navy-dot)]", saddle: "bg-[var(--es-lilac)]", neutral: "bg-[var(--es-disabled)]",
  };
  const known = dotColor[tone] ? tone : "neutral";     // a tone not listed here reads as neutral, never as no styling
  const backing = { dark: " status-label-dark", photo: " status-label-photo" }[surface] || "";
  return (
    <span className={`status-label${backing}`} data-tone={known} {...rest}>
      <span className={`status-label-dot ${dotColor[known]}`} />
      {children}
    </span>
  );
};

export const Empty = ({ children }) => (
  <Card hover={false} className="text-center py-14 text-equine-platinum/60">{children}</Card>
);
