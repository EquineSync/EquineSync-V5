// Barn service catalogue and monthly charges on the staff Billing page
// (approved 27 Sep 2026).
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), put: jest.fn(), delete: jest.fn() } };
});
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
import useProtectedDraft from "../hooks/useProtectedDraft";
const readyRecovery = () => ({ status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), update: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() });
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import Billing from "./Billing";

let catalog = [];
let charges = [];
let settings;
let runResult;
const scoped = expect.objectContaining({_expectedUser: "author", _expectedBarn: "barn"});
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "barn_owner" } }) }));
const receipt = (url, body, result={}) => ({data:{request_id:body.request_id,adapter:url.split("/")[2],action:url.split("/")[3],state:"completed",result}});

beforeEach(() => {
  useProtectedDraft.mockImplementation(readyRecovery);
  catalog = [
    { id: "c1", description: "Blanketing", unit_amount: 25, billing_kind: "recurring", active: true, price_history: [] },
    { id: "c2", description: "Extra flake", unit_amount: 3, billing_kind: "per_occurrence", active: true, price_history: [] },
  ];
  charges = [];
  settings = { auto_generate_monthly: false, last_auto_run: null };
  runResult = {generated_count:0,held_count:0};
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: {source_version:"source-v1"} });
    if (url.startsWith("/billing/catalog")) return Promise.resolve({ data: catalog });
    if (url === "/invoices/quick-items") return Promise.resolve({ data: catalog });
    if (url === "/recurring-charges") return Promise.resolve({ data: charges });
    if (url === "/billing/settings") return Promise.resolve({ data: settings });
    if (url === "/invoices/payers") return Promise.resolve({ data: [{ id: "owner-1", full_name: "Olive Owner", role: "horse_owner" }, { id: "parent-1", full_name: "Pat Parent", role: "parent" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Bella", owner_id: "owner-1" }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset(); api.post.mockImplementation((url, body) => {
    if(url.endsWith("/settings")) settings = {...settings,...body.data.payload};
    if(url.startsWith("/editor-commands/")) return Promise.resolve(receipt(url,body,url.endsWith("/generate")?runResult:{id:"saved"}));
    return Promise.resolve({data:{}});
  });
  api.patch.mockReset(); api.patch.mockResolvedValue({ data: {} });
  api.put.mockReset(); api.put.mockResolvedValue({ data: { auto_generate_monthly: true, last_auto_run: null } });
  toast.success.mockReset(); toast.error.mockReset();
});

test("the catalogue lists items by kind and adds a new monthly item", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const row = await screen.findByTestId("catalog-row-c1");
  expect(row).toHaveTextContent("Blanketing");
  expect(row).toHaveTextContent("Monthly");
  expect(screen.getByTestId("catalog-row-c2")).toHaveTextContent("Per occurrence");

  await userEvent.type(screen.getByTestId("catalog-add-name"), "Stall board");
  await userEvent.type(screen.getByTestId("catalog-add-price"), "650");
  await userEvent.click(screen.getByTestId("catalog-add-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/finance_catalog/create", expect.objectContaining({data:{payload:{ description: "Stall board", unit_amount: 650, billing_kind: "recurring" }}}), scoped));
});

test("changing a price says it applies to invoices generated from now on", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("catalog-price-edit-c1"));
  const input = screen.getByTestId("catalog-price-input-c1");
  await userEvent.clear(input);
  await userEvent.type(input, "30");
  await userEvent.click(screen.getByTestId("catalog-price-save-c1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/finance_catalog/update", expect.objectContaining({data:{target_id:"c1",payload:{ unit_amount: 30 }}}), scoped));
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("from now on"));
});

test("a monthly charge is built from monthly catalogue items and carries their references", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("recurring-toggle"));
  const owner = await screen.findByTestId("recurring-owner");
  expect(within(owner).getByText("Pat Parent (parent)")).toBeInTheDocument();  // FD-2026-10-02-41
  await userEvent.selectOptions(owner, "owner-1");
  await userEvent.selectOptions(screen.getByTestId("recurring-horse"), "h1");
  expect(screen.queryByTestId("recurring-item-c2")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("recurring-item-c1"));
  await userEvent.click(screen.getByTestId("recurring-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/finance_recurring/create", expect.objectContaining({data:{payload:expect.objectContaining({
    owner_id: "owner-1", horse_id: "h1", description: "Blanketing", day_of_month: 1, due_days: 7,
    items: [{ description: "Blanketing", quantity: 1, unit_amount: 25, catalog_item_id: "c1" }],
  })}}),scoped));
});

