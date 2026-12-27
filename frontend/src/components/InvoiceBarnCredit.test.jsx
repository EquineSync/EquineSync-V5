// FF-34-R004 PR 2 (item 6 on #1670): the billing person's view of an invoice payer's barn credit, inside the invoice
// row on Billing. Shown only once GET /invoices/{id}/barn-credit answers 200 (404 with the switch off or on a trainer's
// invoice, 403 without the barn's invoice authority). Record Overpayment and Propose Transfer also need the read's
// can_record_overpayment / can_propose_transfer (the payment guard; the lead on #1670, 7903775290). Each test names the
// call and the words it expects, so removing either fails it.
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager-1", barn_id: "barn-1", role: "barn_manager" } }) }));
import { api } from "../lib/api";
import InvoiceBarnCredit from "./InvoiceBarnCredit";

const READ = "/invoices/inv-1/barn-credit";
const CANDIDATES = "/billing/responsibility-candidates";
const APPLY = "/invoices/inv-1/apply-barn-credit";
const TRANSFER = "/invoices/inv-1/barn-credit-transfers";
const OVERPAY = "/invoices/inv-1/overpayment";
const APPROVALS = "/invoices/inv-1/barn-credit-refund-approvals";
const CONSENT = "Guardian or consent setup is required before";

const invoice = (remaining = 4000, overrides = {}) => ({
  id: "inv-1", barn_id: "barn-1", status: "open", currency: "USD", owner_id: "payer-1",
  financial_projection: {
    version: "invoice-financial-projection-v1", invoice_id: "inv-1", issuer_kind: "facility", issuer_id: "barn-1", currency: "USD",
    state: remaining ? "payable" : "zero_balance", collectable: Boolean(remaining), collection_hold: null,
    issued_amount_cents: 4000, recorded_payment_cents: 4000 - remaining, recorded_credit_cents: 0, recorded_return_cents: 0,
    recorded_refund_cents: 0, returned_payment_fee_due_cents: 0, remaining_service_amount_cents: remaining,
    quote: remaining ? { proceeds_cents: remaining, platform_service_fee_cents: 200, buyer_price_cents: remaining + 200 } : null,
  },
  ...overrides,
});
const credit = (fields = {}) => ({ payer_user_id: "payer-1", balance_cents: 2500, entries: [], can_record_overpayment: true,
  can_propose_transfer: true, can_refund: true, ...fields });
const people = [
  { id: "payer-1", full_name: "Pat Payer", role: "horse_owner" },
  { id: "manager-1", full_name: "Mia Manager", role: "barn_manager" },
  { id: "rider-2", full_name: "Sam Rider", role: "rider" },
];

function serve({ read = credit(), readError, candidates = people, candidatesError, approvals = [], approvalsError } = {}) {
  api.get.mockImplementation((url) => {
    if (url === READ) return readError ? Promise.reject(readError) : Promise.resolve({ data: read });
    if (url === CANDIDATES) return candidatesError ? Promise.reject(candidatesError) : Promise.resolve({ data: candidates });
    if (url === APPROVALS) return approvalsError ? Promise.reject(approvalsError) : Promise.resolve({ data: approvals });
    return Promise.reject(new Error(`unexpected read ${url}`));
  });
}
const status = (code, detail = "Not found") => ({ response: { status: code, data: { detail } } });
// Let every read the panel made answer, so "shows nothing" is checked after the answer, not while it is still loading.
const settle = () => act(async () => { for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 0)); });

beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockResolvedValue({ data: {} });
});

