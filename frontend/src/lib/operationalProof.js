export const PROOF_SIGNALS = {
  // `facility` and `handoff` are read by barn owners, managers and staff on
  // the dashboard and the handover page, so they are written for them.
  // `support` and `admin` below render only inside the platform-admin portal.
  facility: [
    ["Last updated", "The dashboard shows when this information was last refreshed."],
    ["Needs a decision", "Owner requests, incidents and billing exceptions stay in front of the detailed figures."],
    ["Record trail", "Changes to admin and billing settings stay linked to their record and support history."],
    ["Depends on your setup", "Provider access is not available yet. Card payments depend on your barn connecting its payment provider, and document signing on EquineSync's signing service; Facility Readiness shows where each stands."],
  ],
  handoff: [
    ["Shift status", "Draft, submitted and reviewed handovers each show where the shift stands."],
    ["Open items", "Open tasks and shift notes sit beside each handover before it is reviewed."],
    ["Review record", "The time a handover was submitted and reviewed is recorded as it happens."],
    ["Needs attention", "Priority, and whether a task is blocked or still open, show what the manager still has to pick up."],
  ],
  support: [
    ["Opaque Refs", "Support rows use opaque ticket references instead of exposing internal identifiers."],
    ["Audit Path", "Status changes, assignments, and notes remain audit-logged by existing server controls."],
    ["No Unsafe Impersonation", "Support diagnostics do not create impersonation or hidden privilege in this gate."],
    ["Privacy Boundary", "Internal note bodies stay in ticket records, not audit metadata."],
  ],
  admin: [
    ["Read Only", "The platform dashboard remains read-only for operational review."],
    ["Access Summary", "Platform role and visible sections explain current admin capability."],
    ["Activity Trail", "Activity feed and subscription health remain separate so one stale feed does not hide other proof."],
    ["Launch Boundary", "Admin health visibility does not activate launch, payments, provider access, or messaging delivery."],
  ],
};

export const FACILITY_READINESS_AREAS = [
  {
    id: "horses",
    label: "Horses",
    proof: "Horse records establish the operating roster.",
  },
  {
    id: "staff",
    label: "Staff",
    proof: "Staff setup decides who can act on the day's work.",
  },
  {
    id: "owners",
    label: "Owners",
    proof: "Owner setup decides what owners see and how they get in touch.",
  },
  {
    id: "schedules",
    label: "Schedules",
    proof: "A filled-in schedule means fewer clashes between lessons and handovers.",
  },
  {
    id: "billing",
    label: "Billing",
    proof: "Card payments start once your barn connects its payment provider.",
  },
  {
    id: "documents",
    label: "Documents",
    proof: "Storing and sharing documents works now. Signing them in EquineSync isn't switched on yet.",
  },
  {
    id: "emergency_contacts",
    label: "Emergency Contacts",
    proof: "Up-to-date contacts for when something is urgent.",
  },
  {
    id: "permissions",
    label: "Permissions",
    proof: "Who can see, and who can change, each part of the barn.",
  },
];

export const readinessStatusFor = (area, progress, steps = []) => {
  const stepIds = steps.map((step) => step.id);
  const stepStatus = progress?.steps || {};
  if (stepStatus[area.id] === "complete") return "complete";
  if (stepStatus[area.id] === "in_progress") return "in_progress";
  if (stepIds.includes(area.id)) return stepStatus[area.id] || "pending";
  if (["billing", "documents"].includes(area.id)) return "provider_required";
  if (area.id === "permissions") return "gated";
  return "planned";
};