test("an existing charge shows the current catalogue price, and generating reports creation separately from delivery", async () => {
  charges = [{ id: "rc1", owner_id: "owner-1", horse_id: "h1", active: true, day_of_month: 1, last_run_period: null,
               items: [{ description: "Blanketing", quantity: 1, unit_amount: 20, amount: 20, catalog_item_id: "c1" }] }];
  runResult = {generated_count:1,held_count:0};
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const row = await screen.findByTestId("recurring-row-rc1");
  await waitFor(() => expect(row).toHaveTextContent("Olive Owner (Bella)"));
  await waitFor(() => expect(row).toHaveTextContent("$25"));
  await userEvent.click(screen.getByTestId("recurring-generate"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("1 invoice generated. Review delivery status on each invoice."));
});

test("quick add on the invoice form keeps the catalogue reference on the line", async () => {
  api.post.mockImplementation((url) => (url === "/invoices" ? Promise.resolve({ data: { id: "inv-1", invoice_number: "INV-0009" } }) : Promise.resolve({ data: {} })));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("new-invoice-owner"), "owner-1");
  await userEvent.type(screen.getByTestId("new-invoice-due"), "2026-10-15");
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.click(await screen.findByTestId("quick-item-c2"));
  await userEvent.click(screen.getByTestId("quick-add-selected"));
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    items: [{ description: "Extra flake", quantity: 1, unit_amount: 3, catalog_item_id: "c2" }],
  })));
});

// G-044: the catalogue, the new invoice it fills and the monthly charges built from it print cents, as their bills do.
test("G-044: the catalogue prints each price with cents", async () => {
  catalog[0].unit_amount = 25.5;
  render(<MemoryRouter><Billing /></MemoryRouter>);
  expect(await screen.findByTestId("catalog-row-c1")).toHaveTextContent("$25.50");
  expect(screen.getByTestId("catalog-row-c2")).toHaveTextContent("$3.00");
  // The price box grows with the cents rather than wrapping them: a width floor, not a fixed width.
  const price = within(screen.getByTestId("catalog-row-c1")).getByText("$25.50");
  expect(price).toHaveClass("min-w-24", "whitespace-nowrap");
  expect(price).not.toHaveClass("w-24");
});

test("G-044: a price change says the new price with cents", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("catalog-price-edit-c1"));
  const input = screen.getByTestId("catalog-price-input-c1");
  await userEvent.clear(input);
  await userEvent.type(input, "30.5");
  await userEvent.click(screen.getByTestId("catalog-price-save-c1"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Blanketing is now $30.50. Invoices generated from now on use the new price."));
});

test("G-044: the new invoice's catalogue list, line total and subtotal print cents", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.click(await screen.findByTestId("quick-add-toggle"));
  expect((await screen.findByTestId("quick-item-c2")).closest("label")).toHaveTextContent(/^Extra flake\$3\.00$/);
  await userEvent.click(screen.getByTestId("quick-item-c2"));
  await userEvent.click(screen.getByTestId("quick-add-selected"));
  expect(await screen.findByTestId("new-invoice-line-total-0")).toHaveTextContent(/^\$3\.00$/);
  expect(screen.getByTestId("new-invoice-subtotal")).toHaveTextContent(/^Line subtotal \$3\.00$/);
});

