// Read by vets, farriers and bodyworkers on their own dashboard, so every
// string here is written for them. The TW-8 boundaries are unchanged: access
// is grant-scoped, notes are reviewed, and nothing live is created here.
export const PROVIDER_ACCESS_SIGNALS = [
  {
    id: "invite_scope",
    label: "Being invited",
    status: "gated",
    proof: "Access will start from a barn inviting you, for a named horse, a type of service and a set period.",
    nextStep: "Invitations are not switched on yet.",
  },
  {
    id: "visit_packet",
    label: "What you'll see",
    status: "planned",
    proof: "The horse's details for the visit, the appointment, any care cautions, and documents the barn has shared with you.",
    nextStep: "Being assembled for you once invitations work.",
  },
  {
    id: "revocation",
    label: "Ending access",
    status: "gated",
    proof: "A barn or owner will be able to end your access at any time, and it will also end on its own date.",
    nextStep: "Not switched on yet.",
  },
  {
    id: "reviewed_notes",
    label: "Your notes",
    status: "review_needed",
    proof: "Your notes and outcomes go to the barn for review before owners or staff see them more widely.",
    nextStep: "Review always happens before anything is shared further.",
  },
  {
    id: "document_boundary",
    label: "Documents",
    status: "provider_required",
    proof: "Uploading documents, and signing them, are not switched on yet.",
    nextStep: "Anything shown here is for information only until they are.",
  },
  {
    id: "communication_boundary",
    label: "Messages",
    status: "gated",
    proof: "Messages will stay inside EquineSync, where the barn can see them.",
    nextStep: "Sending from here to email or text is not switched on yet.",
  },
  {
    id: "billing_handoff",
    label: "Billing",
    status: "planned",
    proof: "You can see what a visit is billed against. Taking payment is not part of this.",
    nextStep: "Payment stays between you and the barn.",
  },
  {
    id: "emergency_mode",
    label: "Urgent access",
    status: "gated",
    proof: "Urgent access will be narrow, will need a reason, will run out on its own, and will be recorded.",
    nextStep: "Not switched on yet; it needs its own approval first.",
  },
];

export const PROVIDER_ACCESS_STATUS = {
  gated: "Not yet available",
  planned: "Planned",
  review_needed: "Reviewed first",
  provider_required: "Needs setup",
};

export const PROVIDER_ACCESS_STOP_RULES = [
  "Your access covers your own visits. It is not a barn, trainer, owner or admin account.",
  "Invitations, ending access, urgent access, document upload, signing, payments, messages sent outside EquineSync, and working across more than one barn are not switched on yet.",
  "What you see stays limited to what a barn has shared with you, and your notes are reviewed before they go any further.",
];
