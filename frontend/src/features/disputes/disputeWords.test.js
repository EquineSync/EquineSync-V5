// FF-27-R008: the words each dispute status and step shows, checked against the
// steps backend/core/dispute_cases.py allows at each status.
import {
  carries, isServed, liveRemedies, nextStep, nextWords, openerOf, payerActs, refusal, remediesOf, remedyName, remedyRecord,
  remedyState, sentence, stageOf, statusOf, stepWords, treatmentBlocked,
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
  [row({ status: "received", kind: "service_complaint" }), "provider",
    "Next: the provider, to start the review, respond, offer a remedy, or ask for information.", "Next: you, to start the review, respond, offer a remedy, or ask for information."],
  [row({ status: "under_review", kind: "service_complaint" }), "provider",
    "Next: the provider, to respond to the complaint or offer a remedy.", "Next: you, to respond to the complaint or offer a remedy."],
  [row({ status: "under_review", kind: "service_complaint", responses: [{ text: "x" }] }), "provider",
    "Next: the provider, to offer a remedy, respond again, or ask for information.", "Next: you, to offer a remedy, respond again, or ask for information."],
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

// ---- remedies on a service complaint (FF-46-R010; core offer_remedy, decide_remedy, fulfil_remedy, confirm_remedy) ----

const remedy = (state, over = {}) => ({ id: `rmd_${state}`, kind: "rework", detail: "I will come back", state, ...over });
const complaint = (remedies, over = {}) => row({ kind: "service_complaint", status: "under_review", remedies, ...over });

// [remedy states on the case, what it waits on, who is next, the payer's words, the provider's words]
test.each([
  [["offered"], "A remedy is offered", "Next: you, to accept or decline each remedy offered.", "Next: the payer, to accept or decline each remedy offered."],
  [["accepted"], "An accepted remedy is still owed", "Next: the provider, to do what was accepted and record it.", "Next: you, to do what was accepted and record it."],
  [["awaiting_confirmation"], "A remedy is waiting to be confirmed",
    "Next: you, to confirm the remedy was done, or say it was not.", "Next: the payer, to confirm the remedy was done, or say it was not."],
  [["accepted", "offered"], "A remedy is offered. An accepted remedy is still owed",
    "Next: you, to accept or decline each remedy offered.", "Next: the payer, to accept or decline each remedy offered."],
  [["awaiting_confirmation", "accepted"], "An accepted remedy is still owed. A remedy is waiting to be confirmed",
    "Next: you, to confirm the remedy was done, or say it was not.", "Next: the payer, to confirm the remedy was done, or say it was not."],
  [["fulfilled", "declined"], null, "Next: you, to close the complaint if it is settled.", "Next: the payer, to close the complaint if it is settled."],
  [["done"], null, "Next: you, to close the complaint if it is settled.", "Next: the payer, to close the complaint if it is settled."],
  [["declined", "released"], null, "Next: the provider, to offer another remedy, or respond.", "Next: you, to offer another remedy, or respond."],
])("a complaint with remedies %j: what it waits on and who acts next", (states, stage, payerWords, providerWords) => {
  const c = complaint(states.map((state) => remedy(state)));
  expect(stageOf(c)).toBe(stage);
  expect(nextWords(c, "payer")).toBe(payerWords);
  expect(nextWords(c, "provider")).toBe(providerWords);
});

test("a shared view of a complaint carries no remedies, so it does not say who acts next", () => {
  const c = complaint(undefined, { details_withheld: true });
  expect(nextWords(c, "reader")).toBe("Remedies are withheld from this view, so it can't say who acts next.");
  expect(stageOf(c)).toBeNull();
});

test("on a visit complaint the one who decides a remedy is the horse's owner", () => {
  const c = complaint([remedy("offered")], { source: "provider_visit", invoice_id: null });
  expect(openerOf(c)).toBe("the horse's owner");
  expect(nextWords(c, "provider")).toBe("Next: the horse's owner, to accept or decline each remedy offered.");
});

test("every state the server gives a remedy has words, and each is told from the others", () => {
  const states = ["offered", "accepted", "awaiting_confirmation", "fulfilled", "done", "declined", "released", "withdrawn"];
  const words = states.map((state) => remedyState(remedy(state)));
  expect(words).toEqual(["Offered, not decided yet", "Accepted, not recorded as done yet", "Recorded as done, not confirmed yet",
    "Confirmed as done", "Accepted", "Declined", "Released, no longer owed", "Ended when the case was withdrawn"]);
  // A refund is settled by the billing record; the client is never asked to confirm it.
  expect(remedyState(remedy("fulfilled", { kind: "financial_correction", method: "refund" }))).toBe("Checked against the provider's billing record");
  expect(liveRemedies(complaint(states.map((state) => remedy(state)))).map((r) => r.state)).toEqual(["offered", "accepted", "awaiting_confirmation"]);
});

test("a remedy is named by what it is, a credit or a refund with its amount", () => {
  expect(remedyName(remedy("offered"))).toBe("Rework");
  expect(remedyName(remedy("offered", { kind: "apology" }))).toBe("Apology");
  expect(remedyName(remedy("offered", { kind: "financial_correction", method: "credit", amount: 10 }))).toBe("Credit · $10.00");
  expect(remedyName(remedy("offered", { kind: "financial_correction", method: "refund", amount: 20.5 }))).toBe("Refund · $20.50");
});

test("a record the client said was not done is an earlier round, not what was done", () => {
  const first = { fulfilled_at: "2026-12-03T10:00:00Z", note: "Credit on the next invoice" };
  expect(remedyRecord(remedy("accepted"))).toBeNull();
  expect(remedyRecord(remedy("awaiting_confirmation", first))).toMatchObject(first);
  expect(remedyRecord(remedy("accepted", { ...first, history: [{ ...first, reason: "No credit shows" }] }))).toBeNull();
  const second = { fulfilled_at: "2026-12-05T10:00:00Z", note: "Credit applied today" };
  expect(remedyRecord(remedy("awaiting_confirmation", { ...second, history: [{ ...first, reason: "No credit shows" }] }))).toMatchObject(second);
});

test("rows that are not remedies are left out, and a case with none has none", () => {
  expect(remediesOf(row())).toEqual([]);
  expect(remediesOf(complaint([null, "x", { kind: "rework" }, remedy("offered")]))).toEqual([remedy("offered")]);
});

test.each(["remedy_offered", "remedy_accepted", "remedy_declined", "remedy_released", "remedy_recorded", "remedy_fulfilled",
  "remedy_confirmed", "remedy_disputed"])("the recorded step %s has its own words", (step) => {
  expect(stepWords(step)).not.toBe(step.replace(/_/g, " "));
});

// What a resend checks (DisputeCaseView run): the id is kept until the case shown carries what was sent with it.
test.each([
  ["evidence", { evidence: [{ by: "owner-1", note: "Photo", request_id: "r-1" }] }],
  ["a response", { responses: [{ by: "prov-1", text: "I will look", request_id: "r-1" }] }],
  ["an offered remedy", { remedies: [{ id: "rmd_1", state: "declined", request_id: "r-1" }] }],
  ["a remedy's record", { remedies: [{ id: "rmd_1", state: "awaiting_confirmation", fulfil_request_id: "r-1" }] }],
  ["a record the client said was not done, replaced since", { remedies: [{ id: "rmd_1", state: "awaiting_confirmation",
    fulfil_request_id: "r-2", history: [{ fulfil_request_id: "r-1", reason: "No credit shows" }] }] }],
])("the case carries the request id of %s", (_, over) => {
  const shown = row({ kind: "service_complaint", ...over });
  expect(carries(shown, "r-1")).toBe(true);
  expect(carries(shown, "r-9")).toBe(false);
  expect(carries(shown, undefined)).toBe(false);   // nothing sent yet: items stored without an id are not it
});

test("a case with none of those fields carries nothing", () => {
  expect(carries(row({ responses: undefined }), "r-1")).toBe(false);
  expect(carries(null, "r-1")).toBe(false);
});

// A step these screens or the server can't take is not named as the next one (Remedies.jsx says the same inside).
test.each([
  ["a credit offered on a voided invoice", [{ id: "r1", kind: "financial_correction", method: "credit", state: "offered" }], "void", "Next: the payer, to decline the remedy offered, which can't be accepted now."],
  ["that credit and an apology, both offered", [{ id: "r1", kind: "financial_correction", method: "credit", state: "offered" }, { id: "r2", kind: "apology", state: "offered" }], "void", "Next: the payer, to accept or decline each remedy offered."],
  ["an accepted refund", [{ id: "r1", kind: "financial_correction", method: "refund", state: "accepted" }], "paid", "Next: the payer, to release the accepted remedy, which can't be recorded on these screens."],
  ["an accepted credit on a voided invoice", [{ id: "r1", kind: "financial_correction", method: "credit", state: "accepted" }], "void", "Next: the payer, to release the accepted remedy, which can't be recorded on these screens."],
  ["an accepted credit on an open invoice", [{ id: "r1", kind: "financial_correction", method: "credit", state: "accepted" }], "open", "Next: you, to do what was accepted and record it."],
  ["an accepted credit whose invoice is not known here", [{ id: "r1", kind: "financial_correction", method: "credit", state: "accepted" }], undefined, "Next: you, to do what was accepted and record it."],
  ["a refund and a rework, both accepted", [{ id: "r1", kind: "financial_correction", method: "refund", state: "accepted" }, { id: "r2", kind: "rework", state: "accepted" }], "paid", "Next: you, to do what was accepted and record it."],
  ["a recorded credit on a voided invoice", [{ id: "r1", kind: "financial_correction", method: "credit", state: "awaiting_confirmation" }], "void", "Next: the payer, to release the remedy, which can't be confirmed now, or say it was not done."],
])("who acts next on %s, as the provider reads it", (_, remedies, invoiceStatus, words) => {
  expect(nextWords(row({ kind: "service_complaint", status: "under_review", remedies }), "provider", invoiceStatus)).toBe(words);
});

// The provider's own screen knows when a rework can't be recorded; the client's can't, and still names the provider.
test.each([
  ["an accepted rework", [{ id: "r1", kind: "rework", state: "accepted" }], "Next: the payer, to release the accepted rework, which can't be recorded here now. Tell them in a response if you haven't."],
  ["that rework and an accepted credit", [{ id: "r1", kind: "rework", state: "accepted" }, { id: "r2", kind: "financial_correction", method: "credit", state: "accepted" }], "Next: you, to do what was accepted and record it."],
  ["that rework and an accepted refund", [{ id: "r1", kind: "rework", state: "accepted" }, { id: "r2", kind: "financial_correction", method: "refund", state: "accepted" }], "Next: the payer, to release the accepted rework, which can't be recorded here now. Tell them in a response if you haven't."],
  ["a rework already recorded", [{ id: "r1", kind: "rework", state: "awaiting_confirmation" }], "Next: the payer, to confirm the remedy was done, or say it was not."],
])("who acts next on %s when the provider can't record a rework", (_, remedies, words) => {
  const c = row({ kind: "service_complaint", status: "under_review", remedies });
  expect(nextWords(c, "provider", "paid", true)).toBe(words);
  expect(nextWords(c, "payer", "paid")).not.toContain("in a response");
});
