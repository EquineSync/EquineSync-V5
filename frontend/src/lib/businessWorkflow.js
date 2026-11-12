// Rendered by BusinessReadinessPanel on Subscription & Billing, which a
// paying customer reads, so these are written for them rather than as
// requirements on the product.
export const BUSINESS_PROOF_SIGNALS = [
  {
    id: "plan_fit",
    label: "Your plan",
    status: "visible_now",
    proof: "What each plan includes, so you can see which one fits your barn.",
    nextStep: "More detail on each plan is on the way.",
  },
  {
    id: "billing_clarity",
    label: "Billing",
    status: "provider_required",
    proof: "Your billing details, payment method and subscription are kept separate from one another.",
    nextStep: "Barn invoices and trainer payments are on the separate Billing page.",
  },
  {
    id: "activation_metrics",
    label: "Getting set up",
    status: "visible_now",
    proof: "How far your setup has got, and who has accepted their invitation.",
    nextStep: "More detail for owners and trainers is on the way.",
  },
  {
    id: "capability_matrix",
    label: "What's available",
    status: "visible_now",
    proof: "Every part of the platform is marked with whether you can use it yet.",
    nextStep: "Kept in step with what is actually switched on.",
  },
  {
    // Founder, 12 Nov 2026: "Yes, downloads and account cancelation should be functional". The download is on
    // Settings, Your data (pages/YourData.jsx on GET /account/export), which every reader of this panel can open
    // (accountSettings in App.js), an owner who has not paid included. The scope sits in `proof`, at the same
    // legibility as the claim. It must stay true of the export's code (core/account_lifecycle.export_user_data).
    id: "portability",
    label: "Your data",
    status: "visible_now",
    proof: "You can download your account data from Settings, Your data: your account details and the records about you in your current barn.",
    nextStep: "The file is built when you ask for it, so it is current.",
  },
  {
    id: "public_proof",
    label: "What we show publicly",
    status: "planned",
    proof: "Anything we show publicly reflects what the platform actually does.",
    nextStep: "More examples will follow.",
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
