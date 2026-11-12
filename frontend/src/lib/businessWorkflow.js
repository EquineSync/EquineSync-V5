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
    // Describes the landing page table below, which lists what the reader sets
    // up and no longer tracks which switches are on. So this card must not say
    // the table follows what is switched on; it points at the setup card instead.
    proof: "The main parts of the platform are listed on our website with what you set up before using each one.",
    nextStep: "How far your own setup has got is under Getting set up.",
  },
  {
    id: "portability",
    label: "Your data",
    status: "gated",
    proof: "Downloading your horse records, account data and reports is planned.",
    nextStep: "We will say here when it is ready.",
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

// Shown on the public landing page, and the landing page's only use of this
// file, so every row is written for a prospective customer rather than for the
// team. It answers "what do I have to do before this works", not "what has the
// team finished": the older build-state wording had gone stale in the
// misleading direction, denying capabilities that ship (provider grants,
// own-data export, barn switching). Marketing copy is written against the full
// build plan (founder, 11 Nov 2026), so keep every note about the reader's own
// setup and a row never needs revisiting when a switch moves. This replaces the
// earlier instruction here to mark what is not switched on yet; the TW9 gate
// document still records that older posture.
// backend/tests/test_landing_horse_passport_copy.py and test_trust_workflow_tw9.py
// hold the claims this copy may not make.
// BUSINESS_PROOF_SIGNALS above is in-product and must stay true of today's
// code; its "What's available" card describes this table, so change the two
// together.
export const PUBLIC_CAPABILITY_MATRIX = [
  ["Horse Ledger & Passport", "Ready to use", "Your horse's care history, ledger and passport are there from the first horse you add."],
  ["Barn Operations", "Needs setup", "Add your horses, stalls and paddocks and invite your people; daily care and facility records follow from that."],
  ["Owner Requests", "Ready to use", "Raise a request about your horse and follow it through review to a decision."],
  ["Provider Access", "Needs setup", "Grant your vet or farrier access to the horses they treat, and end that access when the work is done."],
  ["Payments", "Needs setup", "Set up your billing details now. Card payments start once your barn connects its payment provider."],
  ["Documents & Signatures", "Needs setup", "Store and share documents, and send them for signature once your templates are in place."],
  ["Data Export & Portability", "Ready to use", "Download your own records whenever you want, and take them with you if you leave."],
  ["Multi-Facility", "Ready to use", "One account moves between every barn you belong to, without signing out."],
];
