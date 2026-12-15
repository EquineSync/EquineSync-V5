// FF-27-R008: words and rules for dispute cases on provider invoices, shared by the
// payer's card (OwnerProviderInvoicesCard), the owner's visits (OwnerProviderVisitsPanel)
// and the provider's page (ProviderInvoices).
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
  ["service_complaint", "Service complaint", "About the service itself. The provider may offer remedies, and you accept or decline each one."],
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

// A service complaint is settled by remedies instead of an outcome (FF-46-R010, core offer_remedy to close_complaint).
// Each one is offered by the provider and decided by whoever raised the complaint. OWED and LIVE as in the core.
export const REMEDY_OWED = ["accepted", "awaiting_confirmation"];
const REMEDY_LIVE = ["offered", ...REMEDY_OWED];
export const MAX_REMEDIES = 10;   // on one case, in any state (core offer_remedy)
export const remediesOf = (row) => (Array.isArray(row?.remedies) ? row.remedies : [])
  .filter((item) => item && typeof item === "object" && typeof item.id === "string");
export const liveRemedies = (row) => remediesOf(row).filter((item) => REMEDY_LIVE.includes(item.state));
export const remedyName = (remedy) => {
  if (remedy?.kind === "financial_correction") {
    return [TREATMENT[remedy.method] || "Correction", remedy.amount != null ? dollars(remedy.amount) : null].filter(Boolean).join(" · ");
  }
  return { rework: "Rework", apology: "Apology" }[remedy?.kind] || String(remedy?.kind || "Remedy").replace(/_/g, " ");
};
const REMEDY_STATE = {
  offered: "Offered, not decided yet", accepted: "Accepted, not recorded as done yet",
  awaiting_confirmation: "Recorded as done, not confirmed yet", fulfilled: "Confirmed as done", done: "Accepted",
  declined: "Declined", released: "Released, no longer owed", withdrawn: "Ended when the case was withdrawn",
};
// A refund is fulfilled by the provider's billing record, not by the client's word (core fulfil_remedy).
export const remedyState = (remedy) => (remedy?.state === "fulfilled" && remedy.method === "refund"
  ? "Checked against the provider's billing record"
  : REMEDY_STATE[remedy?.state] || String(remedy?.state || "Unknown").replace(/_/g, " "));
// The record now on a remedy. One the client said was not done keeps its note and links on the remedy after it goes
// back to accepted, and is copied to its history (core confirm_remedy), so it is an earlier round and not this.
export const remedyRecord = (remedy) => (remedy?.fulfilled_at
  && !(remedy.history || []).some((round) => round?.fulfilled_at === remedy.fulfilled_at) ? remedy : null);
// A visit complaint is raised by an owner of a horse on the visit (core _visit_subject), not by a payer.
export const openerOf = (row) => (row?.source === "provider_visit" ? "the horse's owner" : "the payer");
export const capital = (words) => words.charAt(0).toUpperCase() + words.slice(1);
// Whether the case shown already carries what was sent with this request id: evidence, a response, an offered remedy,
// or a remedy's record, now or as an earlier one the client said was not done (core/dispute_cases keeps it in history).
const list = (value) => (Array.isArray(value) ? value : []);
export const carries = (row, id) => Boolean(id) && (
  [...list(row?.evidence), ...list(row?.responses), ...remediesOf(row)].some((item) => item?.request_id === id)
  || remediesOf(row).some((remedy) => [remedy, ...list(remedy.history)].some((round) => round?.fulfil_request_id === id)));
// What came of recording a remedy, by the request id it was sent with. The same record sent again writes nothing and
// answers the case as it stands (core fulfil_remedy): the client may have answered the first copy by then, and a later
// record may have been made from another device.
export function recordedWords(row, remedy, id) {
  const client = openerOf(row);
  if (!remedy || (remedy.state === "awaiting_confirmation" && remedy.fulfil_request_id === id)) return { ok: true, text: `Recorded. ${capital(client)} confirms it next.` };
  if (remedy.state === "accepted") {
    const reason = list(remedy.history).find((round) => round?.fulfil_request_id === id)?.reason;
    return { ok: false, text: `Nothing new was recorded. You had already recorded this, and ${client} said it was not done${reason ? `: "${reason}"` : ""}. Record it again only if it has been done since.` };
  }
  return { ok: true, text: `You had already recorded this. Where it stands now: ${remedyState(remedy)}.` };
}
// What came of offering one, by the request id it was sent with: a repeat may find it decided already.
export function offeredWords(row, id) {
  const remedy = remediesOf(row).find((item) => id && item?.request_id === id);
  return !remedy || remedy.state === "offered" ? `Remedy offered. ${capital(openerOf(row))} sees it when they open their disputes.`
    : `You had already offered this. Where it stands now: ${remedyState(remedy)}.`;
}

// What the case is waiting on inside "under review", in words.
export function stageOf(row) {
  if (row?.status !== "under_review") return null;
  if (row.kind === "service_complaint") {
    const states = remediesOf(row).map((item) => item.state);
    return [["offered", "A remedy is offered"], ["accepted", "An accepted remedy is still owed"],
      ["awaiting_confirmation", "A remedy is waiting to be confirmed"]]
      .filter(([state]) => states.includes(state)).map(([, words]) => words).join(". ") || null;
  }
  if (row.outcome?.state === "proposed") return "An outcome is proposed";
  const state = row.treatment?.state;
  if (state === "awaiting_correction") return "A correction is due";
  if (state === "awaiting_confirmation") return "A correction is waiting for confirmation";
  return null;
}

