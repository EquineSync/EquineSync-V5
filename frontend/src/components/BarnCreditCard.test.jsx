// FF-34-R004 PR 1 (item 6 on #1670): the payer's credit with a barn, on My Bills. Read only while
// FINANCE_FEATURES names barn_credit (both reads answer 404 otherwise); a minor account is refused (403). Either way the
// card shows nothing. Each test names the call and the words it expects, so removing either fails it.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "payer-1", barn_id: "barn-1", role: "horse_owner" } }) }));
import { api } from "../lib/api";
import BarnCreditCard from "./BarnCreditCard";

const MY = "/billing/my-barn-credit";
const TRANSFERS = "/billing/barn-credit-transfers";
const credit = (fields = {}) => ({ barn_id: "barn-1", balance_cents: 1250, entries: [], other_barns: [], ...fields });

function serve({ my = credit(), transfers = [], myError, transfersError } = {}) {
  api.get.mockImplementation((url) => {
    if (url === MY) return myError ? Promise.reject(myError) : Promise.resolve({ data: my });
    if (url === TRANSFERS) return transfersError ? Promise.reject(transfersError) : Promise.resolve({ data: { transfers } });
    return Promise.reject(new Error(`unexpected read ${url}`));
  });
}
const status = (code) => ({ response: { status: code, data: { detail: "Not found" } } });

beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockResolvedValue({ data: {} });
});

test.each([[404, "the switch is off"], [403, "a minor account"], [402, "an unpaid workspace's facility gate"]])("an answer of %i (%s) shows nothing", async (code) => {
  serve({ myError: status(code), transfersError: status(code) });
  const { container } = render(<BarnCreditCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(MY, expect.anything()));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(TRANSFERS, expect.anything()));
  expect(container).toBeEmptyDOMElement();
});

