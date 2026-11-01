export const BUSINESS_PROOF_SIGNALS = [
  {
    id: "plan_fit",
    label: "Plan Fit",
    status: "visible_now",
    proof: "Pricing and subscription surfaces should explain which plan fits the user's operating model.",
    nextStep: "Add segment-specific plan guidance after public catalog copy is reviewed.",
  },
  {
    id: "billing_clarity",
    label: "Billing Clarity",
    status: "provider_required",
    proof: "Billing records, payment profiles, subscriptions, and provider processing must stay visibly separate.",
    nextStep: "Move payment activation to a separate provider-proof gate before live collection claims.",
  },
  {
    id: "activation_metrics",
    label: "Activation Metrics",
    status: "visible_now",
    proof: "Setup health and invite acceptance can show adoption signals without claiming production readiness.",
    nextStep: "Add owner and trainer activation metrics after event definitions are approved.",
  },
  {
    id: "capability_matrix",
    label: "Capability Matrix",
    status: "visible_now",
    proof: "Public pages should distinguish available, pilot, provider-required, gated, and planned capabilities.",
    nextStep: "Keep the matrix aligned with the product-status registry before marketing expansion.",
  },
  {
    id: "portability",
    label: "Portability",
    status: "gated",
    proof: "Horse ledger, account data, and report exports need clear portability posture before live export promises.",
    nextStep: "Add export workflows only after scope, format, permissions, and audit evidence are approved.",
  },
  {
    id: "public_proof",
    label: "Public Proof",
    status: "planned",
    proof: "Screenshots, demos, testimonials, and founder scenarios should only claim verified product behavior.",
    nextStep: "Create public proof assets after visual QA and launch-safe claims review.",
  },
];

export const BUSINESS_STATUS = {
  visible_now: "Visible now",
  provider_required: "Needs setup",
  gated: "Not yet available",
  planned: "Planned",
};

// Shown on the public landing page, so every row is written for a prospective
// customer rather than for the team. The restraint is deliberate and governed
// by TW9: say plainly what is not switched on yet, and never claim a gated
// capability is live. backend/tests/test_landing_horse_passport_copy.py holds
// the list of claims this copy may not make.
export const PUBLIC_CAPABILITY_MATRIX = [
  ["Horse Ledger & Passport", "Visible now", "Your horse's care history, ledger and passport records are here now."],
  ["Barn Operations", "Visible now", "Horses, people, daily care and facility records, each visible to the right people."],
  ["Owner Requests", "Pilot", "Raise a request and follow it through review. Longer request history is still being finished."],
  ["Provider Access", "Not yet available", "You can see how vet and farrier access will work. Inviting a provider, and ending that access, are not switched on yet."],
  ["Payments", "Needs setup", "Set up your billing details now. Card payments start once your barn connects its payment provider."],
  ["Documents & Signatures", "Needs setup", "Store and share documents today. Signing them in EquineSync is not switched on yet."],
  ["Data Export & Portability", "Not yet available", "Downloading your own records is planned. We will say here when it is ready."],
  ["Multi-Facility", "Unavailable", "Moving between two barns in one account is not available yet."],
];
