// FF-46-R008 part 2: an invoice names the visit it bills only while the operating center says invoice_visits is true
// (the service_closure switch: POST /service-provider/invoices refuses a visit_id with 422 otherwise). The center's
// horses and the visit list are the routes' own answers (provider_visit_routes.json, from
// backend/tests/test_provider_visits_screen_contract.py); invoice_visits is checked against the route in
// backend/tests/test_provider_service_closure.py.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import routes from "./__fixtures__/provider_visit_routes.json";
import { visitLabel } from "../features/disputes/Remedies";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
import { api } from "../lib/api";
import ProviderInvoices from "./ProviderInvoices";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "veterinarian" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready",
  preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: jest.fn() }) }));

const VISITS = "/service-provider/visits";
const CREATE = "/editor-commands/provider_finance/create";
const [bella, comet] = routes.center.shared_horses;
// What link_for_invoice takes for a horse: the provider's own visits (the list is theirs), not cancelled, with that horse.
const offered = (horseId) => routes.visits.items.filter((visit) => visit.horse_ids.includes(horseId) && visit.status !== "cancelled");

function mockApi(center) {
  api.get.mockImplementation((url) => {
    if (url === "/subscriptions/me") return Promise.resolve({ data: { checkout_open: true } });
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: { grants: [], ...center } });
    if (url === "/service-provider/invoices") return Promise.resolve({ data: [] });
    if (url === "/service-provider/payee-options") return Promise.resolve({ data: { default: { kind: "individual" }, individual: { name: "Dr. Vet", status: "eligible" } } });
    if (url === VISITS) return Promise.resolve({ data: routes.visits });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { request_id: body.request_id, adapter: "provider_finance", action: "create", state: "completed", result: { id: "pinv_1" } } }));
}
const show = () => render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
const created = () => api.post.mock.calls.filter(([url]) => url === CREATE).map(([, body]) => body.data.payload);
const visitReads = () => api.get.mock.calls.filter(([url]) => url === VISITS).length;
async function billOneLine() {
  await userEvent.type(screen.getByTestId("provider-invoice-line-desc-0"), "Lameness exam");
  await userEvent.type(screen.getByTestId("provider-invoice-line-amount-0"), "120");
  await userEvent.click(screen.getByTestId("provider-invoice-submit"));
  await waitFor(() => expect(created()).toHaveLength(1));
  return created()[0];
}

describe("with invoice_visits true", () => {
  test("the form offers the horse's own visits that aren't cancelled, and the invoice names the one chosen", async () => {
    mockApi({ ...routes.center, invoice_visits: true });
    show();
    const choice = await screen.findByTestId("provider-invoice-visit");
    expect(choice).toHaveValue("");
    expect(within(choice).getAllByRole("option").map((o) => o.textContent)).toEqual(["No visit", ...offered(bella.id).map(visitLabel)]);
    expect(offered(bella.id).length).toBeLessThan(routes.visits.items.length);   // the cancelled one is left out
    const visit = offered(bella.id)[2];
    await userEvent.selectOptions(choice, visit.id);
    const body = await billOneLine();
    expect(body).toEqual(expect.objectContaining({ horse_id: bella.id, visit_id: visit.id }));
    expect(visitReads()).toBe(1);
  });

  test("a visit chosen for one horse is let go when the horse changes, and No Visit sends none", async () => {
    mockApi({ ...routes.center, invoice_visits: true });
    show();
    await userEvent.selectOptions(await screen.findByTestId("provider-invoice-visit"), offered(bella.id)[0].id);
    await userEvent.selectOptions(screen.getByTestId("provider-invoice-horse"), comet.id);
    const choice = screen.getByTestId("provider-invoice-visit");
    expect(choice).toHaveValue("");
    expect(within(choice).getAllByRole("option").map((o) => o.textContent)).toEqual(["No visit", ...offered(comet.id).map(visitLabel)]);
    await userEvent.selectOptions(screen.getByTestId("provider-invoice-horse"), bella.id);
    expect(screen.getByTestId("provider-invoice-visit")).toHaveValue("");   // back on the first horse, nothing chosen
    await userEvent.selectOptions(screen.getByTestId("provider-invoice-horse"), comet.id);
    const body = await billOneLine();
    expect(body.horse_id).toBe(comet.id);
    expect(body).not.toHaveProperty("visit_id");
  });

  test("without the plan's visit capability no visit list is asked for, and there is no choice", async () => {
    mockApi({ ...routes.center, invoice_visits: true, entitlements: { capabilities: { client_notes: "locked" } } });
    show();
    await screen.findByTestId("provider-invoice-form");
    const body = await billOneLine();
    expect(screen.queryByTestId("provider-invoice-visit")).toBeNull();
    expect(body).not.toHaveProperty("visit_id");
    expect(visitReads()).toBe(0);
  });
});

test.each([
  ["false (service_closure off)", { invoice_visits: false }],
  ["missing (an older server)", {}],
])("with invoice_visits %s there is no visit choice, no visit list is read for it, and the invoice names no visit", async (_, said) => {
  mockApi({ ...routes.center, ...said });
  show();
  await screen.findByTestId("provider-invoice-form");
  const body = await billOneLine();
  expect(screen.queryByTestId("provider-invoice-visit")).toBeNull();
  expect(body).toEqual(expect.objectContaining({ horse_id: bella.id }));
  expect(body).not.toHaveProperty("visit_id");
  expect(visitReads()).toBe(0);
});
