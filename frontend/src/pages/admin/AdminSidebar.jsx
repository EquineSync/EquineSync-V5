import React, { useEffect, useRef, useState } from "react";
import { NavLink, Link, useLocation } from "react-router-dom";
import { ShieldAlert, Activity, ArrowLeftRight, BadgeCheck, BarChart3, Bell, Building2, CreditCard, Heart, KeyRound, LayoutDashboard, LifeBuoy, Menu, Plug, Radio, Receipt, ScrollText, Search, Settings, ShieldCheck, Users, X } from "lucide-react";
import { canSeeAdminSection, getPlatformRole } from "../../lib/permissions";
import { activeBarn, api } from "../../lib/api";

// 13 Oct 2026: leaving the portal means working in a barn. Without a chosen
// barn the landing resolver hands a platform admin straight back here, so the
// link records the home barn as the choice (an earlier choice is kept).
const homeBarnId = (user) => (Array.isArray(user?.barns) ? user.barns.find((b) => b.home)?.barn_id : null) || user?.barn_id || null;
export const chooseBarnBeforeLeaving = (user) => {
  if (!activeBarn.get()) activeBarn.set(homeBarnId(user));
};

// Section key → icon + label + route. Order matches the master spec.
// Paths are namespaced under /admin/portal/* so the platform portal
// never shadows the legacy barn-admin pages at /admin/billing
// (Phase 15.E) and /admin/review-queue (Phase 13). The collision-free
// invariant is asserted by tests/test_admin_portal_admin1.py.
const NAV = [
  { key: "dashboard",     label: "Dashboard",     path: "/admin/portal/dashboard",     Icon: LayoutDashboard },
  { key: "users",         label: "Users",         path: "/admin/portal/users",         Icon: Users },
  { key: "platform_roles", label: "Platform roles", path: "/admin/portal/platform-roles", Icon: KeyRound },
  { key: "emergency_access", label: "Emergency access", path: "/admin/portal/emergency-access", Icon: ShieldAlert },
  { key: "facilities",    label: "Facilities",    path: "/admin/portal/facilities",    Icon: Building2 },
  { key: "horses",        label: "Horses",        path: "/admin/portal/horses",        Icon: Heart },
  { key: "approvals",     label: "Approvals",     path: "/admin/portal/approvals",     Icon: ShieldCheck },
  { key: "credentials",   label: "Credentials",   path: "/admin/portal/credentials",   Icon: BadgeCheck },
  { key: "subscriptions", label: "Subscriptions", path: "/admin/portal/subscriptions", Icon: CreditCard },
  { key: "billing",       label: "Billing",       path: "/admin/portal/billing",       Icon: Receipt },
  { key: "permissions",   label: "Permissions",   path: "/admin/portal/permissions",   Icon: KeyRound },
  { key: "support",       label: "Support",       path: "/admin/portal/support",       Icon: LifeBuoy },
  { key: "alerts",        label: "Alerts",        path: "/admin/portal/alerts",        Icon: Bell },
  { key: "reports",       label: "Reports",       path: "/admin/portal/reports",       Icon: BarChart3 },
  { key: "integrations",  label: "Integrations",  path: "/admin/portal/integrations",  Icon: Plug },
  { key: "settings",      label: "Settings",      path: "/admin/portal/settings",      Icon: Settings },
  { key: "audit_logs",    label: "Audit Logs",    path: "/admin/portal/audit-logs",    Icon: ScrollText },
  // FD-2026-09-09-31 — assist any account; feature usability insight.
  { key: "assist",        label: "Assist",        path: "/admin/portal/assist",        Icon: Search },
  { key: "features",      label: "Features",      path: "/admin/portal/features",      Icon: Activity },
  // FF-01-R008 clause 3: the Sentry, SMS and push proofs, under the portal's own header.
  { key: "monitoring_proof", label: "Monitoring Proof", path: "/admin/portal/monitoring-proof", Icon: Radio },
];

const ROLE_LABEL = {
  super_admin: "Super Admin",
  platform_admin: "Platform Admin",
  support_admin: "Support Admin",
  billing_admin: "Billing Admin",
  read_only_auditor: "Read-only Auditor",
};

// FF-42-R006: an overdue emergency access review shows wherever a super admin is in the portal, not only on the bell.
// The screen sends each list it reads here, so a review recorded there clears this straight away.
export const GRANTS_EVENT = "emergency-access:grants";
export const overdueReviews = (grants, now = new Date()) =>
  (grants || []).filter((g) => g.review_status === "pending" && new Date(g.review_due_at) < now).length;

