import React, { useEffect, useLayoutEffect, useRef, useState, useCallback } from "react";
import { Link, useLocation, useNavigationType } from "react-router-dom";
import {
  LayoutDashboard, UserCircle2, Users, GraduationCap,
  Stethoscope, Receipt, AlertTriangle, MessageSquare, BarChart3,
  Settings, Sparkles, ListChecks, Map as MapIcon, ClipboardList,
  FileText, CalendarDays, UsersRound, PenLine, ShieldCheck,
  Building2, Heart, LifeBuoy, Wrench, ChevronDown,
} from "lucide-react";
import { Logo } from "./Logo";
import HorseshoeIcon from "./icons/HorseshoeIcon";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { useEstimateReviewLink } from "./EventEstimateReview";
import { getRoleNavigation } from "../lib/roleNavigation";
import { activeNavigationItem } from "../lib/navigationItems";
import { useArrivalsAvailable } from "../lib/arrivalsCapability";
import { GROUP_VISIT_MANAGEMENT_ROLES, GROUP_VISIT_OWNER_SIDE_ROLES, useGroupVisitsAvailable } from "../lib/groupVisitsCapability";
import { INSTRUCTION_REVIEW_STAFF_ROLES, useInstructionReviewsAvailable } from "../lib/instructionReviews";
import { useTrainingEventsAvailable } from "../lib/trainingEventsCapability";
import { useRiderOwnsHorse, withRiderHorses } from "../lib/riderHorsesCapability";
import { useRiderAssessmentsAvailable } from "../lib/riderAssessmentsCapability";
import { canBrowseRiderDirectory } from "../lib/riderProfiles";
import { useRiderPracticeAvailable } from "../lib/riderPracticeCapability";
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
  map: MapIcon,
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

// FF-10: group provider visits, shown only where the server says they are switched on: management organises them
// (under Operations), the owner side signs its horses up (under My Horse or Guardian).
export const GROUP_VISITS_ITEM = { to: "/care/group-visits", label: "Group provider visits", icon: "horse" };
export const OWNER_GROUP_VISITS_ITEM = { to: "/owner/group-visits", label: "Group provider visits", icon: "horse" };

export function withGroupVisits(sections, available, role) {
  if (!available || !sections.length) return sections;
  const management = GROUP_VISIT_MANAGEMENT_ROLES.includes(role);
  if (!management && !GROUP_VISIT_OWNER_SIDE_ROLES.includes(role)) return sections;
  // The owner side's own section where the role has one; otherwise the role's first work section.
  const labels = management ? ["Operations"] : ["My Horse", "Guardian", "Rider", "Trainer", "Daily Work"];
  const found = labels.map((label) => sections.findIndex((section) => section.label === label)).find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  const item = management ? GROUP_VISITS_ITEM : OWNER_GROUP_VISITS_ITEM;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, item] } : section));
}

// FF-08-R005: changed care instructions to review, shown to barn staff only where the server says reviews are on.
export const INSTRUCTION_REVIEWS_ITEM = { to: "/care/instruction-reviews", label: "Changed instructions", icon: "clipboard" };

export function withInstructionReviews(sections, available, role) {
  if (!available || !sections.length || !INSTRUCTION_REVIEW_STAFF_ROLES.includes(role)) return sections;
  const found = ["Daily Work", "Operations", "Trainer"].map((label) => sections.findIndex((section) => section.label === label))
    .find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, INSTRUCTION_REVIEWS_ITEM] } : section));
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

// FF-16-R008: rider assessments, beside the Training Log, shown only where the
// server's rubric answers: the switch is on and the person is the barn's trainers
// or management. Only their menus hold the Training Log; staff do not see it
// (founder, 1 Nov).
export const RIDER_ASSESSMENTS_ITEM = { to: "/rider-assessments", label: "Rider assessments", icon: "clipboard" };
const hasTrainingLog = (section) => section.items.some((item) => item.to === "/training");

