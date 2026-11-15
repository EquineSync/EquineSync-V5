export const DECISION_STATES = {
  submitted: {
    label: "Submitted",
    tone: "info",
    meaning: "The request or note has been created and is waiting for review.",
  },
  seen: {
    label: "Seen",
    tone: "neutral",
    meaning: "An authorized team member has viewed it.",
  },
  assigned: {
    label: "Assigned",
    tone: "info",
    meaning: "A responsible person is attached to the work.",
  },
  scheduled: {
    label: "Scheduled",
    tone: "warning",
    meaning: "The next action has a planned time or service window.",
  },
  needs_review: {
    label: "Needs Review",
    tone: "warning",
    meaning: "It must be checked before broader visibility or completion.",
  },
  owner_visible: {
    label: "Owner Visible",
    tone: "success",
    meaning: "The item is approved for owner-facing visibility.",
  },
  internal_only: {
    label: "Internal Only",
    tone: "neutral",
    meaning: "The item stays inside staff or facility operations.",
  },
  completed: {
    label: "Completed",
    tone: "success",
    meaning: "The work is closed with a recorded outcome.",
  },
  declined_with_note: {
    label: "Declined With Note",
    tone: "neutral",
    meaning: "The request is not approved and includes owner-safe context when provided.",
  },
};

// ROLE_NORTH_STAR keeps the internal name of the TW-2 Role North Star
// Contract, which is what the gate document and the traceability registry
// call it. The contract is unchanged - every role home still answers the
// same four questions: What changed, what needs a decision, what is safe to
// ignore, and what proof exists. Only the words below are rendered, so only they are written for the
// person reading them rather than for the team.
export const ROLE_NORTH_STAR = {
  trainer: {
    eyebrow: "Your teaching day",
    title: "Today's Trainer Work",
    changed: "Your assigned horses, lessons, active plans and rider notes update as the barn records them.",
    decision: "Check owner requests and training notes before you share an update the owner will see.",
    safe: "Billing, provider access, staff admin and switching barns are not part of your view.",
    proof: "You see the horses your barn has assigned to you, and your view of them stays read-only.",
  },
  owner: {
    eyebrow: "Your horse, today",
    title: "Horse Confidence",
    changed: "Care, requests, documents, messages and billing for your horse, as your barn records them.",
    decision: "Send a request when you need to ask about care, scheduling, billing or anything else at the barn.",
    safe: "Private staff notes stay with the barn unless they choose to share them with you.",
    proof: "For anything here you can see where it came from, who else can see it, and whether the barn has reviewed it.",
  },
  guardian: {
    eyebrow: "Your rider, today",
    title: "Rider Support",
    changed: "Schedule, progress notes, documents, requests and emergency details for your rider.",
    decision: "Send a request, or share a document, when something needs the barn to look at it.",
    safe: "Consent forms, waivers and billing are handled separately from day-to-day progress.",
    proof: "You see what the barn has approved for you, linked to your own rider.",
  },
  rider: {
    eyebrow: "Your program",
    title: "Program Progress",
    changed: "Lessons, schedule, goals, progress notes and announcements appear as your program is set up.",
    decision: "Ask about your lessons and the support your barn offers riders.",
    safe: "Updating your profile does not replace a guardian's consent, a signed waiver or formal enrollment.",
    proof: "Your progress comes from your trainer or your barn.",
  },
  manager: {
    eyebrow: "Your barn, today",
    title: "Daily Operations Desk",
    changed: "Tasks, horses, owner requests, health alerts, schedule pressure and setup status, in priority order.",
    decision: "Clear overdue work, owner requests, missing documents, incidents and schedule clashes before anything else.",
    safe: "Card payments and documents need setting up before they work for your barn. Provider access is not available yet.",
    proof: "Timestamps, review queues, audit logs and setup status show what happened and what is still waiting.",
  },
  serviceProvider: {
    eyebrow: "Your visits",
    title: "Shared Horses and Visits",
    changed: "The horses shared with you, your visit notes, and their vet and farrier records.",
    decision: "Visit notes you save can be read by everyone a horse's records are shared with. What you type on a visit result goes to the owner side and any active lessee.",
    safe: "You see only the horses you have been given access to. The barn's own management and billing stay with the barn.",
    proof: "You only see the horses you have been given access to. Your visits and notes are recorded.",
  },
};

export const normalizeDecisionState = (status) => {
  const key = String(status || "submitted").toLowerCase();
  return DECISION_STATES[key] ? key : "submitted";
};

export const decisionStateForServiceRequest = (request) => {
  const status = String(request?.status || "pending").toLowerCase();
  if (status === "approved" || status === "completed") return "completed";
  if (status === "declined" || status === "rejected") return "declined_with_note";
  if (status === "scheduled") return "scheduled";
  if (status === "assigned") return "assigned";
  if (request?.seen_at || request?.reviewed_at) return "seen";
  return "submitted";
};