test("nothing held and nothing waiting shows nothing", async () => {
  serve({ my: credit({ balance_cents: 0 }) });
  const { container } = render(<BarnCreditCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(container).toBeEmptyDOMElement();
});

test("the balance with this barn is shown in dollars from its cents", async () => {
  serve();
  render(<BarnCreditCard />);
  const card = await screen.findByTestId("barn-credit");
  expect(within(card).getByRole("heading", { name: "Barn Credit" })).toBeInTheDocument();
  expect(screen.getByTestId("barn-credit-balance")).toHaveTextContent("Your credit with this barn: $12.50");
  expect(card).toHaveTextContent("Credit stays with the barn it was paid to. The barn can apply it to your invoices or pay it back.");
});

test("each entry says what happened, which way, and how much", async () => {
  serve({ my: credit({ entries: [
    { id: "e1", kind: "surplus", amount_cents: 2000, at: "2026-12-01T10:00:00Z" },
    { id: "e2", kind: "applied", amount_cents: 500, at: "2026-12-02T10:00:00Z" },
    { id: "e3", kind: "refunded", amount_cents: 250, at: "2026-12-03T10:00:00Z" },
    { id: "e4", kind: "transferred_out", amount_cents: 100, at: "2026-12-04T10:00:00Z" },
    { id: "e5", kind: "transferred_in", amount_cents: 300, at: "2026-12-05T10:00:00Z" },
    { id: "e6", kind: "clawed_back", amount_cents: 400, at: "2026-12-06T10:00:00Z" },
    { id: "e7", kind: "returned", amount_cents: 500, at: "2026-12-07T10:00:00Z" },
    { id: "e8", kind: "unapplied", amount_cents: 600, at: "2026-12-08T10:00:00Z" },
    { id: "e9", kind: "something_new", amount_cents: 700, at: "2026-12-09T10:00:00Z" },
  ] }) });
  render(<BarnCreditCard />);
  const row = async (id) => (await screen.findByTestId(`barn-credit-entry-${id}`)).textContent;
  expect(await row("e1")).toContain("Paid more than an invoice owed");
  expect(await row("e1")).toContain("+$20.00");
  expect(await row("e2")).toContain("Applied to an invoice");
  expect(await row("e2")).toContain("−$5.00");
  expect(await row("e3")).toContain("Paid back by the original payment method");   // to whoever paid, not always the holder
  expect(await row("e3")).toContain("−$2.50");
  expect(await row("e4")).toContain("Moved to another person");
  expect(await row("e4")).toContain("−$1.00");
  expect(await row("e5")).toContain("Moved to you");
  expect(await row("e5")).toContain("+$3.00");
  expect(await row("e6")).toContain("Taken back after the payment was returned");
  expect(await row("e6")).toContain("−$4.00");
  expect(await row("e7")).toContain("Given back to your credit");
  expect(await row("e7")).toContain("+$5.00");
  expect(await row("e8")).toContain("Given back from an invoice");
  expect(await row("e8")).toContain("+$6.00");
  expect(await row("e9")).toContain("Credit changed");          // a kind this screen does not know is never hidden
  expect(await row("e9")).toContain("$7.00");
  expect(await row("e1")).toContain("Dec 1, 2026");
});

test("credit still held with another barn is listed with that barn's name", async () => {
  serve({ my: credit({ balance_cents: 0, other_barns: [
    { barn_id: "barn-2", barn_name: "Willow Farm", balance_cents: 4200, entries: [] },
    { barn_id: "barn-3", barn_name: null, balance_cents: 100, entries: [] },
  ] }) });
  render(<BarnCreditCard />);
  const others = await screen.findByTestId("barn-credit-other-barns");
  expect(within(others).getByText("Credit with Other Barns")).toBeInTheDocument();
  expect(screen.getByTestId("barn-credit-other-barn-2")).toHaveTextContent("Willow Farm");
  expect(screen.getByTestId("barn-credit-other-barn-2")).toHaveTextContent("$42.00");
  expect(screen.getByTestId("barn-credit-other-barn-3")).toHaveTextContent("Another barn");
  expect(screen.getByTestId("barn-credit-balance")).toHaveTextContent("Your credit with this barn: $0.00");
});

const waiting = { id: "t-1", barn_id: "barn-1", payer_user_id: "payer-1", recipient_user_id: "someone",
  recipient_name: "Jordan Guardian", amount_cents: 700,
  reason: "Split the lesson credit with your sister", status: "proposed", proposed_at: "2026-12-10T10:00:00Z",
  expires_at: "2026-12-17T10:00:00Z" };

test("a transfer waiting for an answer says how much, why and until when", async () => {
  serve({ transfers: [waiting] });
  render(<BarnCreditCard />);
  const row = await screen.findByTestId("barn-credit-transfer-t-1");
  expect(within(screen.getByTestId("barn-credit-transfers")).getByText("Waiting for Your Answer")).toBeInTheDocument();
  expect(row).toHaveTextContent("This barn asks to move $7.00 of your credit to Jordan Guardian.");
  expect(row).toHaveTextContent("Reason: Split the lesson credit with your sister");
  expect(row).toHaveTextContent("Answer by Dec 17, 2026");
});

// The lead on #1670 (7899468255): the payer sees who would receive the credit; with no name, "another person at this barn".
test.each([[null], [""]])("a transfer whose recipient has no name (%p) says another person at this barn", async (name) => {
  serve({ transfers: [{ ...waiting, recipient_name: name }] });
  render(<BarnCreditCard />);
  expect(await screen.findByTestId("barn-credit-transfer-t-1")).toHaveTextContent(
    "This barn asks to move $7.00 of your credit to another person at this barn.");
});

test.each([["Accept", "accept", "Accepting moves $7.00 of your credit to Jordan Guardian. It can't be undone here."],
           ["Decline", "decline", "Declining keeps your credit as it is."]])(
  "%s asks once more, then sends the answer with its confirmation and reads the credit again", async (label, answer, words) => {
  serve({ transfers: [waiting] });
  render(<BarnCreditCard />);
  const row = await screen.findByTestId("barn-credit-transfer-t-1");
  await userEvent.click(within(row).getByRole("button", { name: label }));
  expect(api.post).not.toHaveBeenCalled();
  expect(row).toHaveTextContent(words);
  const reads = api.get.mock.calls.length;
  await userEvent.click(within(row).getByRole("button", { name: `Confirm ${label}` }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`/billing/barn-credit-transfers/t-1/${answer}`, { confirmed: true },
                                                            expect.anything()));
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(reads));
});

