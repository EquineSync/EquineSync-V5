// FF-46-R006: each side's list of service plans, the provider's offer form and its after-a-sale setting, and the two
// ways in (Provider Home's header and the owner's horse page), against what the routes really return
// (backend/tests/test_service_plan_screen_contract.py writes the fixture). Every route is 404 while PROVIDER_FEATURES
// omits service_plans: then the pages say plans aren't available and the ways in stay away.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import routes from "../../pages/__fixtures__/service_plan_routes.json";
import visitRoutes from "../../pages/__fixtures__/provider_visit_routes.json";
import ServicePlanList from "./ServicePlanList";
import ServicePlanOffer from "./ServicePlanOffer";
import { OwnerHorseServicePlans, ProviderServicePlansLink } from "./ServicePlanLinks";
import { api } from "../../lib/api";
import { OWNER_LIST, PROVIDER_LIST, SETTINGS, cents, pagePath } from "../../lib/servicePlans";

let mockUser = { id: "farrier-1", role: "farrier", barn_id: "sp-barn" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));

const R = routes.responses;
const SENT = routes.sent;
const CENTER = "/service-provider/operating-center";
const fail = (status, detail) => Promise.reject(Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } }));
const lost = () => Promise.reject(Object.assign(new Error("Network Error"), { request: {} }));
let reads;
const off = () => fail(404, "Not Found");
// Every answer already asked for lands: promise chains finish before a timer runs, and act renders what they set.
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

function Opened() {
  const { planId } = useParams();
  return <div data-testid="opened-plan">{planId}</div>;
}
const show = (path, element) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path={path} element={element} />
      <Route path="/service-provider/service-plans/:planId" element={<Opened />} />
      <Route path="/me/service-plans/:planId" element={<Opened />} />
    </Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => (reads[url] ? reads[url]() : off()));
});

