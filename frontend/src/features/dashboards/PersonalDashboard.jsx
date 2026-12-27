import { useEffect, useRef, useState } from "react";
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
import OwnerWellbeingPanel from "../../components/OwnerWellbeingPanel";
import CompactBillingCard from "../../components/CompactBillingCard";
import { useAuth } from "../../context/AuthContext";
import { BARN_ACCESS_ROUTE, needsBarnAccess } from "../../lib/roleLanding";
import { ORDER_NOT_SAVED, useCardOrder } from "../../lib/cardOrder";

const DASHBOARDS = {
  owner: {
    eyebrow: "Owner Home",
    title: "Horse Owner Dashboard",
    subtitle:
      "A calm home for horse updates, care visibility, requests, documents, and messages once your facility connection is active.",
    testId: "dashboard-owner",
    primary: { label: "View My Horses", to: "/my-horses" },
    cards: [
      ["my_horse", "My Horse", "Choose a linked horse to view the care information currently available to your account.", Heart],
      ["daily_care", "Daily Care", "View current care instructions and the recorded care status for your horse.", ShieldCheck],
      ["requests", "Requests", "Open your horse's care page to ask the barn a question or request a change.", ClipboardList],
      ["documents", "Documents", "Open Documents to review requests and recorded status shared with you. Legal signature sending is unavailable here.", FileText],
      ["messages", "Messages", "Barn-approved conversations stay attached to your account context.", MessageSquare],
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
      ["rider_overview", "Rider Overview", "View the riders and lessons currently linked to your account.", Heart],
      ["schedule", "Schedule", "View the current lesson schedule for your linked riders.", CalendarDays],
      ["progress_notes", "Progress Notes", "Barn-approved progress notes and trainer summaries stay hidden until your facility shares them.", MessageSquare],
      ["documents", "Documents", "Waivers, policies, and signed forms stay in the approved document workflow.", FileText],
      ["requests", "Requests", "Use requests for barn-approved follow-up and rider support.", ClipboardList],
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
      ["schedule", "Schedule", "View the lesson times currently linked to your rider profile.", CalendarDays],
      ["lessons", "Lessons", "View your scheduled and completed lessons and recorded lesson allowances.", ClipboardList],
      ["goals", "Goals", "Track approved goals and next steps without changing formal lesson enrollment.", Sparkles],
      ["documents", "Documents", "Waivers, policies, and signed forms stay in the approved document workflow.", FileText],
      ["messages", "Messages", "Keep barn-approved conversations close.", MessageSquare],
    ],
  },
};

export default function PersonalDashboard({ profile }) {
  const kind = DASHBOARDS[profile] ? profile : "owner";
  const config = DASHBOARDS[kind];
  const { user } = useAuth();
  // FF-01-R006 clause 4: the person may put these cards in their own order (lib/cardOrder). Only these cards move,
  // the ones this role shows anyway, so the order is display only.
  const order = useCardOrder(kind, config.cards.map(([key, title, body, Icon]) => ({ key, title, body, Icon })));
  const [arranging, setArranging] = useState(false);
  const moveButtons = useRef({});
  const [refocus, setRefocus] = useState(null);
  const shownKeys = order.ordered.map((card) => card.key).join(" ");
  useEffect(() => {
    // A moved card's button keeps the keyboard focus; at the top or bottom, its other button takes it.
    if (!refocus) return;
    const { key, step } = refocus;
    const same = moveButtons.current[`${key}:${step}`];
    const other = moveButtons.current[`${key}:${-step}`];
    (same && !same.disabled ? same : other)?.focus();
    setRefocus(null);
  }, [shownKeys, refocus]);
  const move = (key, step) => { setRefocus({ key, step }); order.move(key, step); };
  const doneButton = useRef(null);
  const reset = () => { order.reset(); doneButton.current?.focus(); };   // Reset Order goes once the order is reset
  // FD-2026-10-02-44: an account still on its own (no barn yet) gets a working
  // way to create a barn or ask to join one, in place of a greyed-out button
  // that led nowhere. An account in a barn keeps its configured button.
  const primary = needsBarnAccess(user)
    ? { label: "Create a Barn or Join One", to: BARN_ACCESS_ROUTE }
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
          <OwnerWellbeingPanel profile={profile} testid={`${config.testId}-wellbeing-map`} />
        </div>
        <div className="md:col-span-2 xl:col-span-3 flex flex-wrap items-center justify-end gap-2" data-testid="arrange-cards-bar">
          {order.failed && <p role="alert" className="text-sm text-equine-clay mr-auto">{ORDER_NOT_SAVED}</p>}
          {arranging ? (
            <>
              {order.arranged && (
                <button type="button" className="btn-secondary tap-44" disabled={order.saving} onClick={reset} data-testid="reset-card-order">
                  Reset Order
                </button>
              )}
              <button type="button" ref={doneButton} className="btn-primary tap-44" onClick={() => setArranging(false)} data-testid="arrange-cards-done">
                Done
              </button>
            </>
          ) : (
            <button type="button" className="btn-secondary tap-44" onClick={() => setArranging(true)} data-testid="arrange-cards">
              Arrange Cards
            </button>
          )}
        </div>
        {order.ordered.map(({ key, title, body, Icon }, index) => (
          <section
            key={key}
            data-testid={`dashboard-card-${key}`}
            className="rounded-2xl border border-equine-cloud bg-equine-surface p-6 min-h-[180px] shadow-[0_10px_24px_-20px_rgba(35,39,52,0.28)]"
          >
            <div className="w-11 h-11 rounded-2xl bg-equine-lavender text-equine-navy flex items-center justify-center mb-5">
              <Icon className="w-5 h-5" strokeWidth={1.5} />
            </div>
            <h2 className="font-display text-2xl text-equine-ink">{profile === "owner" && ["My Horse", "Daily Care"].includes(title) ? <Link to={title === "Daily Care" ? "/my-horses/care" : "/my-horses"}>{title}</Link> : ["guardian", "rider"].includes(profile) && ["Rider Overview", "Schedule", "Lessons"].includes(title) ? <Link to="/my-lessons">{title}</Link> : title}</h2>
            <p className="mt-3 text-sm leading-relaxed text-equine-inkMuted">{body}</p>
            {arranging && (
              <div className="mt-5 flex flex-wrap gap-2">
                <button type="button" className="btn-secondary tap-44 text-sm" aria-label={`Move Up: ${title}`}
                  ref={(el) => { moveButtons.current[`${key}:-1`] = el; }}
                  disabled={index === 0} onClick={() => move(key, -1)}>
                  Move Up
                </button>
                <button type="button" className="btn-secondary tap-44 text-sm" aria-label={`Move Down: ${title}`}
                  ref={(el) => { moveButtons.current[`${key}:1`] = el; }}
                  disabled={index === order.ordered.length - 1} onClick={() => move(key, 1)}>
                  Move Down
                </button>
              </div>
            )}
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