export function withRiderAssessments(sections, available) {
  if (!available) return sections;
  if (sections.some((section) => section.items.some((item) => item.to === RIDER_ASSESSMENTS_ITEM.to))) return sections;
  const at = sections.findIndex(hasTrainingLog);
  if (at < 0) return sections;
  return sections.map((section, i) => {
    if (i !== at) return section;
    const after = section.items.findIndex((item) => item.to === "/training") + 1;
    return { ...section, items: [...section.items.slice(0, after), RIDER_ASSESSMENTS_ITEM, ...section.items.slice(after)] };
  });
}

// FF-16-R002/R006: practice lists, beside the Training Log, for the people who keep them (core/practice_assignments
// _require_author: management and trainers; barn owners read the Training Log but don't keep these).
export const RIDER_PRACTICE_ROLES = ["admin", "barn_manager", "trainer"];
export const RIDER_PRACTICE_ITEM = { to: "/rider-practice", label: "Practice lists", icon: "clipboard" };

export function withRiderPractice(sections, available) {
  if (!available) return sections;
  if (sections.some((section) => section.items.some((item) => item.to === RIDER_PRACTICE_ITEM.to))) return sections;
  const at = sections.findIndex(hasTrainingLog);
  if (at < 0) return sections;
  return sections.map((section, i) => {
    if (i !== at) return section;
    const after = section.items.findIndex((item) => item.to === "/training") + 1;
    return { ...section, items: [...section.items.slice(0, after), RIDER_PRACTICE_ITEM, ...section.items.slice(after)] };
  });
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

// Expandable section headers (founder, 1 Nov 2026): selecting a header shows
// its options beneath it in an alternate approved colour. The three open
// choices are one constant each (founder question C21).
export const NAV_START_OPEN = "current";   // "current": only the current page's section; "all": every section
export const NAV_ONE_AT_A_TIME = false;    // true: opening a header closes the others
export const NAV_SUBMENU_TONE = "ice";     // "ice" (Ice Blue) or "glacier" (Glacier Silver Blue)
const SUBMENU_TONES = { ice: "bg-equine-ice", glacier: "bg-equine-glacier" };
const OPEN_KEY = "es.nav.open.v1";

export function navStorageKey(user) {
  return `${OPEN_KEY}:${user?.id || "anon"}:${user?.barn_id || "none"}`;
}

export function readOpenSections(key) {
  try {
    const raw = window.localStorage.getItem(key);
    const parsed = raw ? JSON.parse(raw) : null;
    return Array.isArray(parsed) ? parsed.filter((label) => typeof label === "string") : null;
  } catch {
    return null;   // blocked or unreadable storage: the default applies
  }
}

function writeOpenSections(key, labels) {
  try { window.localStorage.setItem(key, JSON.stringify(labels)); } catch { /* a convenience only */ }
}

// The headers open after selecting `label`. The current page's section stays
// open whatever is selected, so the current page is never hidden.
export function toggleSection(open, label, { current = null, oneAtATime = NAV_ONE_AT_A_TIME } = {}) {
  if (label === current) return open;
  if (open.includes(label)) return open.filter((l) => l !== label);
  return oneAtATime ? [label] : [...open, label];
}

const slug = (label) => label.toLowerCase().replace(/[^a-z]+/g, "-").replace(/^-|-$/g, "");

export default function Sidebar({ onNavigate }) {
  const { user } = useAuth();
  const canReview = REVIEW_ROLES.includes(user?.role);
  const [pendingCount, setPendingCount] = useState(0);
  const arrivals = useArrivalsAvailable(ARRIVAL_ROLES.includes(user?.role));
  const groupVisits = useGroupVisitsAvailable(
    [...GROUP_VISIT_MANAGEMENT_ROLES, ...GROUP_VISIT_OWNER_SIDE_ROLES].includes(user?.role));
  const navSections = getRoleNavigation(user);
  const trainingEvents = useTrainingEventsAvailable(TRAINING_EVENT_ROLES.includes(user?.role));
  const maintenance = useMaintenanceCapabilities(MAINTENANCE_ROLES.includes(user?.role));
  const riderAssessments = useRiderAssessmentsAvailable(navSections.some(hasTrainingLog));
  const directoryAllowed = canBrowseRiderDirectory(user);
  const practiceAvailable = useRiderPracticeAvailable(directoryAllowed);
  const riderPractice = practiceAvailable && RIDER_PRACTICE_ROLES.includes(user?.role);
  const instructionReviews = useInstructionReviewsAvailable(INSTRUCTION_REVIEW_STAFF_ROLES.includes(user?.role));
  const riderOwnsHorse = useRiderOwnsHorse(user?.role === "rider");
  const sections = withRiderHorses(withInstructionReviews(withGroupVisits(withRiderPractice(withRiderAssessments(
    withMaintenance(withTrainingEvents(withArrivals(navSections, arrivals), trainingEvents), Boolean(maintenance?.enabled)), riderAssessments), riderPractice),
    groupVisits, user?.role), instructionReviews, user?.role), riderOwnsHorse);
  const shownSections = practiceAvailable && directoryAllowed
    ? sections.map((section, index) => index === 0 ? { ...section, items: [...section.items,
      { to: "/rider-profiles", label: "Rider profiles", icon: "profile" }] } : section)
    : sections;
  const { pathname, key: locationKey } = useLocation();
  const navigationType = useNavigationType();
  const estimateReviews = useEstimateReviewLink(user, pathname);
  const activeItem = activeNavigationItem(shownSections.flatMap(section => section.items), pathname);

  const currentSection = shownSections.find((section) => section.items.includes(activeItem))?.label || null;
  const storageKey = navStorageKey(user);
  const defaultOpen = useCallback(() => (NAV_START_OPEN === "all" ? shownSections.map((s) => s.label) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [storageKey]);
  const [openSections, setOpenSections] = useState(() => readOpenSections(storageKey) ?? defaultOpen());
  useEffect(() => { setOpenSections(readOpenSections(storageKey) ?? defaultOpen()); }, [storageKey, defaultOpen]);
  const headerRefs = useRef({});
  const returnFocus = useRef(new Map());
  useLayoutEffect(() => {
    if (onNavigate || navigationType !== "POP") return;
    const origin = returnFocus.current.get(locationKey);
    if (origin?.scope !== storageKey) return;
    const link = origin.link;
    if (link.isConnected && !link.closest("[hidden]")) link.focus();
    else headerRefs.current[origin.section]?.focus();
  }, [locationKey, navigationType, onNavigate, storageKey]);

  const panelRefs = useRef({});
  const justOpened = useRef(null);
  // A header opened near the bottom (the mobile drawer) brings its options into view; no timer is left behind.
  useEffect(() => {
    if (!justOpened.current) return;
    panelRefs.current[justOpened.current]?.scrollIntoView?.({ block: "nearest" });
    justOpened.current = null;
  }, [openSections]);
  const isOpen = (label) => label === currentSection || openSections.includes(label);
  const toggle = (label) => {
    const next = toggleSection(openSections, label, { current: currentSection });
    if (next === openSections) return;
    setOpenSections(next);
    writeOpenSections(storageKey, next);
    if (next.includes(label)) justOpened.current = label;
  };
  const closeFromPanel = (event, label) => {
    if (event.key !== "Escape") return;
    // In the mobile drawer Escape closes the drawer itself (its dialog listens first); the section stays as it was.
    if (event.currentTarget.closest('[role="dialog"]')) return;
    if (label !== currentSection) toggle(label);
    headerRefs.current[label]?.focus();
  };
  const tone = SUBMENU_TONES[NAV_SUBMENU_TONE] || SUBMENU_TONES.ice;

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
    <aside className="h-full w-[290px] bg-equine-navy border-r border-equine-navyDeep flex flex-col text-equine-lavender" data-testid="sidebar">
      {/* Header */}
      <div className="px-6 pt-7 pb-5 border-b border-white/[0.08]" style={{ paddingTop: "max(1.75rem, env(safe-area-inset-top))" }}>
        <Logo onNavy />
      </div>

      {/* Nav sections */}
      <nav className="flex-1 overflow-y-auto scrollbar-luxe py-4 px-3">
        {shownSections.map((sec, si) => {
          const open = isOpen(sec.label);
          const current = sec.label === currentSection;
          const panelId = `nav-section-${slug(sec.label)}`;
          return (
          <div key={sec.label} className={si > 0 ? "mt-1.5" : ""}>
            <h2 className="m-0">
              <button
                type="button"
                ref={(el) => { headerRefs.current[sec.label] = el; }}
                aria-expanded={open}
                aria-controls={panelId}
                onClick={() => toggle(sec.label)}
                data-testid={`${panelId}-header`}
                className={`nav-section-header w-full flex items-center justify-between gap-2 px-3 py-2.5 rounded-xl tap-44 text-left text-[12.5px] font-medium tracking-[0.12em] uppercase text-brand-frost focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-lilac ${open ? "bg-white/[0.08]" : "hover:bg-white/[0.04]"}`}
              >
                <span>{sec.label}{current && <span className="sr-only"> (current section)</span>}</span>
                <ChevronDown aria-hidden="true" strokeWidth={1.75} className={`w-4 h-4 shrink-0 motion-safe:transition-transform ${open ? "rotate-180" : ""}`} />
              </button>
            </h2>
            <ul
              id={panelId}
              hidden={!open}
              ref={(el) => { panelRefs.current[sec.label] = el; }}
              role="list"
              onKeyDown={(event) => closeFromPanel(event, sec.label)}
              data-testid={`${panelId}-panel`}
              className={`list-none mt-1 mb-2 mx-1 p-1.5 rounded-xl ${tone} space-y-0.5`}
            >
            {sec.items.map((item) => {
              const Icon = ICONS[item.icon] || LayoutDashboard;
              const isActive = item === activeItem;
              return (
                <li key={`${sec.label}:${item.label}:${item.to}`}>
                <Link
                  key={`${sec.label}:${item.label}:${item.to}`}
                  to={item.to}
                  aria-current={isActive ? "page" : undefined}
                  onClick={(event) => {
                    if (onNavigate) {
                      onNavigate();
                      return;
                    }
                    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
                    returnFocus.current.set(locationKey, { link: event.currentTarget, section: sec.label, scope: storageKey });
                  }}
                  data-testid={`nav-${item.label.toLowerCase().replace(/[^a-z]+/g, '-')}`}
                  className={
                    `relative group flex items-center gap-3.5 px-3.5 py-2.5 rounded-lg transition-colors duration-200 tap-44 focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-navy ${
                      isActive
                        ? "nav-active-rail nav-active-rail-on-submenu bg-white/70 text-equine-navy font-semibold border border-equine-navy/15"
                        : "text-equine-ink hover:bg-white/50 border border-transparent"
                    }`
                  }
                >
                      <Icon strokeWidth={1.5} className={`w-[18px] h-[18px] text-equine-navy ${isActive ? "" : "opacity-80 group-hover:opacity-100"}`} />
                      <span className="text-[13.5px] tracking-wide flex-1">{item.label}</span>
                      {item.reviewBadge && pendingCount > 0 && (
                        <span
                          data-testid="review-queue-badge"
                          className="min-w-[18px] h-[18px] px-1.5 rounded-full bg-equine-lavender text-equine-navy text-[10.5px] font-semibold flex items-center justify-center"
                        >
                          {pendingCount > 9 ? "9+" : pendingCount}
                        </span>
                      )}
                      {isActive && <span className="w-1.5 h-1.5 rounded-full bg-equine-navy" aria-hidden="true" />}
                </Link>
                </li>
              );
            })}
            </ul>
          </div>
          );
        })}
        {estimateReviews && <Link to="/estimate-reviews" onClick={onNavigate}
          className="block px-3 py-3 text-equine-ivory" aria-current={pathname === "/estimate-reviews" ? "page" : undefined}>
          Estimate reviews</Link>}
      </nav>

      <div className="px-3 pb-5 pt-4 border-t border-white/[0.08]">
        <ProfileMenu onNavigate={onNavigate} />
      </div>
    </aside>
  );
}
