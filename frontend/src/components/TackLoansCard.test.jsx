// FF-25-R004/R005: lending needs the owner's or a custodian's permission; a return is its own record.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  fireEvent.click(screen.getByText("Record Loan"));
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

test("records a return with its condition and points a damaged one to Report a Problem", async () => {
  const out = { id: "l1", item_id: "eq1", item_name: "Spare bridle", holder: { name: "Rae" }, lender: { name: "Mo" },
    checked_out_at: "2026-10-27T10:00:00+00:00", state: "out", may_record_return: true };
  api.get.mockImplementation(reply({ items: [], loans: [out, { ...out, id: "l2", state: "returned", may_record_return: false,
    review_needed: true, may_review: true, return: { returned_at: "2026-10-27T11:00:00+00:00", condition: "damaged", notes: "Torn" } }] }));
  api.post.mockResolvedValue({ data: {} });
  ui();
  expect(await screen.findByTestId("tack-loan-l2")).toHaveTextContent("Damaged");
  expect(screen.getByTestId("tack-loan-l2")).toHaveTextContent("Report a Problem");
  fireEvent.click(screen.getByText("Record Return"));
  fireEvent.change(screen.getByLabelText("Condition"), { target: { value: "damaged" } });
  fireEvent.click(screen.getAllByText("Record Return").at(-1));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-loans/l1/return", expect.objectContaining({ condition: "damaged", returned_at: null })));
  window.confirm = jest.fn(() => true);
  fireEvent.click(screen.getByText("Ready to Lend"));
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
  fireEvent.click(screen.getByText("Correct Return"));
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "Checked again" } });
  fireEvent.click(screen.getByText("Record Correction"));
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
  expect(screen.queryByText("Allow Lending")).toBeNull();
});

// The Equipment page asks for a new reading when its own list changes (9 Dec 2026, B24/B26 re-check).
test("a new reloadKey reads the loans again, and an older reading answering last never replaces it", async () => {
  api.get.mockImplementation(reply({ items: [ITEM], loans: [] }));
  const card = (key) => <MemoryRouter><TackLoansCard reloadKey={key} /></MemoryRouter>;
  const { rerender } = render(card(0));
  expect(await screen.findByText("Spare bridle")).toBeInTheDocument();
  const late = [];
  api.get.mockImplementation((url) => (url === "/tack-loans/items" ? new Promise((resolve, reject) => late.push({ resolve, reject }))
    : reply({ items: [], loans: [] })(url)));
  for (const key of [1, 2, 3]) rerender(card(key));
  await waitFor(() => expect(late).toHaveLength(3));
  await act(async () => { late[2].resolve({ data: [{ ...ITEM, item_name: "Newer bridle" }] }); });
  expect(await screen.findByText("Newer bridle")).toBeInTheDocument();
  await act(async () => { late[0].resolve({ data: [{ ...ITEM, item_name: "Older bridle" }] }); late[1].reject(new Error("offline")); });
  expect(screen.getByText("Newer bridle")).toBeInTheDocument();
  expect(screen.queryByText("Older bridle")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();   // the older reading's failure is not this one's
});

test("a reloadKey changing where loans are off reads nothing", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { rerender } = render(<MemoryRouter><TackLoansCard reloadKey={0} /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/tack-loans/capabilities"));
  rerender(<MemoryRouter><TackLoansCard reloadKey={1} /></MemoryRouter>);
  await act(async () => {});
  expect(api.get).not.toHaveBeenCalledWith("/tack-loans/items");
});
