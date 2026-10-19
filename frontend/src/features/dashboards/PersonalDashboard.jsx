import {
  CalendarDays,
  ClipboardList,
  FileText,
  Heart,
  MessageSquare,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { Link } from "react-router-dom";
import TrustWorkflowPanel from "../../components/TrustWorkflowPanel";
import OwnerWellbeingPanel from "../../components/OwnerWellbeingPanel";
import CompactBillingCard from "../../components/CompactBillingCard";
import { useAuth } from "../../context/AuthContext";
import { BARN_ACCESS_ROUTE, needsBarnAccess } from "../../lib/roleLanding";

const DASHBOARDS = {
  owner: {
    eyebrow: "Owner Home",
    title: "Horse Owner Dashboard",
    subtitle:
      "A calm home for horse updates, care visibility, requests, documents, and messages once your facility connection is active.",
    testId: "dashboard-owner",
    primary: { label: "View my horses", to: "/my-horses" },
    cards: [
      ["My Horse", "Choose a linked horse to view the care information currently available to your account.", Heart],
      ["Daily Care", "View current care instructions and the recorded care status for your horse.", ShieldCheck],
      ["Requests", "Open your horse's care page to ask the barn a question or request a change.", ClipboardList],
      ["Documents", "Document access is provider-required until approved document workflows and signature status are connected.", FileText],
      ["Messages", "Barn-approved conversations stay attached to your account context.", MessageSquare],
    ],
  },
  guardian: {
    eyebrow: "Guardian Home",
    title: "Guardian Dashboard",
    subtitle:
      "Track the minor rider experience through barn-approved schedule, notes, documents, requests, and emergency context.",
    testId: "dashboard-guardian",
    primary: { label: "View Rider Overview", to: "/my-lessons" },
    cards: [
      ["Rider Overview", "View the riders and lessons currently linked to your account.", Heart],
      ["Schedule", "View the current lesson schedule for your linked riders.", CalendarDays],
      ["Progress Notes", "Barn-approved progress notes and trainer summaries stay hidden until your facility shares them.", MessageSquare],
      ["Documents", "Waivers, policies, and signed forms stay in the approved document workflow.", FileText],
      ["Requests", "Use requests for barn-approved follow-up and rider support.", ClipboardList],
    ],
  },
  rider: {
    eyebrow: "Rider Home",
    title: "Rider Dashboard",
    subtitle:
      "A focused space for lessons, schedule, goals, progress notes, documents, and barn announcements as your program comes online.",
    testId: "dashboard-rider",
    primary: { label: "View Schedule", to: "/my-lessons" },
    cards: [
      ["Schedule", "View the lesson times currently linked to your rider profile.", CalendarDays],
      ["Lessons", "View your scheduled and completed lessons and recorded lesson allowances.", ClipboardList],
      ["Goals", "Track approved goals and next steps without changing formal lesson enrollment.", Sparkles],
      ["Documents", "Waivers, policies, and signed forms stay in the approved document workflow.", FileText],
      ["Messages", "Keep barn-approved conversations close.", MessageSquare],
    ],
  },
};

export default function PersonalDashboard({ profile }) {
  const config = DASHBOARDS[profile] || DASHBOARDS.owner;
  const { user } = useAuth();
  // FD-2026-10-02-44: an account still on its own (no barn yet) gets a working
  // way to create a barn or ask to join one, in place of a greyed-out button
  // that led nowhere. An account in a barn keeps its configured button.
  const primary = needsBarnAccess(user)
    ? { label: "Create a barn or join one", to: BARN_ACCESS_ROUTE }
    : config.primary;

  return (
    <div className="max-w-6xl mx-auto pb-20 lg:pb-8" data-testid={config.testId}>
      <header className="mb-10">
        <div className="label-eyebrow mb-3">{config.eyebrow}</div>
        <h1 className="font-display text-4xl md:text-6xl text-equine-ink leading-tight">
          {config.title}
        </h1>
        <p className="mt-4 text-equine-ink/65 text-base md:text-lg max-w-3xl leading-relaxed">
          {config.subtitle}
        </p>
      </header>

      <div className="grid md:grid-cols-2 xl:grid-cols-3 gap-4">
        <div className="md:col-span-2 xl:col-span-3">
          <div className="mb-4"><CompactBillingCard /></div>
          <TrustWorkflowPanel roleKey={profile} testid={`${config.testId}-north-star`} />
          <OwnerWellbeingPanel profile={profile} testid={`${config.testId}-wellbeing-map`} />
        </div>
        {config.cards.map(([title, body, Icon]) => (
          <section
            key={title}
            className="rounded-2xl border border-equine-cloud bg-white p-6 min-h-[180px] shadow-[0_10px_24px_-20px_rgba(35,39,52,0.28)]"
          >
            <div className="w-11 h-11 rounded-2xl bg-equine-lavender text-equine-navy flex items-center justify-center mb-5">
              <Icon className="w-5 h-5" strokeWidth={1.5} />
            </div>
            <h2 className="font-display text-2xl text-equine-ink">{profile === "owner" && ["My Horse", "Daily Care"].includes(title) ? <Link to={title === "Daily Care" ? "/my-horses/care" : "/my-horses"}>{title}</Link> : ["guardian", "rider"].includes(profile) && ["Rider Overview", "Schedule", "Lessons"].includes(title) ? <Link to="/my-lessons">{title}</Link> : title}</h2>
            <p className="mt-3 text-sm leading-relaxed text-equine-inkMuted">{body}</p>
          </section>
        ))}
      </div>

      <div className="mt-7 flex flex-wrap gap-3">
        {primary && (primary.to ? (
          <Link to={primary.to} className="btn-primary inline-flex items-center gap-2">
            <Heart className="w-4 h-4" />
            {primary.label}
          </Link>
        ) : (
          <button
            type="button"
            disabled
            className="btn-secondary inline-flex items-center gap-2 opacity-70 cursor-not-allowed"
          >
            <Heart className="w-4 h-4" />
            {primary.label}
          </button>
        ))}
        <Link to="/messaging" className="btn-secondary inline-flex items-center gap-2">
          <MessageSquare className="w-4 h-4" />
          Messages
        </Link>
      </div>
    </div>
  );
}
