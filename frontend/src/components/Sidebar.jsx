import React, { useEffect, useState, useCallback } from "react";
import { Link, matchPath, useLocation } from "react-router-dom";
import {
  LayoutDashboard, UserCircle2, Users, GraduationCap,
  Stethoscope, Receipt, AlertTriangle, MessageSquare, BarChart3,
  Settings, Sparkles, ListChecks, Map, ClipboardList,
  FileText, CalendarDays, UsersRound, PenLine, ShieldCheck,
  Building2, Heart, LifeBuoy, Wrench,
} from "lucide-react";
import { Logo } from "./Logo";
import HorseshoeIcon from "./icons/HorseshoeIcon";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { getRoleNavigation } from "../lib/roleNavigation";
import { useArrivalsAvailable } from "../lib/arrivalsCapability";
import { useTrainingEventsAvailable } from "../lib/trainingEventsCapability";
import { useMaintenanceCapabilities } from "../lib/maintenanceCapability";
import ProfileMenu from "./ProfileMenu";

const ICONS = {
  wrench: Wrench,
  alert: AlertTriangle,
  billing: Receipt,
  calendar: CalendarDays,
  clipboard: ClipboardList,
  dashboard: LayoutDashboard,
  documents: FileText,
  facility: Building2,
  health: Stethoscope,
  heart: Heart,
  horse: HorseshoeIcon,
  map: Map,
  messages: MessageSquare,
  profile: UserCircle2,
  reports: BarChart3,
  requests: PenLine,
  settings: Settings,
  shield: ShieldCheck,
  sparkles: Sparkles,
  support: LifeBuoy,
  tasks: ListChecks,
  team: UsersRound,
  training: GraduationCap,
  users: Users,
};

const REVIEW_ROLES = ["admin", "barn_manager", "trainer"];
// FF-12: barn roles that work arrivals and departures. Shown only where the
// server says the feature is switched on.
const ARRIVAL_ROLES = ["admin", "barn_owner", "barn_manager", "groom", "working_student"];
export const ARRIVALS_ITEM = { to: "/horse-stays", label: "Arrivals & Departures", icon: "horse" };

export function withArrivals(sections, available) {
  if (!available || !sections.length) return sections;
  const at = Math.max(0, sections.findIndex((section) => section.label === "Operations"));
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, ARRIVALS_ITEM] } : section));
}

// FF-17: training events, shown only where the server says they are switched on.
const TRAINING_EVENT_ROLES = ["admin", "barn_manager", "trainer", "horse_owner", "parent", "rider"];
export const TRAINING_EVENTS_ITEM = { to: "/training-events", label: "Training events", icon: "training" };
const TRAINING_EVENT_SECTIONS = ["Trainer", "Program", "Operations", "My Horse", "Guardian", "Rider"];

export function withTrainingEvents(sections, available) {
  if (!available || !sections.length) return sections;
  const found = TRAINING_EVENT_SECTIONS.map((label) => sections.findIndex((section) => section.label === label)).find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, TRAINING_EVENTS_ITEM] } : section));
}

// FF-20: facility maintenance, shown only where the server says it is switched on.
const MAINTENANCE_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "parent"];
export const MAINTENANCE_ITEM = { to: "/maintenance", label: "Maintenance", icon: "wrench" };
const MAINTENANCE_SECTIONS = ["Operations", "Facility", "My Horse", "Guardian"];

export function withMaintenance(sections, available) {
  if (!available || !sections.length) return sections;
  if (sections.some((section) => section.items.some((item) => item.to === MAINTENANCE_ITEM.to))) return sections;
  const found = MAINTENANCE_SECTIONS.map((label) => sections.findIndex((section) => section.label === label)).find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, MAINTENANCE_ITEM] } : section));
}