test("G-044: a monthly charge's items and its total print cents", async () => {
  catalog[0].unit_amount = 25.5;
  charges = [{ id: "rc1", owner_id: "owner-1", horse_id: "h1", active: true, day_of_month: 1, last_run_period: null,
               items: [{ description: "Blanketing", quantity: 1, unit_amount: 25.5, amount: 25.5, catalog_item_id: "c1" }] }];
  render(<MemoryRouter><Billing /></MemoryRouter>);
  expect(await screen.findByTestId("recurring-row-rc1")).toHaveTextContent("$25.50");
  const total = within(screen.getByTestId("recurring-row-rc1")).getByText("$25.50");
  expect(total).toHaveClass("min-w-24", "whitespace-nowrap");
  expect(total).not.toHaveClass("w-24");
  await userEvent.click(screen.getByTestId("recurring-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("recurring-owner"), "owner-1");
  expect((await screen.findByTestId("recurring-item-c1")).closest("label")).toHaveTextContent(/^Blanketing \$25\.50$/);
});

test("a monthly item can be marked as a board level", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await screen.findByTestId("catalog-row-c1");
  await userEvent.type(screen.getByTestId("catalog-add-name"), "Stall board");
  await userEvent.type(screen.getByTestId("catalog-add-price"), "650");
  await userEvent.click(screen.getByTestId("catalog-add-board"));
  await userEvent.click(screen.getByTestId("catalog-add-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/finance_catalog/create", expect.objectContaining({data:{payload:{ description: "Stall board", unit_amount: 650, billing_kind: "recurring", category: "board" }}}),scoped));
});

test("a board move is previewed, then recorded, and the owner is told", async () => {
  catalog = [
    { id: "b1", description: "Stall board", unit_amount: 650, billing_kind: "recurring", category: "board", active: true, price_history: [] },
    { id: "b2", description: "Pasture board", unit_amount: 400, billing_kind: "recurring", category: "board", active: true, price_history: [] },
    { id: "c1", description: "Blanketing", unit_amount: 25, billing_kind: "recurring", active: true, price_history: [] },
  ];
  const message = "Bella moved from Stall board to Pasture board from 16 Oct. A proration charge of $120.97 will appear on this month's invoice.";
  api.post.mockImplementation((url,body) => {
    if (url === "/billing/board-moves/preview") return Promise.resolve({ data: { message, proration_cents: 12097, applies_to: "this" } });
    if (url === "/editor-commands/finance_recurring/board_move") return Promise.resolve(receipt(url,body,{id:"m1"}));
    return Promise.resolve({ data: {} });
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("board-move-toggle"));
  const level = await screen.findByTestId("board-move-level");
  await waitFor(() => expect(within(level).getByText(/Pasture board/)).toBeInTheDocument());
  expect(within(level).queryByText(/Blanketing/)).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByTestId("board-move-horse"), "h1");
  await userEvent.selectOptions(level, "b2");
  expect(screen.queryByTestId("board-move-confirm")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("board-move-preview"));
  expect(await screen.findByTestId("board-move-preview-result")).toHaveTextContent("proration charge of $120.97");
  expect(api.post).toHaveBeenCalledWith("/billing/board-moves/preview", expect.objectContaining({ horse_id: "h1", to_catalog_item_id: "b2" }),scoped);
  await userEvent.click(screen.getByTestId("board-move-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/finance_recurring/board_move", expect.objectContaining({data:{payload:expect.objectContaining({ horse_id: "h1", to_catalog_item_id: "b2" })}}),scoped));
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("Review the invoice and notification records for their current status."));
});

test("automatic monthly generation is an option the barn turns on", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const toggle = await screen.findByTestId("recurring-auto-toggle");
  expect(toggle).not.toBeChecked();
  await userEvent.click(toggle);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/finance_recurring/settings", expect.objectContaining({data:{payload:{ auto_generate_monthly: true }}}),scoped));
  await waitFor(() => expect(screen.getByTestId("recurring-auto-toggle")).toBeChecked());
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("on each charge's bill day"));
});



test("a monthly run reports held responsibility instead of saying everything was sent", async () => {
  runResult = {generated_count:0,held_count:2};
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("recurring-generate"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("0 invoices generated; 2 charges held for billing responsibility review."));
});

test('an invalid catalogue price remains raw and sends no command',async()=>{
 render(<MemoryRouter><Billing/></MemoryRouter>);await screen.findByTestId('catalog-row-c1');
 await userEvent.type(screen.getByTestId('catalog-add-name'),'Board');await userEvent.type(screen.getByTestId('catalog-add-price'),'12..unfinished');
 await userEvent.click(screen.getByTestId('catalog-add-submit'));expect(screen.getByTestId('catalog-add-price')).toHaveValue('12..unfinished');expect(api.post).not.toHaveBeenCalled();
});
test('invalid recurring bill day cannot become day one while raw input is retained',async()=>{
 render(<MemoryRouter><Billing/></MemoryRouter>);await userEvent.click(await screen.findByTestId('recurring-toggle'));await userEvent.selectOptions(screen.getByTestId('recurring-owner'),'owner-1');await userEvent.click(screen.getByTestId('recurring-item-c1'));await userEvent.clear(screen.getByTestId('recurring-day'));await userEvent.type(screen.getByTestId('recurring-day'),'one');await userEvent.click(screen.getByTestId('recurring-submit'));expect(screen.getByTestId('recurring-day')).toHaveValue('one');expect(api.post).not.toHaveBeenCalled();expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('whole due days'));
});
