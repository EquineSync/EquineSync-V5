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
import { activeNavigationItem } from "../lib/navigationItems";
import { useSidebarNavigation } from "./useSidebarNavigation";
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

// The review queue's waiting count: the owner-update roles of lib/permissions (ownerUpdates), restated here because the
// menu reads no permission groups (test_build_next_13b_role_navigation). B12: a Barn Owner included.
const REVIEW_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];
export {
  ARRIVALS_ITEM, GROUP_VISITS_ITEM, OWNER_GROUP_VISITS_ITEM, INSTRUCTION_REVIEWS_ITEM,
  TRAINING_EVENTS_ITEM, RIDER_ASSESSMENTS_ITEM, RIDER_PRACTICE_ROLES, RIDER_PRACTICE_ITEM,
  MAINTENANCE_ITEM, withArrivals, withGroupVisits, withInstructionReviews,
  withTrainingEvents, withRiderAssessments, withRiderPractice, withMaintenance,
} from "./useSidebarNavigation";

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

export default function Sidebar({ navigation, onNavigate }) {
  if (navigation) return <SidebarView navigation={navigation} onNavigate={onNavigate} />;
  return <SidebarWithNavigation onNavigate={onNavigate} />;
}

function SidebarWithNavigation({ onNavigate }) {
  const { user } = useAuth();
  const { pathname } = useLocation();
  const navigation = useSidebarNavigation(user, pathname);
  return <SidebarView navigation={navigation} onNavigate={onNavigate} />;
}

function SidebarView({ navigation, onNavigate }) {
  const { user } = useAuth();
  const canReview = REVIEW_ROLES.includes(user?.role);
  const [pendingCount, setPendingCount] = useState(0);
  const { pathname, key: locationKey } = useLocation();
  const navigationType = useNavigationType();
  const { shownSections, estimateReviews } = navigation;
  const activeItem = activeNavigationItem(shownSections.flatMap(section => section.items), pathname);

  const currentSection = shownSections.find((section) => section.items.includes(activeItem))?.label || null;
  const storageKey = navStorageKey(user);
  const defaultOpen = useCallback(() => (NAV_START_OPEN === "all" ? shownSections.map((s) => s.label) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [storageKey]);
  const [openSections, setOpenSections] = useState(() => readOpenSections(storageKey) ?? defaultOpen());
  useEffect(() => { setOpenSections(readOpenSections(storageKey) ?? defaultOpen()); }, [storageKey, defaultOpen]);
  const headerRefs = useRef({});
  const pendingOrigin = useRef(null);
  const previousLocationKey = useRef(locationKey);
  const returnFocus = useRef(new Map());
  useLayoutEffect(() => {
    const previousKey = previousLocationKey.current;
    previousLocationKey.current = locationKey;
    if (onNavigate || previousKey === locationKey) return;

    const pending = pendingOrigin.current;
    pendingOrigin.current = null;
    if (navigationType === "PUSH" && pending?.from === previousKey &&
        pending.destination === pathname && pending.scope === storageKey) {
      returnFocus.current.set(locationKey, pending);
    }
    if (navigationType !== "POP") return;
    const origin = returnFocus.current.get(previousKey);
    if (origin?.from !== locationKey || origin.scope !== storageKey) return;
    // Forward can revisit this same destination entry before the next Back.
    if (origin.link.isConnected && !origin.link.closest("[hidden]")) origin.link.focus();
    else headerRefs.current[origin.section]?.focus();
  }, [locationKey, navigationType, onNavigate, pathname, storageKey]);

  const followSidebarLink = (event, destination, section) => {
    if (onNavigate) {
      onNavigate();
      return;
    }
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    pendingOrigin.current = {
      from: locationKey, destination, link: event.currentTarget, section, scope: storageKey,
    };
  };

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
      // #1888 item 4: only the waiting updates the server says this person may approve.
      .then((r) => setPendingCount(Array.isArray(r.data) ? r.data.filter((u) => u?.may_publish === true).length : 0))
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
                  onClick={(event) => followSidebarLink(event, item.to, sec.label)}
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
        {estimateReviews && <Link to="/estimate-reviews" onClick={(event) => followSidebarLink(event, "/estimate-reviews")}
          className="block px-3 py-3 text-equine-ivory" aria-current={pathname === "/estimate-reviews" ? "page" : undefined}>
          Estimate reviews</Link>}
      </nav>

      <div className="px-3 pb-5 pt-4 border-t border-white/[0.08]">
        <ProfileMenu onNavigate={onNavigate} />
      </div>
    </aside>
  );
}
