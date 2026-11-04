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

export const StatusPill = ({ tone = "info", children, dot = false, ...rest }) => {
  // The text tokens are measured at 4.5:1 or better on every surface a pill sits on. The accents themselves are too pale.
  const map = {
    success: "bg-equine-sage/12 text-equine-sageInk border-equine-sage/30",
    warning: "bg-equine-amber/12 text-equine-amberInk border-equine-amber/30",
    critical: "bg-equine-clay/12 text-equine-clay border-equine-clay/30",
    info: "bg-equine-icy/12 text-equine-navyLift border-equine-icy/30",
    brass: "bg-equine-icy/12 text-equine-navyLift border-equine-icy/35",
    saddle: "bg-equine-lavenderSoft/12 text-equine-lilacInk border-equine-lavenderSoft/35",
    neutral: "bg-equine-soft text-equine-inkMuted border-equine-graphite/40",
  };
  const known = map[tone] ? tone : "neutral";     // "muted" and any other name read as neutral, never as no styling
  const dotColor = {
    success: "bg-equine-sage", warning: "bg-equine-amber", critical: "bg-equine-clay",
    info: "bg-equine-icyLight", brass: "bg-equine-icyLight", saddle: "bg-equine-lavenderSoft", neutral: "bg-equine-platinum/50",
  }[known];
  return (
    <span className={`pill ${map[known]}`} {...rest}>
      {dot && <span className={`w-1.5 h-1.5 rounded-full mr-1.5 ${dotColor}`} />}
      {children}
    </span>
  );
};

export const Empty = ({ children }) => (
  <Card hover={false} className="text-center py-14 text-equine-platinum/60">{children}</Card>
);
