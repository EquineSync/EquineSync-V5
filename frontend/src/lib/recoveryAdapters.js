// Explicit source registration, not a grant of permission. The backend
// independently checks the owning command's current authority and subjects.
const MODULES = new Set([
  "arena-schedule", "competitions", "emergency-contacts", "emergency-workflows",
  "equipment", "expenses", "forms-signatures", "handoff-reports", "health-documents",
  "health-reminders", "integrations", "pasture-schedule", "payments", "recurring-billing",
  "ride-gps", "staff-scheduling", "stall-map", "time-clock", "training-plans", "waitlist",
  "weight-trends", "farrier-history", "medication-logs", "injury-tracking", "offline-sync",
  "document-scans", "qr-horse-id",
]);
const DIRECT = {
  "/owners": "quick_add_owner", "/riders": "quick_add_rider", "/horses": "quick_add_horse",
  "/incidents": "quick_add_incident", "/inventory": "quick_add_inventory", "/lessons": "quick_add_lesson",
  "/training": "quick_add_training", "/document-signatures/templates": "quick_add_document_template",
  "/document-signatures/requests": "quick_add_document_request",
};
export const quickAddRecoveryAdapter = (endpoint) => {
  if (DIRECT[endpoint]) return DIRECT[endpoint];
  const module = /^\/feature-modules\/([^/]+)\/records$/.exec(endpoint || "")?.[1];
  return MODULES.has(module) ? `quick_add_${module.replace(/-/g, "_")}` : null;
};
