// FF-25-R004/R005: lending needs the owner's or a custodian's permission; a return is its own record.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (v) => (v ? "27 Oct" : "") }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/maintenanceCapability", () => ({ useMaintenanceCapabilities: () => ({ enabled: true, can_report: true }) }));
import { api } from "../lib/api";
import TackLoansCard from "./TackLoansCard";

beforeEach(() => jest.resetAllMocks());
const ui = () => render(<MemoryRouter><TackLoansCard /></MemoryRouter>);
const ITEM = { item_id: "eq1", item_name: "Spare bridle", ownership: "barn", owner: null, custodians: [], loanable: true,
  version: 1, may_edit: true, may_lend: true, active_loan: null };
const reply = (data) => (url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, return_conditions: ["as_lent", "damaged"], unavailable: {} }
  : url.endsWith("/items") ? data.items : url.endsWith("/members") ? [{ id: "r1", name: "Rae" }] : data.loans });

test("renders nothing with the switch off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = ui();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("renders nothing when the person keeps no items and has no loans", async () => {
  api.get.mockImplementation(reply({ items: [], loans: [] }));
  const { container } = ui();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/tack-loans"));
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("lends a lendable item to a barn member", async () => {
  api.get.mockImplementation(reply({ items: [ITEM], loans: [] }));
  api.post.mockResolvedValue({ data: {} });
  ui();
  fireEvent.click(await screen.findByText("Lend"));
  await waitFor(() => expect(screen.getAllByRole("option", { name: "Rae" }).length).toBeGreaterThan(0));
  fireEvent.change(screen.getByLabelText("To"), { target: { value: "r1" } });
  fireEvent.change(screen.getByLabelText("Where it is used"), { target: { value: "Indoor" } });
  fireEvent.click(screen.getByText("Record loan"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-loans", expect.objectContaining({
    item_id: "eq1", holder_user_id: "r1", use_location: "Indoor", expected_return_at: null })));
});

test.each([
  ["as_lent", true, "As lent · awaiting review", "warning"],
  ["damaged", true, "Damaged · awaiting review", "warning"],
  ["needs_review", true, "Needs review", "warning"],
  ["needs_review", false, "Reviewed", "neutral"],
  ["damaged", false, "Damaged", "neutral"],
])("a %s return with review_needed %s says so in words", async (condition, review_needed, words, tone) => {
  api.get.mockImplementation(reply({ items: [], loans: [{ id: "l1", item_id: "eq1", item_name: "Spare bridle", holder: { name: "Rae" }, lender: { name: "Mo" },
    checked_out_at: "2026-10-27T10:00:00+00:00", state: "returned", review_needed, return: { returned_at: "2026-10-27T11:00:00+00:00", condition } }] }));
  ui();
  const label = (await screen.findByTestId("tack-loan-l1")).querySelector(".status-label");
  expect(label.textContent.endsWith(`· ${words}`)).toBe(true);
  expect(label).toHaveAttribute("data-tone", tone);
});

test("records a return with its condition and points a damaged one to Report a problem", async () => {
  const out = { id: "l1", item_id: "eq1", item_name: "Spare bridle", holder: { name: "Rae" }, lender: { name: "Mo" },
    checked_out_at: "2026-10-27T10:00:00+00:00", state: "out", may_record_return: true };
  api.get.mockImplementation(reply({ items: [], loans: [out, { ...out, id: "l2", state: "returned", may_record_return: false,
    review_needed: true, may_review: true, return: { returned_at: "2026-10-27T11:00:00+00:00", condition: "damaged", notes: "Torn" } }] }));
  api.post.mockResolvedValue({ data: {} });
  ui();
  expect(await screen.findByTestId("tack-loan-l2")).toHaveTextContent("Damaged");
  expect(screen.getByTestId("tack-loan-l2")).toHaveTextContent("Report a problem");
  fireEvent.click(screen.getByText("Record return"));
  fireEvent.change(screen.getByLabelText("Condition"), { target: { value: "damaged" } });
  fireEvent.click(screen.getAllByText("Record return").at(-1));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-loans/l1/return", expect.objectContaining({ condition: "damaged", returned_at: null })));
  window.confirm = jest.fn(() => true);
  fireEvent.click(screen.getByText("Ready to lend"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-loans/l2/review", { outcome: "ready" }));
});

test("does not offer Lend for an item waiting for review", async () => {
  api.get.mockImplementation(reply({ items: [{ ...ITEM, lend_blocked: "waiting for a review after its last return" }], loans: [] }));
  ui();
  expect(await screen.findByTestId("tack-loan-item-eq1")).toHaveTextContent("Lendable, but waiting for a review");
  expect(screen.queryByText("Lend")).toBeNull();
});

test("corrects a recorded return with a reason and shows the original", async () => {
  const back = { id: "l3", item_id: "eq1", item_name: "Spare bridle", holder: { name: "Rae" }, lender: { name: "Mo" }, version: 2,
    checked_out_at: "2026-10-27T10:00:00+00:00", state: "returned", may_correct: true, review_needed: false,
    return: { returned_at: "2026-10-27T11:00:00+00:00", condition: "damaged" },
    corrections: [{ by: { name: "Mo" }, reason: "Misread", before: { condition: "as_lent" }, after: { condition: "damaged" } }] };
  api.get.mockImplementation(reply({ items: [], loans: [back] }));
  api.post.mockResolvedValue({ data: {} });
  ui();
  expect(await screen.findByTestId("tack-loan-correction-l3-0")).toHaveTextContent("was As lent, now Damaged");
  fireEvent.click(screen.getByText("Correct return"));
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "Checked again" } });
  fireEvent.click(screen.getByText("Record correction"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-loans/l3/corrections",
    expect.objectContaining({ version: 2, reason: "Checked again" })));
});

// B7 (equipment_owner): the owner lives on the item's record, so the loan settings never record one.
const ownerReply = (ownerOnRecord, item) => (url) => Promise.resolve({ data:
  url === "/equipment-ownership/capabilities" ? { enabled: ownerOnRecord }
  : url.endsWith("/capabilities") ? { enabled: true, return_conditions: ["as_lent"], unavailable: {} }
  : url.endsWith("/items") ? [item] : url.endsWith("/members") ? [{ id: "r1", name: "Rae" }] : [] });

test("with the owner on the item's record, the loan card offers no client-owner controls", async () => {
  api.get.mockImplementation(ownerReply(true, ITEM));
  ui();
  await screen.findByTestId("tack-loan-item-eq1");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/equipment-ownership/capabilities"));
  await waitFor(() => expect(screen.queryByLabelText("Record owner of Spare bridle")).toBeNull());
  expect(screen.getByLabelText("Add a custodian for Spare bridle")).toBeInTheDocument();
});

test("without it, management can still record a client owner in the loan settings", async () => {
  api.get.mockImplementation(ownerReply(false, ITEM));
  ui();
  expect(await screen.findByLabelText("Record owner of Spare bridle")).toBeInTheDocument();
});

test("a client claim the item's record does not carry is shown, not lent", async () => {
  api.get.mockImplementation(ownerReply(true, { ...ITEM, loanable: false, may_edit: false, may_lend: false,
    ownership_unresolved: true, lend_blocked: "its owner is not recorded on the item" }));
  ui();
  expect(await screen.findByTestId("tack-loan-item-eq1")).toHaveTextContent("Owner not recorded on the item");
  expect(screen.queryByText("Allow lending")).toBeNull();
});
