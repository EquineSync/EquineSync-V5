import React from "react";
import { CalendarDays, FileText, Heart, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import { Card } from "./Primitives";

const GUIDANCE = {
  owner: {
    records: "Open your horse's care record to check dated updates, recorded care status and recent activity. This home does not measure what changed since your last visit.",
    followUp: "Review Requests for your horse and ask the barn about anything unclear. This home does not decide which items can wait or mark care complete.",
    visibility: "Your current horse and facility access controls the records you can open. A missing or empty record is not proof that care is complete. Contact the barn if expected information is missing.",
    firstWeek: "Start by checking your facility in the profile menu, opening a linked horse and reviewing care and shared documents. Ask the barn about missing links or records.",
    title: "Your Horse's Records",
    items: [
      { to: "/my-horses", label: "Open my horses", body: "Choose a horse linked to your account to open its records.", Icon: Heart },
      { to: "/my-horses/care", label: "Open care records", body: "Review recorded care and the available requests for your horse.", Icon: ListChecks },
    ],
  },
  guardian: {
    records: "Open your rider's lessons and shared documents to check the latest recorded dates and status. This home does not measure what changed since your last visit.",
    followUp: "Use Messages to read conversations already shared with you; reply only when the conversation offers that action. This home does not decide which items can wait or send a message.",
    visibility: "Your current rider relationship and facility access control the records you can open. Shared information does not replace guardian consent or signed documents.",
    firstWeek: "Start by checking your facility in the profile menu, confirming your linked riders and reviewing their lesson schedule and shared documents. Ask the barn about missing links or records.",
    title: "Your Rider's Records",
    items: [
      { to: "/my-lessons", label: "View rider lessons", body: "Open the lessons and schedule linked to your riders.", Icon: CalendarDays },
      { to: "/owner-documents", label: "View shared documents", body: "Review the documents available to your account.", Icon: FileText },
    ],
  },
  rider: {
    records: "Open your lessons and shared documents to check the latest recorded dates and status. This home does not measure what changed since your last visit.",
    followUp: "Use Messages to read conversations already shared with you; reply only when the conversation offers that action. This home does not decide which items can wait or send a message.",
    visibility: "Your current rider relationship and facility access control the records you can open. Rider progress does not replace guardian consent or signed documents.",
    firstWeek: "Start by checking your facility in the profile menu, confirming your linked lessons and reviewing the schedule and shared documents. Ask the barn about missing links or records.",
    title: "Your Lesson Records",
    items: [
      { to: "/my-lessons", label: "View my lessons", body: "Open the lessons and schedule linked to your rider profile.", Icon: CalendarDays },
      { to: "/owner-documents", label: "View shared documents", body: "Review the documents available to your account.", Icon: FileText },
    ],
  },
};

const GUIDANCE_TOPICS = [
  ["care_status", "Current records", "records"],
  ["request_path", "Questions and follow-up", "followUp"],
  ["visibility_boundary", "Access and sharing", "visibility"],
  ["first_week", "Getting started", "firstWeek"],
];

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
      <div className="mt-5 grid grid-cols-1 md:grid-cols-2 gap-4">
        {GUIDANCE_TOPICS.map(([id, title, field]) => (
          <section key={id} data-testid={`personal-guidance-${id}`} className="space-y-2">
            <h3 className="font-medium text-equine-ink">{title}</h3>
            <p className="text-sm leading-relaxed text-[color:var(--es-text)]">{guidance[field]}</p>
          </section>
        ))}
      </div>
    </Card>
  );
}
