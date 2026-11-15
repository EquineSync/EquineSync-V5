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
    status: "provider_required",
    // This card must not say the list follows what is switched on: the landing
    // table below is written against the build plan and no longer tracks
    // switches. It must not name the website either. The panel renders inside
    // the native app, where wording that points out to the web is barred (the
    // LINK_OUT_TERMS list in backend/tests/test_native_shell_store_posture.py;
    // test_trust_workflow_tw9.py checks this file against the same terms). It
    // names no barn, because an owner who signed up alone reads it too.
    // The first line used to promise a mark on each part of the platform
    // showing whether you can use it yet. This panel carries no such list, so
    // the line says only what is true today: some parts are off (for one,
    // pages/OwnerDocuments.jsx, routed in App.js, says sending a document for
    // signature isn't available there yet). Change it when that stops being
    // true. The status moved with it, from "Visible now" to "Needs setup",
    // which is what the second line says.
    proof: "Some parts of EquineSync are not switched on yet.",
    nextStep: "Some parts need setting up before you can use them.",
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
    // This card used to say that anything shown publicly reflects what the
    // platform actually does. Public marketing copy is now written against the
    // full build plan (the note under Public Capability Contract in
    // docs/trust_workflow/TW9_BUSINESS_MARKETING_PORTABILITY_GATE.md), so that
    // sentence is not true in here. It avoids the word "plan", which on
    // this page means a subscription, and like the "What's available" card it
    // names no website and no barn.
    id: "public_proof",
    label: "What we show publicly",
    status: "planned",
    proof: "Public descriptions of EquineSync cover what it is being built to do, not only what is switched on today.",
    nextStep: "Your own account may not have all of it yet.",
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
// misleading direction, denying capabilities that exist (barn switching is on
// a screen; provider grants and own-data export are built routes). Marketing
// copy is written against the full build plan (founder, 11 Nov 2026), so keep
// every note about the reader's own setup and a row never needs revisiting
// when a switch moves. This replaces the
// earlier instruction here to mark what is not switched on yet. The TW9 gate
// document keeps that older posture as approved on 30 Aug 2026 and records,
// beside it, that the founder superseded it for public marketing copy on
// 15 Nov 2026 (answer 21e).
// backend/tests/test_trust_workflow_tw9.py holds the phrases this file may not
// contain (test_landing_horse_passport_copy.py reads the page, not this file).
// BUSINESS_PROOF_SIGNALS above is in-product and must stay true of today's
// code; its "What's available" card sits beside this table's subject, so read
// the two together when either changes.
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
