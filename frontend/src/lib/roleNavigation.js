import { isBillingPayer, isMinorAccount, riderAgeUnknown } from "./billingAccess";
import { isPlatformAdmin } from "./permissions";
import { DASHBOARD_PATHS, SERVICE_PROVIDER_ROLES, SETUP_ROUTE } from "./roleLanding";
import { platformDashboardFirst } from "./roleLanding";

const dashboardFor = (profile) => DASHBOARD_PATHS[profile] || "/dashboard";

const item = (to, label, icon, extra = {}) => ({ to, label, icon, ...extra });
export const FINANCIAL_DASHBOARD_ROUTE = "/financial-dashboard";

export const PLATFORM_NAVIGATION = [
  {
    label: "Platform",
    items: [
      item("/admin/portal/dashboard", "Admin Portal", "shield"),
      item("/admin/portal/users", "Users", "users"),
      item("/admin/portal/facilities", "Facilities", "facility"),
      item("/admin/portal/billing", "Platform Billing", "billing"),
    ],
  },
  {
    label: "Account",
    items: [item("/admin/portal/settings", "Profile", "settings")],
  },
];

export const FACILITY_ADMIN_NAVIGATION = [
  {
    label: "Facility Admin",
    items: [
      item(DASHBOARD_PATHS.facility, "Home", "dashboard", { end: true }),
      item(SETUP_ROUTE, "Setup", "sparkles"),
      item("/horses", "Horses", "horse"),
      item("/rider-profile-links", "Rider profile links", "profile"),
      item("/training", "Training Sessions", "training"),
      item("/owners", "Owners", "users"),
      item("/riders", "Riders", "profile"),
      item("/staff", "Staff", "team"),
      item("/time-clock", "Time Clock", "tasks"),
      item("/handoff-reports", "Shift Handoffs", "documents"),
      item("/add-people", "Add People", "users"),
      item("/horse-moves", "Move a Horse", "horse"),
      item("/horse-transfers", "Horse Transfers", "horse"),
      item("/arena-schedule", "Barn Calendar", "calendar"),
      item("/barn-locations", "Barn Board", "map"),
      item("/stall-map", "Stalls & Locations", "map"),
      item("/incidents", "Incidents", "shield"),
      item("/today", "Today's Tasks", "tasks"),
      item("/my-work", "My Tasks", "clipboard"),
      item("/community-help", "Community Help", "clipboard"),
    ],
  },
  {
    label: "Business",
    items: [
      item("/billing", "Billing", "billing"),
      // FF-37-R009 PR A: the page has been live for the financial roles (App.js, ROLE_GROUPS.financial); now it is linked.
      item(FINANCIAL_DASHBOARD_ROUTE, "Financial Dashboard", "reports"),
      item("/lesson-packages", "Lesson Packages", "calendar"),
      item("/forms-signatures", "Forms & Signatures", "documents"),
      item("/inventory", "Inventory", "clipboard"),
      item("/reports", "Reports & Downloads", "reports"),
      item("/ai-automation", "AI Assistant", "sparkles"),
      item("/settings", "Facility Settings", "settings"),
      item("/messaging", "Messages", "messages"),
      item("/support", "Support", "support"),
    ],
  },
];

