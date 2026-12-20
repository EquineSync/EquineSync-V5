// FD-2026-09-28-38 item 5: the recurring section is gated by the capability and posts a template.
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } };
});
import { api } from "../lib/api";
import ProviderInvoices from "./ProviderInvoices";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "veterinarian" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:action=>action()}) }));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>({files:[],ready:true,busy:false,clearDisplay:jest.fn()})}));

// `me`: GET /subscriptions/me, which says whether the web Checkout would open (the plan links show only then).
function mockApi(state, me = { checkout_open: true }) {
  api.get.mockImplementation((url) => {
    if (url === "/subscriptions/me") return Promise.resolve({ data: me });
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: { shared_horses: [{ id: "h1", name: "Bella" }], grants: [], entitlements: { capabilities: { recurring_invoices: state } } } });
    if (url === "/service-provider/invoices") return Promise.resolve({ data: [] });
    if (url === "/service-provider/payee-options") return Promise.resolve({ data: { default: { kind: "individual" }, individual: { name: "Dr. Vet", status: "eligible" } } });
    if (url === "/service-provider/recurring-invoices") return Promise.resolve({ data: [] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
  api.post.mockImplementation((url,body)=>Promise.resolve({data:{request_id:body.request_id,adapter:"provider_finance",action:"recurring",state:"completed",result:{id:"prec_1"}}}));
}

test("off the plan the section is locked", async () => {
  mockApi("locked");
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  expect(await screen.findByTestId("provider-recurring-locked")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-recurring-form")).toBeNull();
});

// #1618: the locked section links to My Membership, where the Provider plan is chosen; a capability not yet available
// is opened by no plan, so it gets no link.
test("off the plan the locked section links to My Membership", async () => {
  mockApi("locked");
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  const locked = await screen.findByTestId("provider-recurring-locked");
  const link = await screen.findByTestId("provider-recurring-plan-link");
  expect(locked).toHaveTextContent("Upgrade on My Membership to bill a client on a schedule");
  expect(locked).not.toHaveTextContent("Billing");
  expect(link).toHaveAttribute("href", "/billing/subscription");
  expect(link.textContent).toBe("Choose the Provider plan on My Membership");
});

test("off the plan the branding card links to My Membership too", async () => {
  mockApi("locked");
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  const branding = await screen.findByTestId("provider-branding-locked");
  expect(await within(branding).findByTestId("provider-branding-plan-link")).toHaveAttribute("href", "/billing/subscription");
});

test("a recurring-invoice capability not yet available gets no link", async () => {
  mockApi("disabled_pending_verification");
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  await screen.findByTestId("provider-recurring-locked");
  expect(screen.queryByTestId("provider-recurring-plan-link")).toBeNull();
});

test("on the plan there is no link", async () => {
  mockApi("granted");
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  await screen.findByTestId("provider-recurring-invoices");
  expect(screen.queryByTestId("provider-recurring-plan-link")).toBeNull();
});

test("on the plan a monthly template posts with one line and the schedule", async () => {
  mockApi("granted");
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  await screen.findByTestId("provider-recurring-form");
  await userEvent.type(screen.getByTestId("provider-recurring-description"), "Monthly wellness check");
  await userEvent.type(screen.getByTestId("provider-recurring-amount"), "120");
  await userEvent.clear(screen.getByTestId("provider-recurring-day"));
  await userEvent.type(screen.getByTestId("provider-recurring-day"), "5");
  await userEvent.type(screen.getByTestId("provider-recurring-start"), "2026-10-01");
  await userEvent.click(screen.getByTestId("provider-recurring-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/provider_finance/recurring", expect.objectContaining({data:{payload:expect.objectContaining({
    horse_id: "h1", cadence: "monthly", day_of_month: 5, start_date: "2026-10-01", due_days: 14,
    items: [{ description: "Monthly wellness check", quantity: 1, unit_amount: 120, amount: 120 }],
  })}}), expect.objectContaining({_expectedUser:"author",_expectedBarn:"barn"})));
});

// A pause, resume or end the server accepted reloads the list and reports no failure. recurringAction read current()
// without declaring it, so every accepted action threw after the command and showed "Could not update the recurring
// invoice." over a list that never refreshed.
const TEMPLATE = { id: "prec_1", horse_name: "Bella", total_preview: 120, cadence: "monthly", day_of_month: 5,
  description: "Monthly wellness check" };
test.each([
  ["pause", { active: true }, { active: false }, "provider-recurring-resume-prec_1"],
  ["resume", { active: false }, { active: true }, "provider-recurring-pause-prec_1"],
  ["end", { active: true }, { active: false, ended_at: "2026-11-12" }, null],
])("an accepted %s reloads the list and reports no failure", async (action, before, after, shown) => {
  const { toast } = require("sonner");
  mockApi("granted");
  let rows = [{ ...TEMPLATE, ...before }];
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url, cfg) => url === "/service-provider/recurring-invoices"
    ? Promise.resolve({ data: rows }) : base(url, cfg));
  api.post.mockImplementation((url, body) => {
    rows = [{ ...TEMPLATE, ...after }];
    return Promise.resolve({ data: { request_id: body.request_id, adapter: "provider_finance",
      action: url.split("/").pop(), state: "completed", result: { id: "prec_1" } } });
  });
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  const button = await screen.findByTestId(`provider-recurring-${action === "resume" ? "resume" : action === "pause" ? "pause" : "end"}-prec_1`);
  await userEvent.click(button);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(
    `/editor-commands/provider_finance/${action === "end" ? "delete_recurring" : action}`, expect.anything(), expect.anything()));
  if (shown) expect(await screen.findByTestId(shown)).toBeInTheDocument();
  else await waitFor(() => expect(screen.queryByTestId("provider-recurring-end-prec_1")).toBeNull());
  expect(toast.error).not.toHaveBeenCalled();
});

test.each([
  ["closed", { checkout_open: false }],
  ["not said", {}],
])("while the web Checkout would refuse (%s), the locked sections keep their words and offer no link", async (_name, me) => {
  mockApi("locked", me);
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  const locked = await screen.findByTestId("provider-recurring-locked");
  await screen.findByTestId("provider-branding-locked");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/subscriptions/me", expect.anything()));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(locked).toHaveTextContent("Recurring invoices and automatic payment reminders are part of the Provider plan.");
  expect(screen.queryByTestId("provider-recurring-plan-link")).toBeNull();
  expect(screen.queryByTestId("provider-branding-plan-link")).toBeNull();
  expect(locked).not.toHaveTextContent("Upgrade");
});

test("a page whose center could not be read keeps the locked words and sends no one to choose the plan", async () => {
  mockApi("locked");
  const answer = api.get.getMockImplementation();
  api.get.mockImplementation((url, cfg) => (url === "/service-provider/operating-center"
    ? Promise.reject({ response: { status: 500, data: { detail: "boom" } } }) : answer(url, cfg)));
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  const locked = await screen.findByTestId("provider-recurring-locked");
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(locked).toHaveTextContent("Recurring invoices and automatic payment reminders are part of the Provider plan.");
  expect(locked).not.toHaveTextContent("Upgrade");
  expect(screen.queryByTestId("provider-recurring-plan-link")).toBeNull();
  expect(screen.queryByTestId("provider-branding-plan-link")).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith("/subscriptions/me", expect.anything());
});

// The way back names the page it opens, as the provider menu does.
test("there is a way back to Home", async () => {
  mockApi("locked");
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  expect(await screen.findByRole("link", { name: "Home" })).toHaveAttribute("href", "/dashboard/service-provider");
});
