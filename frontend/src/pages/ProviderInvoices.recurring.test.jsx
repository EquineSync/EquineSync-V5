// FD-2026-09-28-38 item 5: the recurring section is gated by the capability and posts a template.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } };
});
import { api } from "../lib/api";
import ProviderInvoices from "./ProviderInvoices";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "trainer" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:action=>action()}) }));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>({files:[],ready:true,busy:false,clearDisplay:jest.fn()})}));

function mockApi(state) {
  api.get.mockImplementation((url) => {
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
