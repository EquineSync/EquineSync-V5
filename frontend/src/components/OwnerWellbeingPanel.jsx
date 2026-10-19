import React from "react";
import { CalendarDays, FileText, Heart, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import { Card } from "./Primitives";

const GUIDANCE = {
  owner: {
    title: "Your Horse's Records",
    items: [
      { to: "/my-horses", label: "Open my horses", body: "Choose a horse linked to your account to open its records.", Icon: Heart },
      { to: "/my-horses/care", label: "Open care records", body: "Review recorded care and the available requests for your horse.", Icon: ListChecks },
    ],
  },
  guardian: {
    title: "Your Rider's Records",
    items: [
      { to: "/my-lessons", label: "View rider lessons", body: "Open the lessons and schedule linked to your riders.", Icon: CalendarDays },
      { to: "/owner-documents", label: "View shared documents", body: "Review the documents available to your account.", Icon: FileText },
    ],
  },
  rider: {
    title: "Your Lesson Records",
    items: [
      { to: "/my-lessons", label: "View my lessons", body: "Open the lessons and schedule linked to your rider profile.", Icon: CalendarDays },
      { to: "/owner-documents", label: "View shared documents", body: "Review the documents available to your account.", Icon: FileText },
    ],
  },
};

export default function OwnerWellbeingPanel({ profile = "owner", testid = "owner-wellbeing-panel" }) {
  const guidance = GUIDANCE[profile] || GUIDANCE.owner;

  return (
    <Card hover={false} className="mb-4" data-testid={testid}>
      <div className="flex items-start justify-between gap-4 flex-wrap mb-5">
        <div>
          <div className="label-eyebrow mb-2">Quick Links</div>
          <h2 className="font-display text-3xl text-equine-ink leading-tight">{guidance.title}</h2>
          <p className="mt-2 text-[13px] leading-relaxed text-[color:var(--es-text)] max-w-2xl">
            Open the records available to your account. Each page shows its current information and any next steps.
          </p>
        </div>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {guidance.items.map(({ to, label, body, Icon }) => {
          return (
            <Link key={to} to={to} className="block min-h-11 rounded-lg border border-equine-hairline bg-equine-soft/55 p-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-lavenderDeep">
              <div className="flex items-center gap-2 mb-3">
                <Icon className="w-4 h-4 text-equine-ink flex-shrink-0" strokeWidth={1.7} aria-hidden="true" />
                <span className="text-equine-ink text-[14px] font-medium">{label}</span>
              </div>
              <p className="text-[13px] leading-relaxed text-[color:var(--es-text)]">{body}</p>
            </Link>
          );
        })}
      </div>
    </Card>
  );
}