// Whether the invoice can no longer take this refund or credit: the server then refuses accepting either, and recording
// or confirming a credit (core decide_remedy, _refuse_void_credit). Declining, "not done" and releasing still go through.
export const remedyBlocked = (remedy, invoiceStatus) => remedy?.kind === "financial_correction"
  && (invoiceStatus === "void" || treatmentBlocked(remedy.method, invoiceStatus));

// Under review, who acts next on a service complaint. Both sides may have something to do at once: whoever raised it
// is named first, and stageOf says the rest. A shared view carries no remedies (core for_reader), so it cannot say.
// reworkStuck: the provider's own screen knows an accepted rework can't be recorded on it (Remedies.reworkStuck). The
// client's screen can't know that and still names the provider, so the provider is asked to tell them.
function nextOnComplaint(row, invoiceStatus, reworkStuck) {
  if (row.details_withheld) return { actor: null, task: "Remedies are withheld from this view, so it can't say who acts next." };
  const remedies = remediesOf(row);
  const states = remedies.map((item) => item.state);
  const offered = remedies.filter((item) => item.state === "offered");
  if (offered.some((item) => !remedyBlocked(item, invoiceStatus))) return { actor: "payer", task: "accept or decline each remedy offered" };
  if (offered.length) return { actor: "payer", task: "decline the remedy offered, which can't be accepted now" };
  const waiting = remedies.filter((item) => item.state === "awaiting_confirmation");
  if (waiting.some((item) => !remedyBlocked(item, invoiceStatus))) return { actor: "payer", task: "confirm the remedy was done, or say it was not" };
  if (waiting.length) return { actor: "payer", task: "release the remedy, which can't be confirmed now, or say it was not done" };
  const accepted = remedies.filter((item) => item.state === "accepted");
  const owed = accepted.filter((item) => !remedyBlocked(item, invoiceStatus) && !UNRECORDED.includes(item.method));
  if (owed.some((item) => !(reworkStuck && item.kind === "rework"))) return { actor: "provider", task: "do what was accepted and record it" };
  if (owed.length) return { actor: "payer", task: "release the accepted rework, which can't be recorded here now. Tell them in a response if you haven't" };
  if (accepted.length) return { actor: "payer", task: "release the accepted remedy, which can't be recorded on these screens" };
  if (states.some((state) => ["fulfilled", "done"].includes(state))) return { actor: "payer", task: "close the complaint if it is settled" };
  if (remedies.length) return { actor: "provider", task: "offer another remedy, or respond" };
  return { actor: "provider", task: (row.responses || []).length
    ? "offer a remedy, respond again, or ask for information" : "respond to the complaint or offer a remedy" };
}

// Who acts next and what they do, from the steps core/dispute_cases.py allows at each status.
export function nextStep(row, invoiceStatus, reworkStuck) {
  const outcome = row?.outcome?.state;
  const treatment = row?.treatment;
  switch (row?.status) {
    case "draft": return { actor: "payer", task: "send it to the provider, or withdraw it" };
    case "submitted": return { actor: "provider", task: "acknowledge that the case was received" };
    case "received": return { actor: "provider", task: row.kind === "service_complaint"
      ? "start the review, respond, offer a remedy, or ask for information" : "start the review, respond, or ask for information" };
    case "awaiting_information": return { actor: "payer", task: "answer the provider's question" };
    case "under_review":
      if (outcome === "proposed") return { actor: "payer", task: "accept the proposed outcome or appeal it" };
      if (treatment?.state === "awaiting_correction") {
        return { actor: "provider", task: `record the ${TREATMENT_TASK[treatment.kind] || "correction"} that was accepted` };
      }
      if (treatment?.state === "awaiting_confirmation") return { actor: "payer", task: "confirm the correction, or say it was not done" };
      if (row.kind === "service_complaint") return nextOnComplaint(row, invoiceStatus, reworkStuck);
      if (row.details_withheld) return { actor: "provider", task: "continue the review" };
      return { actor: "provider", task: (row.responses || []).length
        ? "propose an outcome, respond again, or ask for information" : "respond to the case" };
    case "resolved": case "partially_resolved": case "withdrawn":
      return { actor: null, task: "Closed. No one acts on it now." };
    default: return { actor: null, task: "No step on this screen applies to it." };
  }
}

// viewpoint: "payer" (acts for the payer side), "provider", or "reader" (reads only).
export function nextWords(row, viewpoint, invoiceStatus, reworkStuck) {
  const step = nextStep(row, invoiceStatus, reworkStuck);
  if (!step.actor) return step.task;
  const who = step.actor === viewpoint ? "you" : step.actor === "payer" ? openerOf(row) : "the provider";
  return `Next: ${who}, to ${step.task}.`;
}

const STEP_WORDS = {
  intake: "Started", classify: "Sent to the provider", protective_hold: "Named lines held",
  received: "Acknowledged by the provider", review: "Review started", information_requested: "Information asked for",
  information_provided: "Information given", evidence: "Evidence added", response: "Provider responded",
  outcome_proposed: "Outcome proposed", outcome_accepted: "Outcome accepted", obligation_treatment: "Correction due",
  appeal: "Outcome appealed", correction: "Correction recorded", outcome_reopened: "Accepted outcome reopened",
  correction_disputed: "Payer said the correction was not done", correction_confirmed: "Correction confirmed",
  remedy_offered: "Remedy offered", remedy_accepted: "Remedy accepted", remedy_declined: "Remedy declined",
  remedy_released: "Remedy released", remedy_recorded: "Remedy recorded as done",
  remedy_fulfilled: "Refund checked against the billing record", remedy_confirmed: "Remedy confirmed as done",
  remedy_disputed: "Remedy said not done",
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
