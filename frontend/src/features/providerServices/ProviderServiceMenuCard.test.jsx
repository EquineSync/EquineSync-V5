// FF-46-R002: the provider's service menu, against the shapes GET/POST/PUT /service-provider/service-menu return
// (core.provider_service_menu._view; the GET adds location_types and price_types).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import ProviderServiceMenuCard from "./ProviderServiceMenuCard";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, activeBarn: { get: () => null }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;   // stable across renders, as the real hook's is
jest.mock("../../hooks/useOperationalRecovery", () => ({
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }),
}));

const ROUTE = "/service-provider/service-menu";
const VISITS = "/service-provider/visits";   // provider_visits: GET answers {items} (routes/provider_visits.own)
// core.provider_service_menu._view: a service as create_service writes it.
const service = (over = {}) => ({
  id: "psv_1", provider_user_id: "p1", seller_kind: "provider", seller_id: "p1", name: "Routine trim",
  description: "Trim and balance, all four feet.", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, active: true, terms_version: 1, revision: 1, created_at: "2026-12-01T10:00:00+00:00",
  updated_at: "2026-12-01T10:00:00+00:00", terms: "Cancel 24 hours ahead.", ...over,
});
const menu = (items) => ({ data: { items, location_types: ["barn_visit", "clinic", "mobile"], price_types: ["fixed", "estimate", "quote"] } });
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const fill = (testid, value) => fireEvent.change(screen.getByTestId(testid), { target: { value } });

beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true;
  api.get.mockResolvedValue(menu([]));
});

