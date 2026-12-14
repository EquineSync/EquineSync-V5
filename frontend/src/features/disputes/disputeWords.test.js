// FF-27-R008: the words each dispute status and step shows, checked against the
// steps backend/core/dispute_cases.py allows at each status.
import {
  isServed, nextStep, nextWords, payerActs, refusal, sentence, stageOf, statusOf, treatmentBlocked,
} from "./disputeWords";

const row = (over = {}) => ({ id: "dsp_1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted",
  outcome: null, treatment: null, responses: [], ...over });

// [case, actor, payer's words, provider's words, a reader's words]
const NEXT = [
  [row({ status: "draft" }), "payer", "Next: you, to send it to the provider, or withdraw it.", "Next: the payer, to send it to the provider, or withdraw it."],
  [row({ status: "submitted" }), "provider", "Next: the provider, to acknowledge that the case was received.", "Next: you, to acknowledge that the case was received."],
  [row({ status: "received" }), "provider", "Next: the provider, to start the review, respond, or ask for information.", "Next: you, to start the review, respond, or ask for information."],
  [row({ status: "awaiting_information" }), "payer", "Next: you, to answer the provider's question.", "Next: the payer, to answer the provider's question."],
  [row({ status: "under_review" }), "provider", "Next: the provider, to respond to the case.", "Next: you, to respond to the case."],
  [row({ status: "under_review", responses: [{ text: "x" }] }), "provider",
    "Next: the provider, to propose an outcome, respond again, or ask for information.", "Next: you, to propose an outcome, respond again, or ask for information."],
  [row({ status: "under_review", kind: "service_complaint" }), "provider", "Next: the provider, to respond to the complaint.", "Next: you, to respond to the complaint."],
  [row({ status: "under_review", outcome: { state: "proposed" } }), "payer",
    "Next: you, to accept the proposed outcome or appeal it.", "Next: the payer, to accept the proposed outcome or appeal it."],
  [row({ status: "under_review", outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "refund" } }), "provider",
    "Next: the provider, to record the refund that was accepted.", "Next: you, to record the refund that was accepted."],
  [row({ status: "under_review", outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "other" } }), "provider",
    "Next: the provider, to record the correction that was accepted.", "Next: you, to record the correction that was accepted."],
  [row({ status: "under_review", outcome: { state: "accepted" }, treatment: { state: "awaiting_confirmation", kind: "credit" } }), "payer",
    "Next: you, to confirm the correction, or say it was not done.", "Next: the payer, to confirm the correction, or say it was not done."],
];

test.each(NEXT)("who acts next: %#", (c, actor, payerWords, providerWords) => {
  expect(nextStep(c).actor).toBe(actor);
  expect(nextWords(c, "payer")).toBe(payerWords);
  expect(nextWords(c, "provider")).toBe(providerWords);
  // A reader who only reads is never "you".
  expect(nextWords(c, "reader")).toBe(`Next: the ${actor}, ${payerWords.split(", ").slice(1).join(", ")}`);
});

test.each(["resolved", "partially_resolved", "withdrawn"])("a %s case is closed and no one acts next", (status) => {
  expect(nextStep(row({ status })).actor).toBeNull();
  for (const viewpoint of ["payer", "provider", "reader"]) expect(nextWords(row({ status }), viewpoint)).toBe("Closed. No one acts on it now.");
});

test("a status this screen never sets still reads in words, with no step offered", () => {
  const c = row({ status: "externally_confirmed" });
  expect(statusOf(c)).toEqual(["neutral", "externally confirmed"]);
  expect(nextWords(c, "payer")).toBe("No step on this screen applies to it.");
});

test("every status the server sets has words, not only a colour", () => {
  const words = Object.fromEntries(["draft", "submitted", "received", "under_review", "awaiting_information", "resolved",
    "partially_resolved", "withdrawn"].map((status) => [status, statusOf(row({ status }))[1]]));
  expect(words).toEqual({
    draft: "Draft, not sent", submitted: "Sent to the provider", received: "Received by the provider", under_review: "Under review",
    awaiting_information: "Waiting for information", resolved: "Resolved", partially_resolved: "Partially resolved", withdrawn: "Withdrawn",
  });
  expect(stageOf(row({ status: "under_review", outcome: { state: "proposed" } }))).toBe("An outcome is proposed");
  expect(stageOf(row({ status: "under_review", treatment: { state: "awaiting_correction" } }))).toBe("A correction is due");
  expect(stageOf(row({ status: "under_review", treatment: { state: "awaiting_confirmation" } }))).toBe("A correction is waiting for confirmation");
  expect(stageOf(row({ status: "received" }))).toBeNull();
});