test.each([[404, "the switch is off, or a trainer's invoice"], [403, "no authority over this invoice"]])(
  "an answer of %i (%s) shows nothing", async (code) => {
    serve({ readError: status(code) });
    const { container } = render(<InvoiceBarnCredit invoice={invoice()} />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(READ, expect.anything()));
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

test("an invoice with no payer shows nothing: nobody holds credit for it", async () => {
  serve({ read: { payer_user_id: null, balance_cents: 0, entries: [] } });
  const { container } = render(<InvoiceBarnCredit invoice={invoice()} />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(READ, expect.anything()));
  await settle();
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalledWith(CANDIDATES, expect.anything());   // no payer, so no recipient to choose
});

test.each([
  ["figures that are not whole cents", credit({ balance_cents: 12.5 })],
  ["a guard answer that is not true or false", credit({ can_propose_transfer: "yes" })],
])("any other failure, or %s, says so and can be read again", async (_why, read) => {
  serve({ read });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("The payer's barn credit is unavailable right now.");
  serve();
  await userEvent.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await screen.findByTestId("invoice-barn-credit-balance")).toHaveTextContent("The payer's credit with this barn: $25.00");
});

test("the payer's balance and its history are shown in dollars from cents, in the barn's words", async () => {
  serve({ read: credit({ entries: [
    { id: "e1", kind: "surplus", amount_cents: 2000, at: "2026-12-01T10:00:00Z" },
    { id: "e2", kind: "transferred_in", amount_cents: 1000, at: "2026-12-02T10:00:00Z" },
    { id: "e3", kind: "applied", amount_cents: 500, at: "2026-12-03T10:00:00Z" },
    { id: "e4", kind: "something_new", amount_cents: 100, at: "2026-12-04T10:00:00Z" },
  ] }) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const panel = await screen.findByTestId("invoice-barn-credit");
  expect(within(panel).getByRole("heading", { name: "Barn Credit" })).toBeInTheDocument();
  expect(screen.getByTestId("invoice-barn-credit-balance")).toHaveTextContent("The payer's credit with this barn: $25.00");
  expect(screen.getByTestId("invoice-barn-credit-entry-e1").textContent).toContain("Paid more than an invoice owed");
  expect(screen.getByTestId("invoice-barn-credit-entry-e1").textContent).toContain("+$20.00");
  expect(screen.getByTestId("invoice-barn-credit-entry-e2").textContent).toContain("Moved to the payer");
  expect(screen.getByTestId("invoice-barn-credit-entry-e3").textContent).toContain("Applied to an invoice");
  expect(screen.getByTestId("invoice-barn-credit-entry-e3").textContent).toContain("−$5.00");
  expect(screen.getByTestId("invoice-barn-credit-entry-e4").textContent).toContain("Credit changed");
});

test("a history of 100 entries says only the newest 100 are shown", async () => {
  const many = Array.from({ length: 100 }, (_, i) => ({ id: `e${i}`, kind: "surplus", amount_cents: 1, at: "2026-12-01T10:00:00Z" }));
  serve({ read: credit({ entries: many }) });
  const first = render(<InvoiceBarnCredit invoice={invoice()} />);
  expect(await screen.findByTestId("invoice-barn-credit")).toHaveTextContent("Only the newest 100 entries are shown.");
  first.unmount();
  serve({ read: credit({ entries: many.slice(0, 99) }) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  expect(await screen.findByTestId("invoice-barn-credit")).not.toHaveTextContent("Only the newest");
});

test("Apply Credit is offered only while the payer has credit and the invoice owes something", async () => {
  serve({ read: credit({ balance_cents: 0, entries: [{ id: "e1", kind: "applied", amount_cents: 100, at: "2026-12-01T10:00:00Z" }] }) });
  const first = render(<InvoiceBarnCredit invoice={invoice()} />);
  await screen.findByTestId("invoice-barn-credit");
  expect(screen.queryByRole("button", { name: "Apply Credit" })).not.toBeInTheDocument();
  first.unmount();

  serve();
  const second = render(<InvoiceBarnCredit invoice={invoice(0, { status: "paid" })} />);
  await screen.findByTestId("invoice-barn-credit");
  expect(screen.queryByRole("button", { name: "Apply Credit" })).not.toBeInTheDocument();
  second.unmount();

  serve();
  render(<InvoiceBarnCredit invoice={invoice(4000, { status: "overdue" })} />);
  expect(await screen.findByRole("button", { name: "Apply Credit" })).toBeInTheDocument();
});

async function fill(form, values) {
  for (const [label, value] of Object.entries(values)) {
    const field = within(form).getByLabelText(label);
    if (field.tagName === "SELECT") await userEvent.selectOptions(field, value);
    else if (value) await userEvent.type(field, value);
  }
  await userEvent.click(within(form).getByRole("button", { name: "Continue" }));
}

async function openApply(amount, reason = "Use the payer's credit") {
  await userEvent.click(await screen.findByRole("button", { name: "Apply Credit" }));
  const form = screen.getByTestId("invoice-barn-credit-apply");
  await fill(form, { "Amount ($)": amount, Reason: reason });
  return form;
}

test("Apply Credit asks once more, then sends cents with its confirmation, reads the credit again and tells the page", async () => {
  serve();
  const onChanged = jest.fn();
  render(<InvoiceBarnCredit invoice={invoice()} onChanged={onChanged} />);
  const form = await openApply("12.50");
  expect(form).toHaveTextContent("Applying $12.50 of the payer's credit lowers what this invoice owes.");
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Apply" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(APPLY,
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,128}$/), amount_cents: 1250, reason: "Use the payer's credit", confirmed: true },
    expect.anything()));
  await waitFor(() => expect(onChanged).toHaveBeenCalled());
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === READ)).toHaveLength(2));
  expect(await screen.findByRole("status")).toHaveTextContent("Applied $12.50 of the payer's credit to this invoice.");
});