test("stays away while the switch is off or the reader is not a provider", async () => {
  for (const status of [404, 403]) {
    api.get.mockRejectedValueOnce(refused(status, status === 404 ? "Not found" : "Service provider account required"));
    const { container, unmount } = render(<ProviderServiceMenuCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(ROUTE, mockConfig));
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("says an owner can ask from a horse's page only where the provider's own visits read answers", async () => {
  const visits = (answer) => api.get.mockImplementation((url) => (url === VISITS ? answer() : Promise.resolve(menu([]))));
  for (const failure of [refused(404, "Not found"), refused(500), new Error("Network Error")]) {
    visits(() => Promise.reject(failure));   // provider_visits off, or no answer: no owner can be offered this menu
    const { unmount } = render(<ProviderServiceMenuCard />);
    expect(await screen.findByText(/You sell and provide each service/)).toBeInTheDocument();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(VISITS, mockConfig));
    await act(settle);
    expect(screen.queryByTestId("provider-service-menu-who-asks")).toBeNull();
    unmount();
  }
  api.get.mockClear();
  api.get.mockImplementation((url) => (url === ROUTE ? Promise.reject(refused(404, "Not found")) : Promise.resolve({ data: { items: [] } })));
  const off = render(<ProviderServiceMenuCard />);   // service_menu off: the visits read is never asked
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(ROUTE, mockConfig));
  await act(settle);
  expect(api.get).not.toHaveBeenCalledWith(VISITS, mockConfig);
  off.unmount();
  visits(() => Promise.resolve({ data: { items: [] } }));
  render(<ProviderServiceMenuCard />);
  expect(await screen.findByTestId("provider-service-menu-who-asks")).toHaveTextContent(
    "The adult owner or co-owner of a horse with one of your visits can ask for a service on your menu, or make a custom request, from that horse's page.");
});

test("a failed first load shows nothing: it says nothing about the switch", async () => {
  for (const failure of [refused(500), refused(429), new Error("Network Error")]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = render(<ProviderServiceMenuCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("an answer for someone who has since changed is dropped", async () => {
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  const { container } = render(<ProviderServiceMenuCard />);
  mockCurrent = false;
  answer(menu([service()]));
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("shows each service with words for its state; only an active one is edited or retired", async () => {
  api.get.mockResolvedValue(menu([
    service({ agreement_link: "https://example.test/agreement" }),
    service({ id: "psv_2", name: "Lameness exam", location_type: "clinic", price_type: "estimate", price_cents: 12050, terms_version: 3, revision: 3 }),
    service({ id: "psv_3", name: "Rehab plan", location_type: "mobile", price_type: "quote", price_cents: null, active: false, revision: 2 }),
  ]));
  render(<ProviderServiceMenuCard />);
  const first = await screen.findByTestId("provider-service-psv_1");
  expect(first).toHaveTextContent("On your menu");
  expect(first).toHaveTextContent("Barn visit · $85 fixed price · Terms version 1");
  expect(within(first).getByRole("link", { name: "Agreement" })).toHaveAttribute("href", "https://example.test/agreement");
  expect(screen.getByTestId("provider-service-psv_2")).toHaveTextContent("Clinic · Estimate $120.50 · Terms version 3");
  const retired = screen.getByTestId("provider-service-psv_3");
  expect(retired).toHaveTextContent("Retired");
  expect(retired).toHaveTextContent("Mobile · Price by quote");
  expect(screen.queryByTestId("provider-service-edit-psv_3")).toBeNull();
  expect(screen.queryByTestId("provider-service-retire-psv_3")).toBeNull();
  expect(screen.getByTestId("provider-service-menu")).toHaveTextContent("A request doesn't book a visit or charge anything.");
});

test("adds a service with the body the server takes, once for a double click", async () => {
  api.post.mockResolvedValue({ data: service() });
  render(<ProviderServiceMenuCard />);
  expect(await screen.findByTestId("provider-service-menu-empty")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("provider-service-add-open"));
  fill("provider-service-add-name", " Routine trim ");
  fill("provider-service-add-description", "Trim and balance, all four feet.");
  fill("provider-service-add-location", "clinic");
  fill("provider-service-add-price", "85");
  fill("provider-service-add-agreement", "https://example.test/agreement");
  fill("provider-service-add-terms", "Cancel 24 hours ahead.");
  api.get.mockResolvedValue(menu([service()]));
  const send = screen.getByTestId("provider-service-add-send");
  act(() => { fireEvent.click(send); expect(send).toBeEnabled(); fireEvent.click(send); });
  await screen.findByTestId("provider-service-psv_1");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(ROUTE, {
    name: "Routine trim", description: "Trim and balance, all four feet.", location_type: "clinic", price_type: "fixed",
    price: 85, agreement_link: "https://example.test/agreement", terms: "Cancel 24 hours ahead.",
  }, mockConfig);
  expect(toast.success).toHaveBeenCalledWith("Added to your menu.");
  expect(screen.queryByTestId("provider-service-add-form")).toBeNull();
});

test("a quote is sent without an amount", async () => {
  api.post.mockResolvedValue({ data: service({ price_type: "quote", price_cents: null }) });
  render(<ProviderServiceMenuCard />);
  fireEvent.click(await screen.findByTestId("provider-service-add-open"));
  fill("provider-service-add-name", "Rehab plan");
  fill("provider-service-add-price-type", "quote");
  expect(screen.queryByTestId("provider-service-add-price")).toBeNull();
  expect(screen.getByTestId("provider-service-add-form")).toHaveTextContent("A quote has no price until you quote it.");
  fill("provider-service-add-terms", "Quoted after an exam.");
  fireEvent.click(screen.getByTestId("provider-service-add-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toMatchObject({ price_type: "quote", price: null, description: null, agreement_link: null });
});

test("a refusal shows the server's words and keeps the form", async () => {
  api.post.mockRejectedValue(refused(422, "price is an amount above zero."));
  render(<ProviderServiceMenuCard />);
  fireEvent.click(await screen.findByTestId("provider-service-add-open"));
  fill("provider-service-add-name", "Routine trim");
  fill("provider-service-add-terms", "Cancel 24 hours ahead.");
  fireEvent.click(screen.getByTestId("provider-service-add-send"));
  expect(await screen.findByTestId("provider-service-add-notice")).toHaveTextContent("price is an amount above zero.");
  expect(screen.getByTestId("provider-service-add-name")).toHaveValue("Routine trim");
});

test("an unclear add is never sent again on its own: the menu reloads and the provider is asked to check", async () => {
  for (const failure of [refused(502), new Error("Network Error")]) {
    api.post.mockRejectedValueOnce(failure);
    const { unmount } = render(<ProviderServiceMenuCard />);
    fireEvent.click(await screen.findByTestId("provider-service-add-open"));
    fill("provider-service-add-name", "Routine trim");
    fill("provider-service-add-price", "85");
    fill("provider-service-add-terms", "Cancel 24 hours ahead.");
    const reads = api.get.mock.calls.length;
    fireEvent.click(screen.getByTestId("provider-service-add-send"));
    expect(await screen.findByTestId("provider-service-add-notice")).toHaveTextContent("We couldn't confirm the service was added. Check your menu below before adding it again.");
    expect(api.get.mock.calls.length).toBe(reads + 1);
    expect(api.post).toHaveBeenCalledTimes(1);
    unmount(); api.post.mockReset();
  }
});

test("an edit sends the revision it was loaded at; new terms are a new version", async () => {
  api.get.mockResolvedValue(menu([service({ terms_version: 2, revision: 4 })]));
  api.put.mockResolvedValue({ data: service({ terms_version: 3, revision: 5 }) });
  render(<ProviderServiceMenuCard />);
  fireEvent.click(await screen.findByTestId("provider-service-edit-psv_1"));
  expect(screen.getByTestId("provider-service-edit-form-psv_1")).toHaveTextContent("Changing the terms adds terms version 3. Requests already sent keep the version they were sent with.");
  expect(screen.getByTestId("provider-service-edit-psv_1-price")).toHaveValue(85);
  fill("provider-service-edit-psv_1-terms", "Cancel 48 hours ahead.");
  const save = screen.getByTestId("provider-service-save-psv_1");
  act(() => { fireEvent.click(save); expect(save).toBeEnabled(); fireEvent.click(save); });
  await waitFor(() => expect(screen.queryByTestId("provider-service-edit-form-psv_1")).toBeNull());
  expect(api.put).toHaveBeenCalledTimes(1);
  expect(api.put).toHaveBeenCalledWith(`${ROUTE}/psv_1`, {
    name: "Routine trim", description: "Trim and balance, all four feet.", location_type: "barn_visit", price_type: "fixed",
    price: 85, agreement_link: null, terms: "Cancel 48 hours ahead.", revision: 4,
  }, mockConfig);
});

test("an edit refused because the service changed shows the server's words and reopens from what is true now", async () => {
  api.get.mockResolvedValue(menu([service()]));
  api.put.mockRejectedValue(refused(409, "The service changed. Reload it and try again."));
  render(<ProviderServiceMenuCard />);
  fireEvent.click(await screen.findByTestId("provider-service-edit-psv_1"));
  fireEvent.click(screen.getByTestId("provider-service-save-psv_1"));
  expect(await screen.findByTestId("provider-service-notice-psv_1")).toHaveTextContent("The service changed. Reload it and try again.");
  expect(screen.queryByTestId("provider-service-edit-form-psv_1")).toBeNull();
  expect(api.get.mock.calls.filter(([url]) => url === ROUTE)).toHaveLength(2);
});

test("an unclear edit keeps the editor at its revision, so a retry after a save that landed is refused, not applied twice", async () => {
  api.get.mockResolvedValue(menu([service({ revision: 1 })]));
  api.put.mockRejectedValueOnce(new Error("Network Error"));
  render(<ProviderServiceMenuCard />);
  fireEvent.click(await screen.findByTestId("provider-service-edit-psv_1"));
  fill("provider-service-edit-psv_1-name", "Full trim");
  fireEvent.click(screen.getByTestId("provider-service-save-psv_1"));
  expect(await screen.findByTestId("provider-service-notice-psv_1")).toHaveTextContent("We couldn't confirm the change was saved. Check the service below before trying again.");
  expect(api.put).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("provider-service-edit-psv_1-name")).toHaveValue("Full trim");
  api.put.mockResolvedValue({ data: service({ revision: 2 }) });
  fireEvent.click(screen.getByTestId("provider-service-save-psv_1"));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
  expect(api.put.mock.calls[1][1].revision).toBe(1);
});

test("retiring asks first and sends once for a double click", async () => {
  api.get.mockResolvedValue(menu([service()]));
  api.post.mockResolvedValue({ data: service({ active: false, revision: 2 }) });
  render(<ProviderServiceMenuCard />);
  fireEvent.click(await screen.findByTestId("provider-service-retire-psv_1"));
  expect(screen.getByTestId("provider-service-retire-confirm-psv_1")).toHaveTextContent("requests that named it keep it as it was offered");
  expect(api.post).not.toHaveBeenCalled();
  api.get.mockResolvedValue(menu([service({ active: false, revision: 2 })]));
  const yes = screen.getByTestId("provider-service-retire-yes-psv_1");
  act(() => { fireEvent.click(yes); expect(yes).toBeEnabled(); fireEvent.click(yes); });
  await waitFor(() => expect(screen.getByTestId("provider-service-psv_1")).toHaveTextContent("Retired"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`${ROUTE}/psv_1/retire`, {}, mockConfig);
});

test("a write answered after the person changed is not applied", async () => {
  let answer;
  api.post.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  render(<ProviderServiceMenuCard />);
  fireEvent.click(await screen.findByTestId("provider-service-add-open"));
  fill("provider-service-add-name", "Routine trim");
  fill("provider-service-add-price", "85");
  fill("provider-service-add-terms", "Cancel 24 hours ahead.");
  fireEvent.click(screen.getByTestId("provider-service-add-send"));
  const reads = api.get.mock.calls.length;
  mockCurrent = false;
  await act(async () => { answer({ data: service() }); await settle(); });
  expect(toast.success).not.toHaveBeenCalled();
  expect(api.get.mock.calls.length).toBe(reads);
});