test("a shared (withheld) view never guesses from the responses it cannot see", () => {
  expect(nextWords(row({ status: "under_review", details_withheld: true }), "reader")).toBe("Next: the provider, to continue the review.");
});

test("refusals: the server's own words in each of its shapes", () => {
  expect(refusal({ response: { data: { detail: "Someone else pays this invoice; they raise a dispute about it." } } }, "x"))
    .toBe("Someone else pays this invoice; they raise a dispute about it.");
  expect(refusal({ response: { data: { detail: [{ loc: ["body", "text"], msg: "String should have at least 1 character", type: "string_too_short" }] } } }, "x"))
    .toBe("text: String should have at least 1 character");
  expect(refusal({ response: { data: { detail: { code: "payment_required", message: "Add a payment method to start using EquineSync." } } } }, "x"))
    .toBe("Add a payment method to start using EquineSync.");
  expect(refusal(new Error("Network Error"), "fallback")).toBe("fallback");
  expect(refusal({ response: { data: { detail: "" } } }, "fallback")).toBe("fallback");
});

test("chargebacks and another writer's rows are never shown", () => {
  expect(isServed(row())).toBe(true);
  expect(isServed(row({ source: undefined }))).toBe(true);
  expect(isServed(row({ source: "provider_visit", kind: "service_complaint" }))).toBe(true);
  expect(isServed(row({ kind: "chargeback" }))).toBe(false);
  expect(isServed(row({ source: "processor" }))).toBe(false);
  expect(isServed(null)).toBe(false);
});

test("who acts for the payer side follows the invoice's payer_access, else the reader's own invoice", () => {
  const c = row({ opened_by: "designee", invoice_owner_id: "owner", invoice_id: "pinv-1" });
  expect(payerActs(c, "designee", { "pinv-1": { payer_access: { access: "payer" } } })).toBe(true);
  expect(payerActs(c, "owner", { "pinv-1": { payer_access: { access: "owner_view" } } })).toBe(false);
  expect(payerActs(c, "owner", { "pinv-1": { id: "pinv-1" } })).toBe(true);           // switch off: the owner pays again
  expect(payerActs(c, "owner", {})).toBe(false);                                         // not on the reader's card: reads only
  // The opener of an invoice case whose invoice is not on their card no longer pays it (core _party_given).
  expect(payerActs(c, "designee", {})).toBe(false);
  expect(payerActs(c, "designee", { "pinv-other": { id: "pinv-other" } })).toBe(false);
  expect(payerActs(row({ opened_by: "owner", invoice_id: null, source: "provider_visit" }), "owner", {})).toBe(true);
  expect(payerActs(row({ details_withheld: true }), "owner", { "pinv-1": { payer_access: { access: "payer" } } })).toBe(false);
});

test("an invoice that can no longer take the accepted treatment (core _feasible)", () => {
  expect(treatmentBlocked("refund", "open")).toBe(true);
  expect(treatmentBlocked("refund", "paid")).toBe(false);
  expect(treatmentBlocked("refund", "refunded")).toBe(false);
  expect(treatmentBlocked("void", "paid")).toBe(true);
  expect(treatmentBlocked("void", "void")).toBe(true);
  expect(treatmentBlocked("void", "open")).toBe(false);
  expect(treatmentBlocked("credit", "void")).toBe(false);
  expect(treatmentBlocked("refund", undefined)).toBe(false);
});

test("a visit complaint names the horse's owner, not a payer", () => {
  const visit = row({ kind: "service_complaint", source: "provider_visit", invoice_id: null, status: "awaiting_information" });
  expect(nextWords(visit, "provider")).toBe("Next: the horse's owner, to answer the provider's question.");
  expect(nextWords(visit, "payer")).toBe("Next: you, to answer the provider's question.");
});

// sentence(): the server's 404 sentences ("Case not found") carry no full stop, and the screen joins a second sentence
// after them (DisputeCaseView.run).
test.each([
  ["Case not found", "Case not found."],
  ["The case changed.", "The case changed."],
  ["Is it still open?", "Is it still open?"],
  ["Stop!", "Stop!"],
  ["  Case not found  ", "Case not found."],
])("sentence(%j) is %j", (words, expected) => {
  expect(sentence(words)).toBe(expected);
});

test.each([[undefined], [null], [""], ["   "], [404], [{ message: "Case not found" }]])(
  "sentence(%j) is empty: there are no words to end, and nothing is thrown", (words) => {
    expect(sentence(words)).toBe("");
  });
