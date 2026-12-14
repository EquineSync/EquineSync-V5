// FF-27-R008: words and rules for dispute cases on provider invoices, shared by the
// payer's card (OwnerProviderInvoicesCard) and the provider's page (ProviderInvoices).
// Every rule here mirrors backend/core/dispute_cases.py; the server decides, and
// these only keep the screens from offering a step the server would refuse.

export const ROUTE = "/disputes";
// useDisputes.refresh answers this when the server says the reader is no longer a party to the case, so it left the list.
export const GONE = "gone";
export const LIST_LIMIT = 200;   // GET /disputes takes 1..200 (routes/dispute_cases.py `mine`)

// The five kinds a payer opens here (core OPENED_HERE). A chargeback comes from the
// card network and belongs to Finance, so it is never offered and never listed.
export const OPENABLE_KINDS = [
  ["invoice_dispute", "Invoice dispute", "A charge on this invoice is wrong. Name the lines it covers."],
  ["payment_dispute", "Payment dispute", "Something went wrong with a payment on this invoice."],
  ["unauthorized_payment_report", "Unauthorized payment", "A payment on this invoice was made without your permission."],
  ["service_complaint", "Service complaint", "About the service itself. It is settled by remedies, not by a proposed outcome; remedies are not on this screen yet."],
  ["contractual_dispute", "Contract dispute", "About what was agreed with the provider."],
];
export const KIND_LABEL = Object.fromEntries(OPENABLE_KINDS.map(([kind, label]) => [kind, label]));
// Kinds that may name invoice lines (core LINE_KINDS); an invoice dispute must name at least one.
export const LINE_KINDS = ["invoice_dispute", "payment_dispute", "unauthorized_payment_report"];

// Links a party may add (core LINK_TYPES without `invoice`, which only the server sets).
export const LINK_TYPES = [
  ["payment_intent", "Payment"],
  ["charge", "Card charge"],
  ["refund_receipt", "Refund receipt"],
  ["stripe_dispute", "Card-network dispute"],
  ["dispute_case", "Another dispute case"],
  ["provider_visit", "Visit"],
  ["billing_action", "Billing action"],
];
const LINK_LABEL = { invoice: "Invoice", ...Object.fromEntries(LINK_TYPES) };
export const linkLabel = (type) => LINK_LABEL[type] || String(type || "Record").replace(/_/g, " ");
export const MAX_LINKS = 20;

const OWN_SOURCES = ["provider_invoice", "provider_visit"];
// The rows these routes serve (core is_own_row); anything else is never shown.
export const isServed = (row) => Boolean(row && typeof row === "object" && typeof row.id === "string"
  && row.kind !== "chargeback" && (row.source == null || OWN_SOURCES.includes(row.source)));

export const OPEN = ["submitted", "received", "under_review", "awaiting_information"];
export const CLOSED = ["resolved", "partially_resolved", "withdrawn"];
export const STATUS = {
  draft: ["neutral", "Draft, not sent"],
  submitted: ["info", "Sent to the provider"],
  received: ["info", "Received by the provider"],
  under_review: ["warning", "Under review"],
  awaiting_information: ["warning", "Waiting for information"],
  resolved: ["success", "Resolved"],
  partially_resolved: ["success", "Partially resolved"],
  withdrawn: ["neutral", "Withdrawn"],
};
export const statusOf = (row) => STATUS[row?.status] || ["neutral", String(row?.status || "Unknown").replace(/_/g, " ")];

export const RESOLUTION = { full: "Resolved in full", partial: "Resolved in part", no_change: "No change" };
export const TREATMENT = {
  no_change: "No change to what is owed", credit: "Credit", refund: "Refund", void: "Void the invoice",
  rework: "Rework", other: "Other correction",
};
const TREATMENT_TASK = { credit: "credit", refund: "refund", void: "void", rework: "rework", other: "correction" };
export const OUTCOME_STATE = { proposed: "Proposed", accepted: "Accepted", appealed: "Appealed", reopened: "Reopened", withdrawn: "Withdrawn" };
export const TREATMENT_STATE = {
  awaiting_correction: "Correction due from the provider",
  awaiting_confirmation: "Correction recorded; waiting for the payer to confirm it",
  verified: "Correction checked against the provider's billing record",
  confirmed: "Correction confirmed by the payer",
  withdrawn: "Withdrawn",
};

// What the case is waiting on inside "under review", in words.
export function stageOf(row) {
  if (row?.status !== "under_review") return null;
  if (row.outcome?.state === "proposed") return "An outcome is proposed";
  const state = row.treatment?.state;
  if (state === "awaiting_correction") return "A correction is due";
  if (state === "awaiting_confirmation") return "A correction is waiting for confirmation";
  return null;
}