describe("the lists", () => {
  test("the provider's list says each plan's state in words and opens each plan; Offer a Plan and the setting follow the answer", async () => {
    reads = { [PROVIDER_LIST]: () => Promise.resolve({ data: R.provider_list }), [SETTINGS]: () => Promise.resolve({ data: R.settings }) };
    show(PROVIDER_LIST, <ServicePlanList side="provider" />);
    await screen.findByTestId("service-plans-list");
    expect(screen.getByTestId(`service-plan-state-${R.offer_declined.id}`)).toHaveTextContent("Not Agreed");
    expect(screen.getByTestId(`service-plan-state-${R.sold_provider.id}`)).toHaveTextContent("Ended");
    expect(screen.getByTestId(`service-plan-state-${R.offered_provider.id}`)).toHaveTextContent("Paused");
    expect(screen.getByTestId(`service-plan-${R.offered_provider.id}`)).toHaveTextContent(R.offered_provider.horse_name);
    expect(screen.getByTestId(`service-plan-open-${R.sold_provider.id}`)).toHaveAttribute("href", pagePath("provider", R.sold_provider.id));
    expect(screen.getByTestId("service-plan-offer-link")).toHaveAttribute("href", `${PROVIDER_LIST}/new`);
    expect(await screen.findByTestId("service-plan-offer-new-owners")).toBeChecked();
  });

  test("an owner's list names each provider and marks what waits for the owner's decision", async () => {
    mockUser = { id: "owner-1", role: "horse_owner", barn_id: "sp-barn" };
    reads = { [OWNER_LIST]: () => Promise.resolve({ data: R.offered_owner_list }) };
    show(OWNER_LIST, <ServicePlanList side="owner" />);
    const row = await screen.findByTestId(`service-plan-${R.offered_provider.id}`);
    expect(row).toHaveTextContent(R.offered_provider.provider_name);
    expect(row).toHaveTextContent(cents(SENT.offer.terms.price_cents));
    expect(within(row).getByTestId(`service-plan-state-${R.offered_provider.id}`)).toHaveTextContent("Offered");
    expect(within(row).getByTestId(`service-plan-waiting-${R.offered_provider.id}`)).toHaveTextContent("Waiting for You");
    expect(screen.queryByTestId("service-plan-offer-link")).toBeNull();
    expect(screen.queryByTestId("service-plan-settings")).toBeNull();
    fireEvent.click(within(row).getByTestId(`service-plan-open-${R.offered_provider.id}`));
    expect(await screen.findByTestId("opened-plan")).toHaveTextContent(R.offered_provider.id);
  });

  test("the provider's list marks only what waits for the provider: not its own proposal, nor a plan that ended", async () => {
    // The owner's pause waits for the provider; the provider's own renewal waits for the owner; an ended plan waits for no one.
    // A plan that ended can still hold the owner's open pause (a sale ends the plan and withdraws nothing): it waits for no one.
    const ownRenewal = { ...R.renewal_owner, id: `${R.renewal_owner.id}-renewal` };
    const endedWithPause = { ...R.pause_provider, id: `${R.pause_provider.id}-ended`, status: { ...R.pause_provider.status, state: "ended" } };
    reads = {
      [PROVIDER_LIST]: () => Promise.resolve({ data: { items: [R.pause_provider, ownRenewal, R.sold_provider, endedWithPause] } }),
      [SETTINGS]: () => Promise.resolve({ data: R.settings }),
    };
    show(PROVIDER_LIST, <ServicePlanList side="provider" />);
    await screen.findByTestId("service-plans-list");
    expect(screen.getByTestId(`service-plan-waiting-${R.pause_provider.id}`)).toHaveTextContent("Waiting for You");
    expect(screen.getByTestId(`service-plan-${ownRenewal.id}`)).toBeTruthy();
    expect(screen.queryByTestId(`service-plan-waiting-${ownRenewal.id}`)).toBeNull();
    expect(screen.getByTestId(`service-plan-${R.sold_provider.id}`)).toBeTruthy();
    expect(screen.queryByTestId(`service-plan-waiting-${R.sold_provider.id}`)).toBeNull();
    expect(screen.getByTestId(`service-plan-state-${endedWithPause.id}`)).toHaveTextContent("Ended");
    expect(screen.queryByTestId(`service-plan-waiting-${endedWithPause.id}`)).toBeNull();
  });

  test("a plan the owner's sale ended is not on the owner's list", async () => {
    reads = { [OWNER_LIST]: () => Promise.resolve({ data: R.owner_list }) };
    show(OWNER_LIST, <ServicePlanList side="owner" />);
    await screen.findByTestId("service-plans-list");
    expect(screen.queryByTestId(`service-plan-${R.sold_provider.id}`)).toBeNull();
  });

  test.each([["provider", PROVIDER_LIST, "You haven't offered a service plan yet."], ["owner", OWNER_LIST, "No provider has offered you a service plan."]])(
    "%s: an empty answer says so", async (side, path, words) => {
      reads = { [path]: () => Promise.resolve({ data: { items: [] } }), [SETTINGS]: () => Promise.resolve({ data: R.settings }) };
      show(path, <ServicePlanList side={side} />);
      expect(await screen.findByTestId("service-plans-empty")).toHaveTextContent(words);
    });

  test("while service plans are off the provider's page says so, with no offer link and no setting", async () => {
    reads = {};
    show(PROVIDER_LIST, <ServicePlanList side="provider" />);
    expect(await screen.findByTestId("service-plans-read-refused")).toBeTruthy();
    expect(screen.queryByTestId("service-plan-offer-link")).toBeNull();
    expect(screen.queryByTestId("service-plan-settings")).toBeNull();
    expect(api.get).not.toHaveBeenCalledWith(SETTINGS, expect.anything());
  });

  test("the after-a-sale setting sends what the route took and shows the stored answer", async () => {
    reads = { [PROVIDER_LIST]: () => Promise.resolve({ data: { items: [] } }), [SETTINGS]: () => Promise.resolve({ data: R.settings }) };
    api.put.mockResolvedValue({ data: R.settings_saved });
    show(PROVIDER_LIST, <ServicePlanList side="provider" />);
    const box = await screen.findByTestId("service-plan-offer-new-owners");
    expect(box.checked).toBe(R.settings.offer_to_new_owners);
    fireEvent.click(box);
    expect(await screen.findByTestId("service-plan-settings-notice")).toHaveTextContent("Saved.");
    expect(api.put.mock.calls.map(([url, body]) => [url, body])).toEqual([[SETTINGS, SENT.settings]]);
    expect(box.checked).toBe(R.settings_saved.offer_to_new_owners);
  });
});