export default function Sidebar({ onNavigate }) {
  const { user } = useAuth();
  const canReview = REVIEW_ROLES.includes(user?.role);
  const [pendingCount, setPendingCount] = useState(0);
  const arrivals = useArrivalsAvailable(ARRIVAL_ROLES.includes(user?.role));
  const navSections = getRoleNavigation(user);
  const trainingEvents = useTrainingEventsAvailable(TRAINING_EVENT_ROLES.includes(user?.role));
  const maintenance = useMaintenanceCapabilities(MAINTENANCE_ROLES.includes(user?.role));
  const shownSections = withMaintenance(withTrainingEvents(withArrivals(navSections, arrivals), trainingEvents), Boolean(maintenance?.enabled));
  const { pathname } = useLocation();
  // Prefer the most specific destination; aliases of one destination share
  // its first canonical entry rather than claiming several current pages.
  const activeItem = shownSections.flatMap(section => section.items).reduce((current, entry) => {
    if (!matchPath({ path: entry.to, end: Boolean(entry.end) }, pathname)) return current;
    return !current || entry.to.length > current.to.length ? entry : current;
  }, null);

  const refreshPending = useCallback(() => {
    if (!canReview) return;
    api
      .get("/owner-updates?status=pending_review")
      .then((r) => setPendingCount(Array.isArray(r.data) ? r.data.length : 0))
      .catch(() => {});
  }, [canReview]);

  useEffect(() => {
    if (!canReview) return;
    refreshPending();
    const t = setInterval(refreshPending, 60000);
    const onChange = () => refreshPending();
    window.addEventListener("owner-updates-changed", onChange);
    return () => {
      clearInterval(t);
      window.removeEventListener("owner-updates-changed", onChange);
    };
  }, [canReview, refreshPending]);

  return (
    <aside className="h-full w-[290px] bg-equine-navy border-r border-equine-navyDeep flex flex-col text-equine-platinum/90" data-testid="sidebar">
      {/* Header */}
      <div className="px-6 pt-7 pb-5 border-b border-white/[0.08]" style={{ paddingTop: "max(1.75rem, env(safe-area-inset-top))" }}>
        <Logo onNavy />
      </div>

      {/* Nav sections */}
      <nav className="flex-1 overflow-y-auto scrollbar-luxe py-4 px-3">
        {shownSections.map((sec, si) => (
          <div key={sec.label} className={si > 0 ? "mt-5" : ""}>
            <div className="px-3 pb-2 text-[9.5px] tracking-[0.28em] uppercase text-equine-lavender/70 font-semibold">{sec.label}</div>
            {sec.items.map((item) => {
              const Icon = ICONS[item.icon] || LayoutDashboard;
              const isActive = item === activeItem;
              return (
                <Link
                  key={`${sec.label}:${item.label}:${item.to}`}
                  to={item.to}
                  aria-current={isActive ? "page" : undefined}
                  onClick={onNavigate}
                  data-testid={`nav-${item.label.toLowerCase().replace(/[^a-z]+/g, '-')}`}
                  className={
                    `relative group flex items-center gap-3.5 px-3.5 py-2.5 rounded-xl mb-0.5 transition-all duration-200 tap-44 ${
                      isActive
                        ? "nav-active-rail bg-gradient-to-r from-equine-lilac/20 via-equine-lilac/8 to-transparent text-white border border-white/10"
                        : "text-equine-platinum/80 hover:bg-white/[0.04] hover:text-white border border-transparent"
                    }`
                  }
                >
                      <Icon strokeWidth={1.5} className={`w-[18px] h-[18px] transition-colors ${isActive ? "text-equine-lavender" : "group-hover:text-equine-lavender/90"}`} />
                      <span className="text-[13.5px] tracking-wide flex-1">{item.label}</span>
                      {item.reviewBadge && pendingCount > 0 && (
                        <span
                          data-testid="review-queue-badge"
                          className="min-w-[18px] h-[18px] px-1.5 rounded-full bg-equine-lavender text-equine-navy text-[10.5px] font-semibold flex items-center justify-center"
                        >
                          {pendingCount > 9 ? "9+" : pendingCount}
                        </span>
                      )}
                      {isActive && <span className="w-1 h-1 rounded-full bg-equine-lavender shadow-[0_0_10px_rgba(194,205,236,0.9)]" />}
                </Link>
              );
            })}
          </div>
        ))}
      </nav>

      <div className="px-3 pb-5 pt-4 border-t border-white/[0.08]">
        <ProfileMenu onNavigate={onNavigate} />
      </div>
    </aside>
  );
}