test.each([
  ["abc", "Enter an amount in dollars, like 12.50."],
  ["1.999", "Use no more than two decimal places for the amount."],
  ["1e17", "This amount is too large to save accurately."],
  ["0", "Enter an amount greater than zero."],
  ["30", "The payer's credit with this barn is $25.00, less than that."],
])("Apply Credit refuses %s before sending: %s", async (amount, words) => {
  serve({ read: credit({ balance_cents: 2500 }) });
  render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  const form = await openApply(amount);
  expect(within(form).getByRole("alert")).toHaveTextContent(words);
  expect(within(form).queryByRole("button", { name: "Confirm Apply" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("Apply Credit refuses more than the invoice owes, and a reason under three letters, before sending", async () => {
  serve({ read: credit({ balance_cents: 9000 }) });
  render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  let form = await openApply("45");
  expect(within(form).getByRole("alert")).toHaveTextContent("This invoice owes $40.00, less than that.");
  await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  form = await openApply("5", "ok");
  expect(within(form).getByRole("alert")).toHaveTextContent("Enter a reason of at least 3 characters.");
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused Apply shows the server's words, and sending it again is a new request", async () => {
  serve();
  api.post.mockRejectedValueOnce(status(409, "This application was refused and its credit given back; ask again as a new request"));
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openApply("10");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Apply" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("ask again as a new request");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Apply" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const ids = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(ids[0]).not.toBe(ids[1]);   // that id can never succeed again
});

test.each([
  ["no answer came back", { message: "Network Error" }],
  ["the server failed", status(503, "Service unavailable")],
  ["the request timed out (408)", status(408, "Request Timeout")],
  ["the server asked to slow down (429)", status(429, "Too Many Requests")],
  ["the invoice was busy", status(409, "This invoice is being updated; repeat the same request to finish it")],
])("when %s, sending it again is the same request, so it is never applied twice", async (_why, failure) => {
  serve();
  api.post.mockRejectedValueOnce(failure);
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openApply("10");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Apply" }));
  expect(await within(form).findByRole("alert")).toBeInTheDocument();
  await userEvent.click(within(form).getByRole("button", { name: "Check Again" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const ids = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(ids[0]).toBe(ids[1]);
});

test("after an answer that may not have arrived, the panel reads the credit again and tells the page", async () => {
  serve();
  const onChanged = jest.fn();
  api.post.mockRejectedValueOnce({ message: "Network Error" });
  render(<InvoiceBarnCredit invoice={invoice()} onChanged={onChanged} />);
  const form = await openApply("10");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Apply" }));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === READ)).toHaveLength(2));
  expect(onChanged).toHaveBeenCalled();
});

// The lead on #2223 (8023789764): while an answer is uncertain, nothing may turn the request into a new one. A new id
// could do it twice if the first was done and only its answer was lost.
const FORMS = [
  ["Apply Credit", () => openApply("10"), "Confirm Apply", APPLY],
  ["Propose Transfer", () => openTransfer("7"), "Confirm Proposal", TRANSFER],
  ["Record Overpayment", () => openOverpayment(), "Confirm Payment", OVERPAY],
];
const UNCERTAIN = [["no answer came back", { message: "Network Error" }], ["the server failed (500)", status(500, "Internal Server Error")]];
test.each(FORMS.flatMap(([name, open, confirm, url]) => UNCERTAIN.map(([why, failure]) => [name, why, open, confirm, url, failure])))(
  "%s, when %s: Back is gone, the fields are locked, and Check Again sends the same body and id",
  async (_name, _why, open, confirm, url, failure) => {
    serve();
    api.post.mockRejectedValueOnce(failure);
    render(<InvoiceBarnCredit invoice={invoice(4000)} />);
    const form = await open();
    await userEvent.click(within(form).getByRole("button", { name: confirm }));
    expect(await within(form).findByRole("alert")).toBeInTheDocument();
    expect(within(form).queryByRole("button", { name: "Back" })).not.toBeInTheDocument();
    expect(within(form).queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    const fields = [...form.querySelectorAll("input, select")];
    expect(fields.length).toBeGreaterThan(0);
    fields.forEach((field) => expect(field).toBeDisabled());
    await userEvent.type(within(form).getByLabelText(/Amount/), "1");   // a locked field takes nothing
    await userEvent.click(within(form).getByRole("button", { name: "Check Again" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    const [[firstUrl, first], [secondUrl, second]] = api.post.mock.calls;
    expect([firstUrl, secondUrl]).toEqual([url, url]);
    expect(second).toEqual(first);
  });

test("each step moves focus: the confirmation after Continue, the first field after Back", async () => {
  serve();
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openApply("10");
  expect(document.activeElement).toHaveTextContent("Applying $10.00 of the payer's credit lowers what this invoice owes.");
  await userEvent.click(within(form).getByRole("button", { name: "Back" }));
  expect(document.activeElement).toBe(within(form).getByLabelText("Amount ($)"));
});

test("Propose Transfer lists the barn's adults, never the invoice's payer or the person signed in", async () => {
  serve();
  render(<InvoiceBarnCredit invoice={invoice()} />);
  await userEvent.click(await screen.findByRole("button", { name: "Propose Transfer" }));
  const form = screen.getByTestId("invoice-barn-credit-transfer");
  const options = within(within(form).getByLabelText("Move to")).getAllByRole("option").map((o) => o.textContent);
  expect(options).toEqual(["Choose a person", "Sam Rider"]);
});

test.each([
  ["the candidates read is refused", { candidatesError: status(403) }],
  ["nobody but the payer and the person signed in", { candidates: people.slice(0, 2) }],
  ["the payer holds no credit", { read: credit({ balance_cents: 0, entries: [{ id: "e1", kind: "applied", amount_cents: 1, at: "2026-12-01T10:00:00Z" }] }) }],
  ["the read gave no guard answer for it", { read: (({ can_propose_transfer, ...rest }) => rest)(credit()) }],
])("Propose Transfer is not offered when %s", async (_why, served) => {
  serve(served);
  render(<InvoiceBarnCredit invoice={invoice()} />);
  await screen.findByTestId("invoice-barn-credit");
  await settle();
  expect(screen.queryByRole("button", { name: "Propose Transfer" })).not.toBeInTheDocument();
  expect(screen.getByTestId("invoice-barn-credit")).not.toHaveTextContent(CONSENT);
});

test.each([
  ["the payer holds no credit", credit({ balance_cents: 0 })],
  ["the guard refuses a transfer", credit({ can_propose_transfer: false })],
  ["the read gave no guard answer for it", (({ can_propose_transfer, ...rest }) => rest)(credit())],
])("the recipients aren't read when no transfer could be offered: %s", async (_why, read) => {
  serve({ read });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  await screen.findByTestId("invoice-barn-credit");
  await settle();
  expect(api.get).not.toHaveBeenCalledWith(CANDIDATES, expect.anything());
});

async function openTransfer(amount, person = "Sam Rider", reason = "Split the lesson credit") {
  await userEvent.click(await screen.findByRole("button", { name: "Propose Transfer" }));
  const form = screen.getByTestId("invoice-barn-credit-transfer");
  await fill(form, { ...(person ? { "Move to": person } : {}), "Amount ($)": amount, Reason: reason });
  return form;
}

test("Propose Transfer asks once more, says nothing moves until the payer accepts, then sends it", async () => {
  serve();
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openTransfer("7");
  expect(form).toHaveTextContent("This asks the payer to move $7.00 of their credit to Sam Rider. Nothing moves unless the payer accepts.");
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Proposal" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(TRANSFER,
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,128}$/), recipient_user_id: "rider-2", amount_cents: 700,
      reason: "Split the lesson credit", confirmed: true },
    expect.anything()));
  expect(await screen.findByRole("status")).toHaveTextContent("Sent to the payer to answer. Nothing moves unless they accept.");
});

test("Propose Transfer needs a person and no more than the payer's credit before it sends", async () => {
  serve();
  render(<InvoiceBarnCredit invoice={invoice()} />);
  let form = await openTransfer("7", null);
  expect(within(form).getByRole("alert")).toHaveTextContent("Choose who would receive the credit.");
  await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  form = await openTransfer("26");
  expect(within(form).getByRole("alert")).toHaveTextContent("The payer's credit with this barn is $25.00, less than that.");
  expect(api.post).not.toHaveBeenCalled();
});

test("a recipient the server finds ineligible (422) is refused in the server's own words", async () => {
  serve();
  api.post.mockRejectedValueOnce(status(422, "Credit can move only to another adult with an account at this barn"));
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openTransfer("7");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Proposal" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("Credit can move only to another adult with an account at this barn");
});

async function openOverpayment(values = {}) {
  await userEvent.click(await screen.findByRole("button", { name: "Record Overpayment" }));
  const form = screen.getByTestId("invoice-barn-credit-overpayment");
  await fill(form, { "Amount received ($)": "55", "How it was received": "Check", "Date received": "2026-12-20",
    Reason: "Paid by check above the bill", "Supporting record": "Check 1042", ...values });
  return form;
}

test("Record Overpayment says what settles the invoice and what becomes credit, then sends it once confirmed", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: { state: "completed", credit: { id: "c1", kind: "surplus", amount_cents: 1500 } } });
  const onChanged = jest.fn();
  render(<InvoiceBarnCredit invoice={invoice(4000)} onChanged={onChanged} />);
  const form = await openOverpayment();
  expect(form).toHaveTextContent("Recording $55.00 received: $40.00 pays this invoice as it stands now, and $15.00 becomes the payer's credit with this barn.");
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Payment" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(OVERPAY,
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,128}$/), amount_received_cents: 5500, payment_method: "check",
      received_date: "2026-12-20", reason: "Paid by check above the bill", evidence_reference: "Check 1042", confirmed: true },
    expect.anything()));
  await waitFor(() => expect(onChanged).toHaveBeenCalled());
  expect(await screen.findByRole("status")).toHaveTextContent("Recorded $55.00 received. $15.00 is now the payer's credit with this barn.");
});