// Who acts next and what they do, from the steps core/dispute_cases.py allows at each status.
export function nextStep(row) {
  const outcome = row?.outcome?.state;
  const treatment = row?.treatment;
  switch (row?.status) {
    case "draft": return { actor: "payer", task: "send it to the provider, or withdraw it" };
    case "submitted": return { actor: "provider", task: "acknowledge that the case was received" };
    case "received": return { actor: "provider", task: "start the review, respond, or ask for information" };
    case "awaiting_information": return { actor: "payer", task: "answer the provider's question" };
    case "under_review":
      if (outcome === "proposed") return { actor: "payer", task: "accept the proposed outcome or appeal it" };
      if (treatment?.state === "awaiting_correction") {
        return { actor: "provider", task: `record the ${TREATMENT_TASK[treatment.kind] || "correction"} that was accepted` };
      }
      if (treatment?.state === "awaiting_confirmation") return { actor: "payer", task: "confirm the correction, or say it was not done" };
      if (row.kind === "service_complaint") return { actor: "provider", task: "respond to the complaint" };
      if (row.details_withheld) return { actor: "provider", task: "continue the review" };
      return { actor: "provider", task: (row.responses || []).length
        ? "propose an outcome, respond again, or ask for information" : "respond to the case" };
    case "resolved": case "partially_resolved": case "withdrawn":
      return { actor: null, task: "Closed. No one acts on it now." };
    default: return { actor: null, task: "No step on this screen applies to it." };
  }
}

// viewpoint: "payer" (acts for the payer side), "provider", or "reader" (reads only).
export function nextWords(row, viewpoint) {
  const step = nextStep(row);
  if (!step.actor) return step.task;
  // A visit complaint is raised by an owner of a horse on the visit (core _visit_subject), not by a payer.
  const opener = row?.source === "provider_visit" ? "the horse's owner" : "the payer";
  const who = step.actor === viewpoint ? "you" : step.actor === "payer" ? opener : "the provider";
  return `Next: ${who}, to ${step.task}.`;
}

const STEP_WORDS = {
  intake: "Started", classify: "Sent to the provider", protective_hold: "Named lines held",
  received: "Acknowledged by the provider", review: "Review started", information_requested: "Information asked for",
  information_provided: "Information given", evidence: "Evidence added", response: "Provider responded",
  outcome_proposed: "Outcome proposed", outcome_accepted: "Outcome accepted", obligation_treatment: "Correction due",
  appeal: "Outcome appealed", correction: "Correction recorded", outcome_reopened: "Accepted outcome reopened",
  correction_disputed: "Payer said the correction was not done", correction_confirmed: "Correction confirmed",
  close: "Closed",
};
export const stepWords = (step) => STEP_WORDS[step] || String(step || "Step").replace(/_/g, " ");

// The server's own words when it gave any: a string detail, FastAPI's list-shaped 422, or {code, message}.
export function refusal(error, fallback) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const words = detail.map((item) => {
      if (!item || typeof item.msg !== "string") return null;
      const field = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : null;
      return typeof field === "string" && field !== "body" ? `${field}: ${item.msg}` : item.msg;
    }).filter(Boolean);
    if (words.length) return words.join(" ");
  }
  if (detail && typeof detail === "object" && typeof detail.message === "string" && detail.message.trim()) return detail.message;
  return fallback;
}

// Words that end as a sentence, for joining to a second one: the server's 404 sentences ("Case not found") carry no
// full stop. Anything that is not words (refusal() always gives a string, but this is not its only possible caller) is
// nothing to end: "".
export const sentence = (words) => {
  const said = typeof words === "string" ? words.trim() : "";
  if (!said) return "";
  return /[.!?]$/.test(said) ? said : `${said}.`;
};

// An error in place of an answer: the app server's own failure (500, plain text) or a gateway's page (502, 504). It
// does not say whether a write was recorded. A 5xx that carries the server's own sentence is not this: it is shown in
// those words. One reaches a write through lib/api: a write answered 401 is sent again after a session refresh, and
// a refresh answered 503 ("Could not confirm the session refresh. Sign in again.") is what the write is rejected with.
export const errorInPlaceOfAnswer = (error) => error?.response?.status >= 500 && refusal(error, null) === null;

// Dispute amounts are currency units rounded to 2 decimals (core _money), not cents.
export const dollars = (value) => {
  const n = Number(value);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : "";
};
export const when = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
};

// Whether this reader acts for the payer side of a case listed on the payer's card.
// The server decides who pays now (core _party_now, _party_given); the card's invoice rows
// carry the same decision as payer_access while the payer designation is on. With it off,
// the card lists only the reader's own invoices, and the owner is the payer. An invoice case
// whose invoice is not on the reader's card is not theirs to act on: whoever pays it now is
// someone else, and the server reads this reader as an owner who reads only, or not at all.
// A visit complaint has no invoice; its opener acts on it (core _party_given, other sources).
export function payerActs(row, uid, invoiceById = {}) {
  if (!row || row.details_withheld) return false;
  const invoice = row.invoice_id ? invoiceById[row.invoice_id] : null;
  if (row.invoice_id && !invoice) return false;
  if (invoice?.payer_access) return invoice.payer_access.access === "payer";
  if (invoice) return true;
  return Boolean(uid) && row.opened_by === uid;
}

// Whether an invoice can no longer take an accepted treatment (core _feasible).
const PAID = ["paid", "refunded"];
export function treatmentBlocked(kind, invoiceStatus) {
  if (!invoiceStatus) return false;
  if (kind === "refund") return !PAID.includes(invoiceStatus);
  if (kind === "void") return PAID.includes(invoiceStatus) || invoiceStatus === "void";
  return false;
}
// Treatments whose correction must link a billing action (core VERIFIED_TREATMENTS). No screen
// shows that id yet, so these are never proposed here and their correction is never recorded here.
export const UNRECORDED = ["refund", "void"];

// One idempotency key per attempt (POST /disputes `operation_id`, at most 120 characters).
export function newOperationId() {
  const random = typeof window !== "undefined" && window.crypto && typeof window.crypto.randomUUID === "function"
    ? window.crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  return `dsp-op-${random}`;
}
