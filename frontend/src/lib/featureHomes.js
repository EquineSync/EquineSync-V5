import { OWNER_HORSE_PURPOSES } from "./ownerHorsePurposes";
// QR-002: a feature title returns to that feature's own mounted home.
// This is a route map, not a permission grant. Existing route/API guards still
// control access. Unknown/public routes deliberately receive no guessed link.
const HOMES = [
  "/today", "/care", "/my-work", "/community-help", "/horses", "/my-horses", "/riders", "/owners",
  "/lessons", "/training", "/health", "/stall-rest", "/medications", "/turnout",
  "/stall-map", "/barn-locations", "/arena-schedule", "/waitlist", "/pasture-schedule",
  "/feed", "/inventory", "/equipment", "/health-reminders", "/health-documents",
  "/health-care-logs", "/weight-trends", "/billing", "/my-bills", "/billing/responsibilities",
  "/billing/subscription", "/billing/trainer-agreements", "/review-queue", "/payments", "/recurring-billing",
  "/expenses", "/financial-dashboard", "/incidents", "/shows", "/staff",
  "/handoff-reports", "/time-clock", "/messaging", "/forms-signatures",
  "/emergency-contacts", "/emergency-workflows", "/training-plans", "/ride-gps",
  "/performance-analytics", "/ai-automation", "/integrations", "/mobile-readiness",
  "/audit-log", "/reports", "/owner-portal", "/lesson-packages", "/owner-documents",
  "/profile", "/account", "/settings", "/support", "/barn-access", "/horse-moves", "/horse-transfers",
  "/add-people", "/service-provider/invoices", "/service-provider/visits",
  // FF-07-R009: the provider's own pages. Back keeps only an origin that has a home here, so a ledger share opened from
  // Horse records (MyLedgerAccessCard) had no Back, nor did any other page opened from either.
  "/service-provider/horses", "/service-provider/recommendations",
  // FF-46-R006: each side's service plans; a plan's own page and the offer form return to them.
  "/service-provider/service-plans", "/me/service-plans",
  "/setup/facility", "/horse-stays", "/maintenance", "/rider-assessments", "/rider-practice",
  "/care/group-visits", "/owner/group-visits", "/care/instruction-reviews",
];
const ALIASES = { "/competitions": "/shows", "/documents": "/health-documents", "/service-provider/visit-requests": "/service-provider/visits" };

export const featureHomeForPath = (pathname) => {
  const path = String(pathname || "").replace(/\/$/, "") || "/";
  if (ALIASES[path]) return ALIASES[path];
  for (const purpose of Object.values(OWNER_HORSE_PURPOSES)) {
    if (path === purpose.home || (path.startsWith(`${purpose.home}/`) && !path.slice(purpose.home.length + 1).includes("/"))) return purpose.home;
  }
  if (HOMES.includes(path)) return path;
  if (path === "/account/private-drafts") return "/account";
  if (/^\/billing\/(invoices|provider-invoices)\/[^/]+$/.test(path)) return "/my-bills";
  if (/^\/horses\/[^/]+$/.test(path)) return "/horses";
  if (/^\/horse-stays\/[^/]+$/.test(path)) return "/horse-stays";
  if (/^\/service-provider\/service-plans\/[^/]+$/.test(path)) return "/service-provider/service-plans";
  if (/^\/me\/service-plans\/[^/]+$/.test(path)) return "/me/service-plans";
  if (/^\/care\/group-visits\/[^/]+$/.test(path)) return "/care/group-visits";
  if (/^\/owner\/group-visits\/[^/]+$/.test(path)) return "/owner/group-visits";
  if (/^\/care\/instruction-reviews\/horses\/[^/]+$/.test(path)) return "/care/instruction-reviews";
  if (/^\/maintenance\/issues\/[^/]+$/.test(path)) return "/maintenance";
  if (path === "/my-horses/care") return "/my-horses/care";
  if (/^\/owner\/horses\/[^/]+$/.test(path)) return "/my-horses";
  if (path === "/settings/import") return "/settings";
  if (/^\/dashboard\/(facility|manager|staff|trainer|owner|guardian|rider|service-provider)$/.test(path)) return path;
  if (/^\/role-(intake|home)\/[^/]+$/.test(path)) return path;
  return null;
};