test("the credit Record Overpayment reports is the server's, which counts what the invoice owed when it arrived", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: { state: "completed", credit: { id: "c1", kind: "surplus", amount_cents: 2500 } } });
  render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  const form = await openOverpayment();
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Payment" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Recorded $55.00 received. $25.00 is now the payer's credit with this barn.");
});

test("an overpayment whose answer may not have arrived stays open to finish, even once the invoice reads as paid", async () => {
  serve();
  api.post.mockRejectedValueOnce({ message: "Network Error" });
  const { rerender } = render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  const form = await openOverpayment();
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Payment" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("The payment could not be recorded. Try again; the same request is never recorded twice.");
  rerender(<InvoiceBarnCredit invoice={invoice(0, { status: "paid" })} />);   // the payment was written; the credit was not
  await settle();
  const still = screen.getByTestId("invoice-barn-credit-overpayment");
  await userEvent.click(within(still).getByRole("button", { name: "Check Again" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const ids = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(ids[0]).toBe(ids[1]);
});

test.each([
  ["no more than the invoice owes", { "Amount received ($)": "40" }, "That is not more than this invoice owes ($40.00). Record it as a payment instead."],
  ["no way it was received", { "How it was received": "Choose how it was received" }, "Choose how the money was received."],
  ["no date received", { "Date received": "" }, "Enter the date the money was received."],
  ["a short supporting record", { "Supporting record": "ab" }, "Enter the supporting record, at least 3 characters."],
])("Record Overpayment refuses %s before sending", async (_why, values, words) => {
  serve();
  render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  const form = await openOverpayment(values);
  expect(within(form).getByRole("alert")).toHaveTextContent(words);
  expect(api.post).not.toHaveBeenCalled();
});

test("Record Overpayment is offered only while the invoice owes something and the read's guard answer is true", async () => {
  serve({ read: credit({ balance_cents: 0 }) });
  const first = render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  expect(await screen.findByRole("button", { name: "Record Overpayment" })).toBeInTheDocument();   // no credit needed
  first.unmount();
  serve();
  const second = render(<InvoiceBarnCredit invoice={invoice(0, { status: "paid" })} />);
  await screen.findByTestId("invoice-barn-credit");
  expect(screen.queryByRole("button", { name: "Record Overpayment" })).not.toBeInTheDocument();
  second.unmount();
  serve({ read: (({ can_record_overpayment, ...rest }) => rest)(credit()) });
  render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  await screen.findByTestId("invoice-barn-credit");
  expect(screen.queryByRole("button", { name: "Record Overpayment" })).not.toBeInTheDocument();
  expect(screen.getByTestId("invoice-barn-credit")).not.toHaveTextContent(CONSENT);
});

test.each([
  [{ can_record_overpayment: false, can_propose_transfer: false }, "Guardian or consent setup is required before an overpayment can be recorded or a transfer proposed on this invoice.", ["Record Overpayment", "Propose Transfer"]],
  [{ can_record_overpayment: false }, "Guardian or consent setup is required before an overpayment can be recorded on this invoice.", ["Record Overpayment"]],
  [{ can_propose_transfer: false }, "Guardian or consent setup is required before a transfer can be proposed on this invoice.", ["Propose Transfer"]],
])("where the guard refuses (%j), the control is missing and one line says why", async (flags, words, missing) => {
  serve({ read: credit(flags) });
  render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  const panel = await screen.findByTestId("invoice-barn-credit");
  await settle();
  expect(within(panel).getByTestId("invoice-barn-credit-consent")).toHaveTextContent(words);
  for (const name of missing) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Apply Credit" })).toBeInTheDocument();   // Apply has no payment guard
});

test("the guard's own refusal after the panel opened shows in its words", async () => {
  serve();
  api.post.mockRejectedValueOnce(status(403, { code: "guardian_minor_workflow_blocked",
    message: "Guardian or consent setup is required before this action can be completed." }));
  render(<InvoiceBarnCredit invoice={invoice(4000)} />);
  const form = await openOverpayment();
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Payment" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("Guardian or consent setup is required before this action can be completed.");
});


// FF-34-R004 PR 3: a refund above the threshold waits for a second person with the barn's billing authority
// (GET /invoices/{id}/barn-credit-refund-approvals; POST .../{approval_id}/{approve|close}). Deciding adds the payment
// guard for refunds, so its controls need the read's can_refund.
const approval = (fields = {}) => ({ id: "ap-1", invoice_id: "inv-1", surplus_entry_id: "lot-1", amount_cents: 60000,
  payment_method: "check", reason: "Refund the extra check", state: "pending", requested_by: "manager-2", decided_by: null,
  created_at: "2026-12-20T10:00:00Z", decided_at: null, ...fields });

test("a refund waiting for a second approval says how much and how it goes back, with Approve and Decline for others", async () => {
  serve({ approvals: [approval()] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  expect(row).toHaveTextContent("A refund of $600.00 is waiting for a second approval. It goes back by the original payment method (Check).");
  expect(row).toHaveTextContent("Reason: Refund the extra check");
  expect(within(row).getByRole("button", { name: "Approve" })).toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Decline" })).toBeInTheDocument();
  expect(within(row).queryByRole("button", { name: "Withdraw" })).not.toBeInTheDocument();
});

test.each([
  ["Approve", "approve", "Approving records this refund of $600.00 by the original payment method. It can't be undone here.", "The refund was approved and recorded."],
  ["Decline", "close", "Declining closes this request. Nothing is refunded.", "The refund request was declined."],
])("%s asks once more, then sends the decision, reads again and tells the page", async (label, decision, words, done) => {
  serve({ approvals: [approval()] });
  const onChanged = jest.fn();
  render(<InvoiceBarnCredit invoice={invoice()} onChanged={onChanged} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  await userEvent.click(within(row).getByRole("button", { name: label }));
  expect(row).toHaveTextContent(words);
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(within(row).getByRole("button", { name: `Confirm ${label}` }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${APPROVALS}/ap-1/${decision}`, {}, expect.anything()));
  await waitFor(() => expect(onChanged).toHaveBeenCalled());
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === APPROVALS)).toHaveLength(2));
  expect(await screen.findByRole("status")).toHaveTextContent(done);
});

test("the person who asked sees only Withdraw on their own request", async () => {
  serve({ approvals: [approval({ requested_by: "manager-1" })] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  expect(within(row).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(within(row).queryByRole("button", { name: "Decline" })).not.toBeInTheDocument();
  await userEvent.click(within(row).getByRole("button", { name: "Withdraw" }));
  expect(row).toHaveTextContent("Withdrawing closes your request. Nothing is refunded.");
  await userEvent.click(within(row).getByRole("button", { name: "Confirm Withdraw" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${APPROVALS}/ap-1/close`, {}, expect.anything()));
  expect(await screen.findByRole("status")).toHaveTextContent("Your refund request was withdrawn.");
});

test("the invoice's payer is never offered Approve on a refund of their own credit", async () => {
  serve({ read: credit({ payer_user_id: "manager-1" }), approvals: [approval()] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  expect(within(row).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Decline" })).toBeInTheDocument();
});

test("where the guard refuses refunds, no decision is offered and one line says why", async () => {
  serve({ read: credit({ can_refund: false }), approvals: [approval()] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  for (const name of ["Approve", "Decline", "Withdraw"]) expect(within(row).queryByRole("button", { name })).not.toBeInTheDocument();
  expect(screen.getByTestId("invoice-barn-credit-consent")).toHaveTextContent(
    "Guardian or consent setup is required before a refund can be recorded or decided on this invoice.");
});

test("decided requests show what happened, with no controls", async () => {
  serve({ approvals: [
    approval({ id: "ap-a", state: "approved", decided_by: "manager-1" }), approval({ id: "ap-d", state: "declined" }),
    approval({ id: "ap-w", state: "withdrawn" }), approval({ id: "ap-e", state: "expired" }),
  ] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  expect(await screen.findByTestId("invoice-barn-credit-approval-ap-a")).toHaveTextContent("A refund of $600.00: approved and recorded.");
  expect(screen.getByTestId("invoice-barn-credit-approval-ap-d")).toHaveTextContent("A refund of $600.00: declined.");
  expect(screen.getByTestId("invoice-barn-credit-approval-ap-w")).toHaveTextContent("A refund of $600.00: withdrawn.");
  expect(screen.getByTestId("invoice-barn-credit-approval-ap-e")).toHaveTextContent("A refund of $600.00: expired.");
  expect(within(screen.getByTestId("invoice-barn-credit-approvals")).queryAllByRole("button")).toHaveLength(0);
});

test.each([
  ["no longer waiting (409)", status(409, "This refund is no longer waiting for approval")],
  ["no answer came back", { message: "Network Error" }],
])("a decision that fails (%s) shows why and reads the list again", async (_why, failure) => {
  serve({ approvals: [approval()] });
  api.post.mockRejectedValueOnce(failure);
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  await userEvent.click(within(row).getByRole("button", { name: "Approve" }));
  await userEvent.click(within(row).getByRole("button", { name: "Confirm Approve" }));
  expect(await within(row).findByRole("alert")).toHaveTextContent(
    failure.response ? "This refund is no longer waiting for approval" : "The decision could not be confirmed. The list was read again; check it before deciding again.");
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === APPROVALS)).toHaveLength(2));
});

test("with no requests, or the list refused, the panel shows no approvals section", async () => {
  serve({ approvalsError: status(404) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  await screen.findByTestId("invoice-barn-credit");
  await settle();
  expect(screen.queryByTestId("invoice-barn-credit-approvals")).not.toBeInTheDocument();
});

test("with no guard answer for refunds, no decision is offered and nothing is said about consent", async () => {
  serve({ read: (({ can_refund, ...rest }) => rest)(credit()), approvals: [approval()] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  expect(within(row).queryAllByRole("button")).toHaveLength(0);
  expect(screen.queryByTestId("invoice-barn-credit-consent")).not.toBeInTheDocument();
});

// FF-34-R004 PR 3 (the lead on #1670, 8026924272): each lot of credit from this invoice says what a refund of it can
// still take (remaining_cents) and whether a stopped return holds it (held), so the panel offers only what the route
// can do: Refund up to what is left, Payment Came Back on a payment whose excess made credit, Release on a held lot.
const REFUNDS = "/invoices/inv-1/barn-credit-refunds";
const RETURNED = "/invoices/inv-1/barn-credit-surplus-returned";
const lot = (fields = {}) => ({ id: "lot-1", kind: "surplus", amount_cents: 5000, at: "2026-12-01T10:00:00Z", invoice_id: "inv-1",
  payment_method: "check", payment_entry_id: "pay-1", remaining_cents: 2000, held: false, ...fields });
const withLots = (...lots) => credit({ entries: lots });

test("each lot from this invoice says how it was paid and what is left of it; lots from other invoices aren't listed", async () => {
  serve({ read: withLots(lot(), lot({ id: "lot-2", invoice_id: "inv-9" })) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-lot-lot-1");
  expect(row).toHaveTextContent("Paid on this invoice by Check: $20.00 of $50.00 left.");
  expect(screen.queryByTestId("invoice-barn-credit-lot-lot-2")).not.toBeInTheDocument();
});

test("a spent lot offers no Refund; a lot that isn't held offers no Release", async () => {
  serve({ read: withLots(lot({ remaining_cents: 0 })) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-lot-lot-1");
  expect(within(row).queryByRole("button", { name: "Refund" })).not.toBeInTheDocument();
  expect(within(row).queryByRole("button", { name: "Release" })).not.toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Payment Came Back" })).toBeInTheDocument();
});

async function openLotForm(rowId, button, values) {
  const row = await screen.findByTestId(`invoice-barn-credit-lot-${rowId}`);
  await userEvent.click(within(row).getByRole("button", { name: button }));
  const form = screen.getByTestId(`invoice-barn-credit-${button === "Refund" ? "refund" : button === "Release" ? "release" : "returned"}`);
  await fill(form, values);
  return form;
}
const REFUND_VALUES = { "Amount ($)": "20", "Refund date": "2026-12-22", Reason: "Paid the extra back", "Supporting record": "Check 2001" };

test("a partly spent lot offers Refund up to what is left, then records it once confirmed", async () => {
  serve({ read: withLots(lot()) });
  api.post.mockResolvedValueOnce({ data: { state: "completed", credit: { id: "r-1", kind: "refunded", amount_cents: 2000 } } });
  const onChanged = jest.fn();
  render(<InvoiceBarnCredit invoice={invoice()} onChanged={onChanged} />);
  let form = await openLotForm("lot-1", "Refund", { ...REFUND_VALUES, "Amount ($)": "25" });
  expect(within(form).getByRole("alert")).toHaveTextContent("What is left of this credit is $20.00, less than that.");
  await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  form = await openLotForm("lot-1", "Refund", REFUND_VALUES);
  expect(form).toHaveTextContent("Recording a refund of $20.00 paid back by the original payment method (Check). The payer's credit goes down by $20.00.");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Refund" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(REFUNDS,
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,128}$/), surplus_entry_id: "lot-1", amount_cents: 2000,
      refund_date: "2026-12-22", reason: "Paid the extra back", evidence_reference: "Check 2001", confirmed: true },
    expect.anything()));
  expect(await screen.findByRole("status")).toHaveTextContent("Refund of $20.00 recorded.");
  await waitFor(() => expect(onChanged).toHaveBeenCalled());
});

test("a refund kept for a second approval says so", async () => {
  serve({ read: withLots(lot()) });
  api.post.mockResolvedValueOnce({ data: { state: "awaiting_second_approval", approval: approval() } });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openLotForm("lot-1", "Refund", REFUND_VALUES);
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Refund" }));
  expect(await screen.findByRole("status")).toHaveTextContent("The refund of $20.00 is waiting for a second approval.");
});

test("a lot spent between the read and the send shows the route's own sentence", async () => {
  serve({ read: withLots(lot()) });
  api.post.mockRejectedValueOnce(status(409, "That is more than is left of that payment's credit to refund"));
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openLotForm("lot-1", "Refund", REFUND_VALUES);
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Refund" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("That is more than is left of that payment's credit to refund");
});

test("a held lot says a return holds it, offers Release, and releases it once confirmed", async () => {
  serve({ read: withLots(lot({ held: true, remaining_cents: 0, release_after: "2000-01-01T00:00:00Z" })) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-lot-lot-1");
  expect(row).toHaveTextContent("A return of this payment holds this credit.");
  const form = await openLotForm("lot-1", "Release", { Reason: "The bank reversed the return", "Supporting record": "Bank letter 7" });
  expect(form).toHaveTextContent("Releasing lets the payer use this credit again. Anything a return already undid stays undone.");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Release" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${RETURNED}/release`,
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,128}$/), payment_entry_id: "pay-1", reason: "The bank reversed the return",
      evidence_reference: "Bank letter 7", confirmed: true }, expect.anything()));
  expect(await screen.findByRole("status")).toHaveTextContent("The hold was released.");
});

test("Payment Came Back says what it takes back, then records the return once confirmed", async () => {
  serve({ read: withLots(lot()) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openLotForm("lot-1", "Payment Came Back", { Reason: "The check bounced", "Supporting record": "Bank notice 3" });
  expect(form).toHaveTextContent("Recording that this payment came back takes back the credit it made.");
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Return" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(RETURNED,
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,128}$/), payment_entry_id: "pay-1", reason: "The check bounced",
      evidence_reference: "Bank notice 3", confirmed: true }, expect.anything()));
  expect(await screen.findByRole("status")).toHaveTextContent("The returned payment was recorded and its credit taken back.");
});

test("the invoice's payer is offered no Refund or Release on their own credit", async () => {
  serve({ read: { ...withLots(lot({ held: true })), payer_user_id: "manager-1" } });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-lot-lot-1");
  expect(within(row).queryByRole("button", { name: "Refund" })).not.toBeInTheDocument();
  expect(within(row).queryByRole("button", { name: "Release" })).not.toBeInTheDocument();
});

test("where the guard refuses refunds, a lot offers nothing and the line says why", async () => {
  serve({ read: { ...withLots(lot({ held: true })), can_refund: false } });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-lot-lot-1");
  expect(within(row).queryAllByRole("button")).toHaveLength(0);
  expect(screen.getByTestId("invoice-barn-credit-consent")).toHaveTextContent("a refund can be recorded or decided");
});

test("a lot whose figures aren't whole cents makes the credit unavailable", async () => {
  serve({ read: withLots(lot({ remaining_cents: 12.5 })) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("The payer's barn credit is unavailable right now.");
});

// The review of PR 3 (round 1).
test("while a lot's form is open, no refund decision is offered, so the panel can't lose its buttons", async () => {
  serve({ read: withLots(lot({ remaining_cents: 60000, amount_cents: 60000 })), approvals: [approval()] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  await openLotForm("lot-1", "Refund", {});
  const row = screen.getByTestId("invoice-barn-credit-approval-ap-1");
  expect(within(row).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(within(row).queryByRole("button", { name: "Decline" })).not.toBeInTheDocument();
});

test("Approve is held back when the lot no longer covers the refund, and says why; Decline stays", async () => {
  serve({ read: withLots(lot({ id: "lot-1", remaining_cents: 2000 })), approvals: [approval({ surplus_entry_id: "lot-1", amount_cents: 60000 })] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  expect(within(row).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Decline" })).toBeInTheDocument();
  expect(row).toHaveTextContent("What is left of this credit is $20.00, less than this refund, so it can't be approved now.");
});

test("a waiting request older than 30 days shows as expired, with no decision", async () => {
  serve({ approvals: [approval({ created_at: "2020-01-01T00:00:00Z" })] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  expect(row).toHaveTextContent("A refund of $600.00: expired.");
  expect(within(row).queryAllByRole("button")).toHaveLength(0);
});

test("Payment Came Back isn't offered once the return of that payment is recorded on the invoice", async () => {
  serve({ read: withLots(lot()) });
  render(<InvoiceBarnCredit invoice={invoice(0, { status: "paid", financial_ledger: { entries: [
    { id: "ret-1", kind: "payment_returned", related_entry_id: "pay-1", amount_cents: 10000 }] } })} />);
  const row = await screen.findByTestId("invoice-barn-credit-lot-lot-1");
  expect(within(row).queryByRole("button", { name: "Payment Came Back" })).not.toBeInTheDocument();
});

test("a refused return reads the panel again and tells the page, since a return can change things before it is refused", async () => {
  serve({ read: withLots(lot()) });
  api.post.mockRejectedValueOnce(status(403, { code: "guardian_minor_workflow_blocked", message: "Guardian or consent setup is required before this action can be completed." }));
  const onChanged = jest.fn();
  render(<InvoiceBarnCredit invoice={invoice()} onChanged={onChanged} />);
  const form = await openLotForm("lot-1", "Payment Came Back", { Reason: "The check bounced", "Supporting record": "Bank notice 3" });
  await userEvent.click(within(form).getByRole("button", { name: "Confirm Return" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("Guardian or consent setup is required before this action can be completed.");
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === READ)).toHaveLength(2));
  expect(onChanged).toHaveBeenCalled();
});

test("a held lot says it is held, not that nothing is left, and waits out the release time", async () => {
  serve({ read: withLots(lot({ held: true, remaining_cents: 0, release_after: "2999-01-01T12:00:00Z" })) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const row = await screen.findByTestId("invoice-barn-credit-lot-lot-1");
  expect(row).toHaveTextContent("Paid on this invoice by Check: $50.00, held.");
  expect(row).not.toHaveTextContent("left");
  expect(within(row).queryByRole("button", { name: "Release" })).not.toBeInTheDocument();
  expect(row).toHaveTextContent("A return was tried recently; this hold can be released after");
});

test("a refund above $500 says it may wait for a second approval first", async () => {
  serve({ read: withLots(lot({ remaining_cents: 70000, amount_cents: 70000 })) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const form = await openLotForm("lot-1", "Refund", { ...REFUND_VALUES, "Amount ($)": "600" });
  expect(form).toHaveTextContent("A refund above $500.00 may wait for a second billing person to approve it before the payer's credit goes down.");
});

test("a lot whose hold isn't true or false makes the credit unavailable", async () => {
  serve({ read: withLots(lot({ held: "yes" })) });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("The payer's barn credit is unavailable right now.");
});

test("a confirm step whose request stopped waiting after a reload is gone", async () => {
  serve({ approvals: [approval(), approval({ id: "ap-2" })] });
  render(<InvoiceBarnCredit invoice={invoice()} />);
  const first = await screen.findByTestId("invoice-barn-credit-approval-ap-1");
  await userEvent.click(within(first).getByRole("button", { name: "Approve" }));   // waiting for its second click
  // Meanwhile another request is declined; the reload finds the first one approved by someone else.
  serve({ approvals: [approval({ state: "approved" }), approval({ id: "ap-2", state: "declined" })] });
  const second = screen.getByTestId("invoice-barn-credit-approval-ap-2");
  await userEvent.click(within(second).getByRole("button", { name: "Decline" }));
  await userEvent.click(within(second).getByRole("button", { name: "Confirm Decline" }));
  await waitFor(() => expect(screen.getByTestId("invoice-barn-credit-approval-ap-1")).toHaveTextContent("approved and recorded"));
  expect(within(screen.getByTestId("invoice-barn-credit-approval-ap-1")).queryByRole("button", { name: "Confirm Approve" })).not.toBeInTheDocument();
});