describe("Offer a Plan", () => {
  const horse = visitRoutes.center.shared_horses[0];
  const { operation_id: recordedId, ...offerBody } = SENT.offer;   // the route took an id; the screen makes its own
  const OPERATION = /^[A-Za-z0-9_-]{8,120}$/;   // core/provider_service_plans._OPERATION
  const sentBodies = () => api.post.mock.calls.map(([, body]) => body);
  const fill = () => {
    fireEvent.change(screen.getByTestId("offer-horse"), { target: { value: horse.id } });
    fireEvent.change(screen.getByTestId("offer-service"), { target: { value: SENT.offer.terms.service } });
    fireEvent.change(screen.getByTestId("offer-price"), { target: { value: "90" } });
    fireEvent.change(screen.getByTestId("offer-description"), { target: { value: SENT.offer.terms.description } });
    fireEvent.change(screen.getByTestId("offer-effective_from"), { target: { value: SENT.offer.effective_from } });
    fireEvent.change(screen.getByTestId("offer-ends_on"), { target: { value: SENT.offer.ends_on } });
  };
  const ready = () => { reads = { [CENTER]: () => Promise.resolve({ data: visitRoutes.center }), [PROVIDER_LIST]: () => Promise.resolve({ data: { items: [] } }) }; };

  test("the form sends the body the route took, for a horse shared with this provider, and opens the new plan", async () => {
    ready();
    api.post.mockResolvedValue({ data: R.offered_provider });
    show(`${PROVIDER_LIST}/new`, <ServicePlanOffer />);
    await screen.findByTestId("offer-horse");
    expect(within(screen.getByTestId("offer-horse")).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose a horse", ...visitRoutes.center.shared_horses.map((h) => h.name)]);
    fill();
    fireEvent.click(screen.getByTestId("service-plan-offer-send"));
    expect(await screen.findByTestId("opened-plan")).toHaveTextContent(R.offered_provider.id);
    expect(recordedId).toMatch(OPERATION);
    const [[url, { operation_id: madeId, ...made }]] = api.post.mock.calls;
    expect([url, made]).toEqual([PROVIDER_LIST, { ...offerBody, horse_id: horse.id }]);
    expect(madeId).toMatch(OPERATION);
  });

  test("nothing is sent without a horse or a price", async () => {
    ready();
    show(`${PROVIDER_LIST}/new`, <ServicePlanOffer />);
    await screen.findByTestId("offer-horse");
    fireEvent.click(screen.getByTestId("service-plan-offer-send"));
    expect(screen.getByTestId("service-plan-offer-problem")).toHaveTextContent("Choose the horse this plan is for.");
    fill();
    fireEvent.change(screen.getByTestId("offer-price"), { target: { value: "ninety" } });
    fireEvent.click(screen.getByTestId("service-plan-offer-send"));
    expect(screen.getByTestId("service-plan-offer-problem")).toHaveTextContent("Enter the price in dollars");
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a refusal says the server's words and frees the form; the next offer goes with a new operation_id", async () => {
    ready();
    const words = "This horse's access doesn't carry that category.";
    const refused = () => fail(422, words);
    const send = () => fireEvent.click(screen.getByTestId("service-plan-offer-send"));
    const freed = () => {
      expect(screen.getByTestId("service-plan-offer-fields")).not.toBeDisabled();
      expect(screen.getByTestId("service-plan-offer-send")).toHaveTextContent("Offer Plan");
    };
    api.post.mockImplementationOnce(refused);
    show(`${PROVIDER_LIST}/new`, <ServicePlanOffer />);
    await screen.findByTestId("offer-horse");
    fill();
    send();
    const problem = await screen.findByTestId("service-plan-offer-problem");
    expect(problem).toHaveTextContent(words);
    freed();
    // A refusal of an offer that was being held after an unclear answer frees it too: the held body and its
    // operation_id go, and what is sent next is the form as it now stands, under a new operation_id.
    api.post.mockImplementationOnce(lost);
    send();
    await waitFor(() => expect(screen.getByTestId("service-plan-offer-send")).toHaveTextContent("Check Again"));
    api.post.mockImplementationOnce(refused);
    send();
    // Each send takes the last words away, so the refusal is looked for afresh, not on the node it showed first.
    await waitFor(() => expect(screen.getByTestId("service-plan-offer-problem")).toHaveTextContent(words));
    freed();
    fireEvent.change(screen.getByTestId("offer-price"), { target: { value: "95" } });
    api.post.mockResolvedValueOnce({ data: R.offered_provider });
    send();
    expect(await screen.findByTestId("opened-plan")).toHaveTextContent(R.offered_provider.id);
    const [first, held, again, next] = sentBodies();
    expect(held.operation_id).not.toBe(first.operation_id);
    expect(again).toEqual(held);
    expect(next.operation_id).toMatch(OPERATION);
    expect(next.operation_id).not.toBe(again.operation_id);
    expect(next).toEqual({ ...again, terms: { ...again.terms, price_cents: 9500 }, operation_id: next.operation_id });
  });

  test.each([
    ["no answer", lost], ["a 500", () => fail(500, "Internal Server Error")], ["a 408", () => fail(408, "Request Timeout")],
    ["a 429", () => fail(429, "Too many requests.")],
    // A 401 may come after the offer landed and before the answer did: the offer stays held, id and all, for Check Again.
    ["a 401", () => fail(401, "Not authenticated")],
  ])("after %s the fields stay as sent, and Check Again sends the same offer, operation_id included", async (_, answer) => {
    ready();
    api.post.mockImplementationOnce(answer);
    show(`${PROVIDER_LIST}/new`, <ServicePlanOffer />);
    await screen.findByTestId("offer-horse");
    fill();
    fireEvent.click(screen.getByTestId("service-plan-offer-send"));
    const problem = await screen.findByTestId("service-plan-offer-problem");
    expect(problem).toHaveTextContent("We couldn't confirm the offer was made. Check Again sends this same offer, and it can't make a second plan.");
    expect(within(problem).getByRole("link")).toHaveAttribute("href", PROVIDER_LIST);
    expect(screen.getByTestId("service-plan-offer-fields")).toBeDisabled();
    expect(screen.getByTestId("offer-horse")).toBeDisabled();
    expect(screen.getByTestId("offer-effective_from")).toBeDisabled();
    fireEvent.change(screen.getByTestId("offer-price"), { target: { value: "95" } });   // whatever is typed now, the body as sent goes
    expect(screen.getByTestId("service-plan-offer-send")).toHaveTextContent("Check Again");
    api.post.mockResolvedValueOnce({ data: R.offered_provider });
    fireEvent.click(screen.getByTestId("service-plan-offer-send"));
    expect(await screen.findByTestId("opened-plan")).toHaveTextContent(R.offered_provider.id);
    const [first, again] = sentBodies();
    expect(again).toEqual(first);
    expect(first.operation_id).toMatch(OPERATION);
  });

  test("no form while service plans are off, and none without a shared horse", async () => {
    reads = { [CENTER]: () => Promise.resolve({ data: visitRoutes.center }) };
    const first = show(`${PROVIDER_LIST}/new`, <ServicePlanOffer />);
    expect(await screen.findByTestId("service-plan-offer-read-refused")).toBeTruthy();
    expect(screen.queryByTestId("offer-horse")).toBeNull();
    first.unmount();
    reads = { [CENTER]: () => Promise.resolve({ data: { ...visitRoutes.center, shared_horses: [] } }), [PROVIDER_LIST]: () => Promise.resolve({ data: { items: [] } }) };
    show(`${PROVIDER_LIST}/new`, <ServicePlanOffer />);
    expect(await screen.findByTestId("service-plan-offer-no-horses")).toBeTruthy();
  });
});

describe("the ways in", () => {
  test("Provider Home's button opens the provider's plans, and stays away while plans are off", async () => {
    // The button names the page and nothing more, even with a plan waiting: the list's pill says what waits.
    reads = { [PROVIDER_LIST]: () => Promise.resolve({ data: { items: [R.pause_provider, R.sold_provider] } }) };
    const first = render(<MemoryRouter><ProviderServicePlansLink /></MemoryRouter>);
    const link = await screen.findByTestId("provider-service-plans-link");
    expect(link).toHaveTextContent(/^Service Plans$/);
    expect(link).toHaveAttribute("href", PROVIDER_LIST);
    first.unmount();
    reads = {};
    render(<MemoryRouter><ProviderServicePlansLink /></MemoryRouter>);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    await settle();   // the 404 lands before the page is checked
    expect(screen.queryByTestId("provider-service-plans-link")).toBeNull();
  });

  test("the owner's horse page shows that horse's plans only, and nothing while plans are off", async () => {
    // The owner's list also holds a plan for their other horse, waiting on them too: this horse's page counts neither.
    const [plan] = R.offered_owner_list.items;
    const otherHorse = { ...plan, id: `${plan.id}-other-horse`, subject_id: "sp-h2", horse_name: "Kid's pony" };
    reads = { [OWNER_LIST]: () => Promise.resolve({ data: { ...R.offered_owner_list, items: [plan, otherHorse] } }) };
    const first = render(<MemoryRouter><OwnerHorseServicePlans horseId={R.offered_provider.subject_id} /></MemoryRouter>);
    const section = await screen.findByTestId("owner-horse-service-plans");
    expect(section).toHaveTextContent("A provider has a service plan for this horse.");
    expect(section).toHaveTextContent("One is waiting for your decision.");
    expect(within(section).getByTestId("owner-horse-service-plans-link")).toHaveAttribute("href", OWNER_LIST);
    first.unmount();
    const other = render(<MemoryRouter><OwnerHorseServicePlans horseId="another-horse" /></MemoryRouter>);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    await settle();   // the list's answer lands before the page is checked
    expect(screen.queryByTestId("owner-horse-service-plans")).toBeNull();
    other.unmount();
    reads = {};
    render(<MemoryRouter><OwnerHorseServicePlans horseId={R.offered_provider.subject_id} /></MemoryRouter>);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
    await settle();   // the 404 lands before the page is checked
    expect(screen.queryByTestId("owner-horse-service-plans")).toBeNull();
  });
});