test("Cancel takes the answer back without sending it", async () => {
  serve({ transfers: [waiting] });
  render(<BarnCreditCard />);
  const row = await screen.findByTestId("barn-credit-transfer-t-1");
  await userEvent.click(within(row).getByRole("button", { name: "Accept" }));
  await userEvent.click(within(row).getByRole("button", { name: "Cancel" }));
  expect(within(row).getByRole("button", { name: "Accept" })).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([[409, "This transfer is no longer waiting for your answer"], [404, "Not found"]])(
  "a refused answer (%i) keeps the server's words and reads the list again", async (code, words) => {
  serve({ transfers: [waiting] });
  api.post.mockRejectedValue({ response: { status: code, data: { detail: words } } });
  render(<BarnCreditCard />);
  const row = await screen.findByTestId("barn-credit-transfer-t-1");
  await userEvent.click(within(row).getByRole("button", { name: "Decline" }));
  const reads = api.get.mock.calls.length;
  serve({ transfers: [] });                       // it was answered or lapsed elsewhere: gone on the next read
  await userEvent.click(within(row).getByRole("button", { name: "Confirm Decline" }));
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(reads));
  expect(await screen.findByTestId("barn-credit-notice")).toHaveTextContent(words);
  await waitFor(() => expect(screen.queryByTestId("barn-credit-transfer-t-1")).toBeNull());
  expect(screen.getByTestId("barn-credit-notice")).toHaveTextContent(words);   // the words outlive the row
});

test("an answer that fails without words says so plainly", async () => {
  serve({ transfers: [waiting] });
  api.post.mockRejectedValue(new Error("network"));
  render(<BarnCreditCard />);
  const row = await screen.findByTestId("barn-credit-transfer-t-1");
  await userEvent.click(within(row).getByRole("button", { name: "Accept" }));
  await userEvent.click(within(row).getByRole("button", { name: "Confirm Accept" }));
  expect(await within(row).findByRole("alert")).toHaveTextContent("Your answer could not be saved. Refresh this page and try again.");
});

test.each([["a read that fails", { myError: new Error("network") }],
           ["an answer in the wrong shape", { my: { balance_cents: "12.50" } }],
           ["transfers in the wrong shape", { transfers: "none" }]])("%s says the credit is unavailable, and Try Again reads it again", async (_name, served) => {
  serve(served);
  render(<BarnCreditCard />);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Your barn credit is unavailable right now.");
  serve();
  await userEvent.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await screen.findByTestId("barn-credit-balance")).toHaveTextContent("$12.50");
});

// The review of PR 1: the transfer list covers every barn the payer holds credit with, so each one names its barn.
test("a transfer from another barn names that barn and its credit, never this barn", async () => {
  serve({ my: credit({ balance_cents: 0, other_barns: [{ barn_id: "barn-2", barn_name: "Willow Farm", balance_cents: 4200, entries: [] }] }),
          transfers: [{ ...waiting, barn_id: "barn-2" }, { ...waiting, id: "t-2", barn_id: "barn-2", recipient_name: null }] });
  render(<BarnCreditCard />);
  expect(await screen.findByTestId("barn-credit-transfer-t-1")).toHaveTextContent(
    "Willow Farm asks to move $7.00 of your credit with Willow Farm to Jordan Guardian.");
  expect(screen.getByTestId("barn-credit-transfer-t-2")).toHaveTextContent(
    "Willow Farm asks to move $7.00 of your credit with Willow Farm to another person at Willow Farm.");
  expect(screen.getByTestId("barn-credit-transfer-t-1")).not.toHaveTextContent("this barn");
});

