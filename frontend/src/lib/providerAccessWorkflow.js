// Read by vets, farriers and bodyworkers on their own dashboard, so every string here is written for them. Each line
// must be true of the product today whichever provider switches are on or off, and never says what a switch is set to
// (lead, 15 Nov 2026). Access is per horse and grant-scoped; nothing here creates or changes access.
export const PROVIDER_ACCESS_SIGNALS = [
  {
    id: "invite_scope",
    label: "Being given access",
    status: "available",
    proof: "A horse's owner, its assigned trainer, or its barn's admin or manager can give you access to that horse's records, with a purpose and, if they choose, an end date.",
    nextStep: "On a plan that includes client requests, you can also ask an owner by email to add you.",
  },
  {
    id: "visit_packet",
    label: "What you'll see",
    status: "available",
    proof: "For a horse you have access to: its care profile, medications, vet and farrier history, injuries, daily checks, open alerts, equipment, visit notes and certificates.",
    nextStep: "Anything the person who gave you access chose to hide stays hidden.",
  },
  {
    id: "revocation",
    label: "Ending access",
    status: "available",
    proof: "Access can be ended at any time by whoever is responsible for it: the owner, the barn's admin or manager, or a trainer for access they gave. If an end date was set, access also stops on that date.",
    nextStep: "You may not be told when access ends, for example when an end date passes, so check which horses you can still see.",
  },
  {
    id: "reviewed_notes",
    label: "Your notes",
    status: "available",
    proof: "Visit notes you save on a horse can be read by the people who have access to that horse's records.",
    nextStep: "Where visit results are in use, what you write on a result goes to the horse's owner side, and reaches the wider care record only if they choose to share it.",
  },
  {
    id: "document_boundary",
    label: "Documents",
    status: "available",
    proof: "You can add a horse's certificates, such as Coggins, health certificates and vaccination records. Other documents can be uploaded on a plan that includes document uploads.",
    nextStep: "Signing documents through EquineSync is not available to providers.",
  },
  {
    id: "communication_boundary",
    label: "Messages",
    status: "available",
    proof: "On a plan that includes messaging, you can write about a horse you have access to, to its owner, its assigned trainer, or its barn's admin and managers.",
    nextStep: "Messages stay in EquineSync, where the barn's admin and managers can read them. Nothing is sent by email or text.",
  },
  {
    id: "billing_handoff",
    label: "Billing",
    status: "provider_required",
    proof: "You can send invoices through EquineSync for your work on a horse you have access to.",
    nextStep: "Owners can pay online only once your payout account is set up and online payment is available to you.",
  },
  {
    id: "emergency_mode",
    label: "Urgent access",
    status: "gated",
    proof: "There is no urgent or emergency access for providers. Access always comes from someone giving it to you for a horse.",
    nextStep: "Not available to providers.",
  },
];

export const PROVIDER_ACCESS_STATUS = {
  available: "Available",
  gated: "Not available",
  planned: "Planned",
  review_needed: "Reviewed first",
  provider_required: "Needs setup",
};

export const PROVIDER_ACCESS_STOP_RULES = [
  "Your access covers the horses you have been given access to. It is not a barn, trainer, owner or admin account.",
  "You see a horse's records, not the barn's own business, staff, billing or settings.",
  "Urgent access, signing documents, and messages sent by email or text are not available to providers.",
];