export const MANAGER_NAVIGATION = [
  {
    label: "Manager",
    items: [
      item(DASHBOARD_PATHS.manager, "Home", "dashboard", { end: true }),
      item(SETUP_ROUTE, "Setup", "sparkles"),
      item("/today", "Today's Tasks", "tasks"),
      item("/my-work", "My Tasks", "clipboard"),
      item("/horses", "Horses", "horse"),
      item("/owners", "Owners", "users"),
      item("/rider-profile-links", "Rider profile links", "profile"),
      item("/training", "Training Sessions", "training"),
      item("/staff", "Staff", "team"),
      item("/time-clock", "Time Clock", "tasks"),
      item("/handoff-reports", "Shift Handoffs", "documents"),
      item("/add-people", "Add People", "users"),
      item("/horse-moves", "Move a Horse", "horse"),
      item("/horse-transfers", "Horse Transfers", "horse"),
      item("/arena-schedule", "Barn Calendar", "calendar"),
      item("/health", "Health Overview", "health"),
      item("/incidents", "Incidents", "shield"),
      item("/review-queue", "Pending Owner Updates", "requests", { reviewBadge: true }),
      item("/community-help", "Community Help", "clipboard"),
    ],
  },
  {
    label: "Operations",
    items: [
      item("/barn-locations", "Barn Board", "map"),
      item("/stall-map", "Stalls & Locations", "map"),
      item("/inventory", "Inventory", "clipboard"),
      item("/billing", "Billing", "billing"),
      item(FINANCIAL_DASHBOARD_ROUTE, "Financial Dashboard", "reports"),
      item("/forms-signatures", "Forms & Signatures", "documents"),
      item("/lesson-packages", "Lesson Packages", "calendar"),
      item("/reports", "Reports & Downloads", "reports"),
      item("/messaging", "Messages", "messages"),
      item("/ai-automation", "AI Assistant", "sparkles"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const TRAINER_NAVIGATION = [
  {
    label: "Trainer",
    items: [
      item(DASHBOARD_PATHS.trainer, "Home", "dashboard", { end: true }),
      item("/today", "Today's Tasks", "tasks"),
      item("/my-work", "My Tasks", "clipboard"),
      item("/horses", "Horses", "horse"),
      item("/rider-profile-links", "Rider profile links", "profile"),
      item("/training", "Training Sessions", "training"),
      item("/add-people", "Add People", "users"),
      item("/horse-moves", "Move a Horse", "horse"),
      item("/arena-schedule", "Barn Calendar", "calendar"),
      item("/health", "Health Overview", "health"),
      item("/incidents", "Incidents", "shield"),
      item("/review-queue", "Pending Owner Updates", "requests", { reviewBadge: true }),
      item("/community-help", "Community Help", "clipboard"),
    ],
  },
  {
    label: "Program",
    items: [
      item("/barn-locations", "Barn Board", "map"),
      // No reports item here: /reports is the barn-management reports page
      // (barn:manage on the backend, ROLE_GROUPS.admin on the route), so the
      // link answered 403 for trainers. A trainer reports surface is future work.
      item("/messaging", "Messages", "messages"),
      item("/ai-automation", "AI Assistant", "sparkles"),
      item("/billing/subscription", "Membership", "billing"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const BARN_OWNER_NAVIGATION = [
  {
    label: "Facility",
    items: [
      item(DASHBOARD_PATHS.facility, "Home", "dashboard", { end: true }),
      item(SETUP_ROUTE, "Setup", "sparkles"),
      item("/horses", "Horses", "horse"),
      item("/rider-profile-links", "Rider profile links", "profile"),
      item("/training", "Training Sessions", "training"),
      item("/owners", "Owners", "users"),
      item("/riders", "Riders", "profile"),
      item("/time-clock", "Time Clock", "tasks"),
      item("/handoff-reports", "Shift Handoffs", "documents"),
      item("/add-people", "Add People", "users"),
      item("/horse-moves", "Move a Horse", "horse"),
      item("/lesson-packages", "Lesson Packages", "calendar"),
      item("/today", "Today's Tasks", "tasks"),
      item("/incidents", "Incidents", "shield"),
      // B12: a Barn Owner reviews and publishes ordinary owner updates in the active barn (ROLE_GROUPS.ownerUpdates).
      item("/review-queue", "Pending Owner Updates", "requests", { reviewBadge: true }),
      item("/barn-locations", "Barn Board", "map"),
      item("/stall-map", "Stalls & Locations", "map"),
      item("/arena-schedule", "Barn Calendar", "calendar"),
      item("/inventory", "Inventory", "clipboard"),
      item("/equipment", "Equipment", "facility"),
      item("/reports", "Reports & Downloads", "reports"),
      item(FINANCIAL_DASHBOARD_ROUTE, "Financial Dashboard", "reports"),
      item("/forms-signatures", "Forms & Signatures", "documents"),
      item("/messaging", "Messages", "messages"),
      item("/community-help", "Community Help", "clipboard"),
      item("/ai-automation", "AI Assistant", "sparkles"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const STAFF_NAVIGATION = [
  {
    label: "Daily Work",
    items: [
      item(DASHBOARD_PATHS.staff, "Today", "tasks", { end: true }),
      item("/my-work", "My Tasks", "clipboard"),
      item("/today", "Horse Checks", "health"),
      item("/incidents", "Incidents", "shield"),
      item("/horses", "Horse List", "horse"),
      item("/today", "Facility Checks", "facility"),
      item("/messaging", "Messages", "messages"),
      item("/today", "Shift Notes", "documents"),
      item("/ai-automation", "AI Assistant", "sparkles"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const OWNER_NAVIGATION = [
  {
    label: "My Horse",
    items: [
      item("/my-horses", "My Horses", "heart", { end: true }),
      item("/my-horses/care", "Daily Care", "health"),
      item("/arena-schedule", "Barn Calendar", "calendar"),
      item("/barn-locations", "Barn Board", "map"),
      item("/my-lessons", "My Lessons", "training"),
      item("/my-horses/training", "Training Notes", "training"),
      item("/my-horses/health", "Health", "health"),
      item("/my-horses/requests", "Requests", "requests"),
      // F-27-5 (1 Oct 2026): the owner's invoices, Pay flow, provider invoices
      // and client requests live on the Owner Portal, not the dashboard.
      item("/owner-portal", "Billing", "billing"),
      item("/lesson-packages", "Lesson Packages", "calendar"),
      item("/community-help", "Community Help", "clipboard"),
      item("/owner-documents", "Documents", "documents"),
      item("/horse-moves", "Move a Horse", "horse"),
      item("/horse-transfers", "Horse Transfers", "horse"),
      item("/ai-automation", "AI Assistant", "sparkles"),
      item("/messaging", "Messages", "messages"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const INDIVIDUAL_OWNER_NAVIGATION = [
  {
    label: "My Horse",
    items: [
      item("/my-horses", "My Horses", "heart", { end: true }),
      item("/my-horses/care", "Daily Care", "health"),
      item("/my-horses/training", "Training Notes", "training"),
      item("/my-horses/health", "Health", "health"),
      item(dashboardFor("owner"), "Schedule", "calendar"),
      item("/my-lessons", "My Lessons", "training"),
      item("/my-horses/requests", "Requests", "requests"),
      item("/billing/subscription", "Membership", "billing"),
      item("/community-help", "Community Help", "clipboard"),
      item("/owner-documents", "Documents", "documents"),
      item("/horse-transfers", "Horse Transfers", "horse"),   // a new owner may have no horse yet to reach it from
      item("/ai-automation", "AI Assistant", "sparkles"),
      item("/messaging", "Messages", "messages"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const GUARDIAN_NAVIGATION = [
  {
    label: "Guardian",
    items: [
      item("/my-lessons", "Rider Overview", "profile", { end: true }),
      item("/my-lessons", "Schedule", "calendar"),
      item("/barn-locations", "Barn Board", "map"),
      item(dashboardFor("guardian"), "Progress Notes", "documents"),
      // A guardian's ward's horses are on the Owner Portal too (founder C83: the guardian decides for them).
      item("/owner-portal", "My horses", "heart"),
      // Founder C104: a minor's horse is moved or transferred by their guardian's acts.
      item("/horse-moves", "Move a Horse", "horse"),
      item("/horse-transfers", "Horse Transfers", "horse"),
      // FD-2026-10-02-41: a parent is a payer; their invoices and Pay flow are
      // on the Owner Portal.
      item("/owner-portal", "Billing", "billing"),
      item("/lesson-packages", "Lesson Packages", "calendar"),
      item("/owner-documents", "Documents", "documents"),
      item(dashboardFor("guardian"), "Requests", "requests"),
      item("/community-help", "Community Help", "clipboard"),
      item(dashboardFor("guardian"), "Emergency Info", "alert"),
      item("/messaging", "Messages", "messages"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const RIDER_NAVIGATION = [
  {
    label: "Rider",
    items: [
      item(dashboardFor("rider"), "Home", "dashboard", { end: true }),
      item("/my-lessons", "Schedule", "calendar"),
      item("/my-lessons", "Lessons", "training"),
      item(dashboardFor("rider"), "Progress Notes", "documents"),
      item(dashboardFor("rider"), "Goals", "sparkles"),
      item(dashboardFor("rider"), "Requests", "requests"),
      item("/community-help", "Community Help", "clipboard"),
      item(dashboardFor("rider"), "Barn Announcements", "messages"),
      item("/owner-documents", "Documents", "documents"),
      item("/messaging", "Messages", "messages"),
      item("/billing/subscription", "Membership", "billing"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const DEFAULT_NAVIGATION = [
  {
    label: "Account",
    items: [
      item("/dashboard", "Home", "dashboard", { end: true }),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const SERVICE_PROVIDER_NAVIGATION = [
  {
    label: "Provider",
    items: [
      item(DASHBOARD_PATHS.serviceProvider, "Home", "dashboard", { end: true }),
      item(DASHBOARD_PATHS.serviceProvider, "Appointments", "calendar"),
      item(DASHBOARD_PATHS.serviceProvider, "Shared Horses", "horse"),
      item("/billing/subscription", "Membership", "billing"),
      item("/settings", "Settings", "settings"),
      item("/support", "Support", "support"),
    ],
  },
];

export const isIndividualOwnerNavigation = (user) => {
  const markers = [
    user?.customer_type,
    user?.account_type,
    user?.subscription_customer_type,
    user?.membership_tier,
    user?.plan_code,
    user?.subscription_plan_code,
  ].map((v) => String(v || "").toLowerCase());

  if (markers.some((v) => ["individual_owner", "private_owner_plus"].includes(v))) {
    return true;
  }
  return !user?.barn_id && !user?.facility_id;
};

const barnNavigation = (user) => {

  const role = String(user?.role || "").toLowerCase();

  if (role === "admin") return FACILITY_ADMIN_NAVIGATION;
  if (role === "barn_owner") return BARN_OWNER_NAVIGATION;
  if (role === "barn_manager") return MANAGER_NAVIGATION;
  if (role === "trainer") return TRAINER_NAVIGATION;
  if (role === "groom" || role === "working_student") return STAFF_NAVIGATION;
  if (role === "parent") return GUARDIAN_NAVIGATION;
  if (role === "rider") return RIDER_NAVIGATION;
  if (SERVICE_PROVIDER_ROLES.includes(role)) return SERVICE_PROVIDER_NAVIGATION;
  if (role === "horse_owner") {
    return isIndividualOwnerNavigation(user) ? INDIVIDUAL_OWNER_NAVIGATION : OWNER_NAVIGATION;
  }

  return DEFAULT_NAVIGATION;
};

// 13 Oct 2026 (FD-50 follow-up): a platform admin sees the platform menu only
// while no barn has been chosen in the switcher. Working in a chosen barn they
// get that barn role's menu, with the Admin Portal one item away.
export const PLATFORM_RETURN_SECTION = {
  label: "Platform",
  items: [item("/admin/portal/dashboard", "Admin Portal", "shield")],
};

const withoutFinancialNavigation = (nav) => nav.map((section) => ({ ...section, items: section.items.filter((entry) =>
  entry.icon !== "billing" && entry.to !== "/lesson-packages" && !entry.to.startsWith("/billing")
  && entry.to !== FINANCIAL_DASHBOARD_ROUTE)   // the page refuses a minor account (FinancialDashboard.jsx)
})).filter((section) => section.items.length);

export const getRoleNavigation = (user) => {
  if (platformDashboardFirst(user)) return isMinorAccount(user) ? withoutFinancialNavigation(PLATFORM_NAVIGATION) : PLATFORM_NAVIGATION;
  let nav = barnNavigation(user);
  // Minor status wins over a role's static menu, including manager/owner
  // roles. Skipping adult additions alone still leaves their Billing links.
  if (isMinorAccount(user)) {
    return withoutFinancialNavigation(nav);
  }
  // A rider whose age is not on record loses the Membership link and nothing else (lib/billingAccess.riderAgeUnknown).
  if (riderAgeUnknown(user)) {
    nav = nav.map((section) => ({ ...section, items: section.items.filter((entry) => entry.to !== "/billing/subscription") }))
      .filter((section) => section.items.length);
  }
  // A Barn Owner's ordinary facility menu must expose the invoice authority
  // returned for this context; the role itself does not grant that authority.
  if (user?.role === "barn_owner" && user?.billing_capabilities?.manage_invoices === true) {
    nav = [...nav, { label: "Business", items: [item("/billing", "Billing", "billing")] }];
  }
  if (!isMinorAccount(user)) {
    if (user?.billing_capabilities?.draft_invoices === true && !user?.billing_capabilities?.manage_invoices) {
      nav = [...nav, { label: "Preparation", items: [item("/billing/drafts", "Invoice drafts", "billing")] }];
    }
    if (user?.billing_capabilities?.trainer_agreements) {
      const sectionLabel = user?.role === "trainer" ? "Program" : "Personal";
      const agreementEntry = item("/billing/trainer-agreements", "Trainer agreements", "documents");
      nav = nav.some((section) => section.label === sectionLabel)
        ? nav.map((section) => section.label === sectionLabel ? { ...section, items: [...section.items, agreementEntry] } : section)
        : [...nav, { label: sectionLabel, items: [agreementEntry] }];
    }
    const personal = isBillingPayer(user) || user?.billing_capabilities?.review_responsibility || user?.billing_capabilities?.historical_bills;
    if (personal) {
      nav = nav.map((section) => ({ ...section, items: section.items.flatMap((entry) => {
        if (["horse_owner", "parent"].includes(user?.role) && entry.label === "Billing") {
          // The owner's requests, including arena use, stay on the Owner Portal; a guardian has "My horses" for it.
          const portal = user?.role === "horse_owner" ? [item("/owner-portal", "Owner Portal", "requests")] : [];
          return [{ ...entry, to: "/my-bills" }, ...portal];
        }
        return user?.billing_capabilities?.manage_invoices && entry.to === "/billing" ? [{ ...entry, label: "Manage invoices" }] : [entry];
      }) }));
      if (!nav.some((section) => section.items.some((entry) => entry.to === "/my-bills"))) {
        const billsEntry = item("/my-bills", "My bills", "billing");
        nav = nav.some((section) => section.label === "Personal")
          ? nav.map((section) => section.label === "Personal" ? { ...section, items: [...section.items, billsEntry] } : section)
          : [...nav, { label: "Personal", items: [billsEntry] }];
      }
    }
    if (user?.purchase_orders === true) {  // named as a purchaser here: the server sets it for this barn only
      nav = [...nav, { label: "Purchasing", items: [item("/purchase-orders", "Purchase orders", "clipboard")] }];
    }
    if (user?.billing_capabilities?.manage_responsibilities) {
      nav = [...nav, { label: "Billing setup", items: [item("/billing/responsibilities", "Billing responsibilities", "billing")] }];
    }
  }
  return isPlatformAdmin(user) ? [...nav, PLATFORM_RETURN_SECTION] : nav;
};