test("a transfer from a barn the card cannot name says another barn", async () => {
  serve({ my: credit(), transfers: [{ ...waiting, barn_id: "barn-9", recipient_name: null }] });
  render(<BarnCreditCard />);
  expect(await screen.findByTestId("barn-credit-transfer-t-1")).toHaveTextContent(
    "Another barn asks to move $7.00 of your credit with that barn to another person at that barn.");
});

test.each([["this barn", credit({ balance_cents: 500 }), "barn-1"],
           ["another barn", credit({ other_barns: [{ barn_id: "barn-2", barn_name: "Willow Farm", balance_cents: 600, entries: [] }] }), "barn-2"]])(
  "with less credit at %s than the transfer asks, Accept is not offered and Decline still is", async (_name, my, barnId) => {
  serve({ my, transfers: [{ ...waiting, barn_id: barnId }] });
  render(<BarnCreditCard />);
  const row = await screen.findByTestId("barn-credit-transfer-t-1");
  expect(within(row).getByRole("button", { name: "Accept" })).toBeDisabled();
  expect(row).toHaveTextContent("Your credit there is less than $7.00, so this can't be accepted now.");
  expect(within(row).getByRole("button", { name: "Decline" })).toBeEnabled();
});

test.each([
  ["a transfer with no id", { transfers: [{ ...waiting, id: undefined }] }],
  ["a transfer whose amount is not cents", { transfers: [{ ...waiting, amount_cents: "7.00" }] }],
  ["an entry whose amount is not cents", { my: credit({ entries: [{ id: "e1", kind: "applied", amount_cents: 1.5, at: "2026-12-01T00:00:00Z" }] }) }],
  ["an entry with no id", { my: credit({ entries: [{ kind: "applied", amount_cents: 100, at: "2026-12-01T00:00:00Z" }] }) }],
  ["another barn whose balance is not cents", { my: credit({ other_barns: [{ barn_id: "barn-2", barn_name: "Willow", balance_cents: null }] }) }],
])("%s is never shown as a figure: the credit is unavailable", async (_name, served) => {
  serve(served);
  render(<BarnCreditCard />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Your barn credit is unavailable right now.");
  expect(api.post).not.toHaveBeenCalled();
});

// The lead on #2199 (7904353674): the billing router sits behind the facility gate, which answers 402 to an owner whose
// workspace hasn't paid before the barn credit switch can answer 404. Either read refused that way shows nothing.
test.each([["the balance", { myError: status(402, "Payment required") }], ["the transfers", { transfersError: status(402, "Payment required") }]])(
  "a 402 on %s alone shows nothing, never the unavailable error", async (_which, served) => {
    serve(served);
    const { container } = render(<BarnCreditCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    expect(screen.queryByTestId("barn-credit-error")).not.toBeInTheDocument();
  });

// The ledger returns the newest 100 entries (core/barn_credit_ledger.entries, limit=100), so a full page says so.
test("a history of 100 entries says only the newest 100 are shown; a shorter one says nothing of it", async () => {
  const many = Array.from({ length: 100 }, (_, i) => ({ id: `e${i}`, kind: "surplus", amount_cents: 100, at: "2026-12-01T10:00:00Z" }));
  serve({ my: credit({ entries: many }) });
  const first = render(<BarnCreditCard />);
  expect(await screen.findByTestId("barn-credit-history")).toHaveTextContent("Only the newest 100 entries are shown.");
  first.unmount();
  serve({ my: credit({ entries: many.slice(0, 99) }) });
  render(<BarnCreditCard />);
  expect(await screen.findByTestId("barn-credit-history")).not.toHaveTextContent("Only the newest");
});