function useOverdueReviews(user) {
  const { pathname } = useLocation();
  const [overdue, setOverdue] = useState(0);
  const reading = useRef(0);
  const allowed = canSeeAdminSection(user, "emergency_access");
  useEffect(() => {
    if (!allowed) return undefined;
    const current = ++reading.current;
    api.get("/admin/break-glass/grants").then((r) => { if (current === reading.current) setOverdue(overdueReviews(r.data.items)); })
      .catch((error) => {   // switched off here means nothing to show; a failed read says nothing, so what's shown stays
        if (current === reading.current && error?.response?.status === 404) setOverdue(0);
      });
    return () => { reading.current += 1; };
  }, [allowed, pathname]);
  useEffect(() => {
    if (!allowed) return undefined;
    const read = (event) => { reading.current += 1; setOverdue(overdueReviews(event.detail)); };
    window.addEventListener(GRANTS_EVENT, read);
    return () => window.removeEventListener(GRANTS_EVENT, read);
  }, [allowed]);
  return overdue;
}

export default function AdminSidebar({ user }) {
  const [open, setOpen] = useState(false);
  const platformRole = getPlatformRole(user);
  const overdue = useOverdueReviews(user);

  const items = NAV.filter((n) => canSeeAdminSection(user, n.key));

  return (
    <>
      {/* Mobile toggle */}
      <button
        type="button"
        className="md:hidden fixed top-3 left-3 z-50 inline-flex items-center justify-center w-10 h-10 rounded-lg bg-equinesync-darkLift text-equinesync-onDark shadow"
        onClick={() => setOpen((o) => !o)}
        data-testid="admin-sidebar-toggle"
        aria-label={overdue > 0 ? `Toggle admin navigation, ${overdue} overdue ${overdue === 1 ? "review" : "reviews"}` : "Toggle admin navigation"}
      >
        {open ? <X className="w-5 h-5" /> : <Menu className="w-5 h-5" />}
        {overdue > 0 && <span className="absolute -top-1 -right-1 w-3 h-3 rounded-full bg-equinesync-lilac" data-testid="admin-sidebar-toggle-overdue" />}
      </button>

      {/* Backdrop on mobile when open */}
      {open && (
        <div
          className="fixed inset-0 z-30 bg-equinesync-dark/40 md:hidden"
          onClick={() => setOpen(false)}
        />
      )}

      <aside
        data-testid="admin-sidebar"
        className={`fixed md:static top-0 left-0 h-full md:h-auto md:min-h-screen w-72 bg-equinesync-dark text-equinesync-onDark flex flex-col z-40 transform ${
          open ? "translate-x-0" : "-translate-x-full"
        } md:translate-x-0 transition-transform duration-200`}
      >
        {/* Brand block */}
        <div className="px-6 pt-7 pb-5 border-b border-white/5">
          <div className="text-[14px] tracking-[0.32em] text-equinesync-lilac">
            EquineSync
          </div>
          <div className="font-display text-xl tracking-tight text-equinesync-onDark mt-1">
            EquineSync Admin
          </div>
        </div>

        {/* Nav */}
        <nav className="flex-1 overflow-y-auto py-4 px-3 space-y-0.5" data-testid="admin-sidebar-nav">
          {items.map(({ key, label, path, Icon }) => (
            <NavLink
              key={key}
              to={path}
              data-testid={`admin-nav-${key}`}
              onClick={() => setOpen(false)}
              className={({ isActive }) =>
                `flex items-center gap-3 px-3 py-2.5 rounded-lg text-[14px] tracking-wide transition-colors ${
                  isActive
                    ? "bg-equinesync-darkLift text-equinesync-onDark"
                    : "text-equinesync-onDark/65 hover:text-equinesync-onDark hover:bg-equinesync-darkLift/60"
                }`
              }
            >
              <Icon className="w-4 h-4 flex-shrink-0" strokeWidth={1.6} />
              <span>{label}</span>
              {key === "emergency_access" && overdue > 0 && (
                <span className="ml-auto rounded-full bg-equinesync-lilac text-equinesync-onLilac px-2 py-0.5 text-[14px] font-medium" data-testid="admin-nav-emergency-overdue"
                  aria-label={`${overdue} overdue ${overdue === 1 ? "review" : "reviews"}`}>{overdue}</span>
              )}
            </NavLink>
          ))}
        </nav>

        {/* Footer — back to app + role pill */}
        <div className="px-3 pb-5 pt-3 border-t border-white/5 space-y-2">
          <Link
            to="/dashboard"
            onClick={() => chooseBarnBeforeLeaving(user)}
            data-testid="admin-back-to-app"
            className="flex items-center gap-2 text-[14px] tracking-wide text-equinesync-lilac hover:text-equinesync-onDark px-3 py-2 rounded-lg hover:bg-equinesync-darkLift/40"
          >
            <ArrowLeftRight className="w-3.5 h-3.5" />
            <span>Back to EquineSync</span>
          </Link>
          <div
            data-testid="admin-platform-role-pill"
            className="px-3 py-2 rounded-lg bg-equinesync-darkLift/60 text-[14px] tracking-[0.18em] uppercase text-equinesync-lilac"
          >
            {ROLE_LABEL[platformRole] || platformRole || "—"}
          </div>
        </div>
      </aside>
    </>
  );
}
