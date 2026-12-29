// FF-27-R001 (the founder, 24 Dec 2026): a directory listing is for providers on the Provider plan, the trial included.
// The card reads GET /service-provider/directory/listing's `on_provider_plan` and `plan_words` (core/provider_directory.py
// own(), NOT_ON_PLAN and HIDDEN_OFF_PLAN); an answer without them is an older server's and reads as on the plan.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderDirectoryListingCard from "./ProviderDirectoryListingCard";
import { ProviderCheckoutScope } from "../../components/ProviderPlanOffer";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockContext = { capture: () => () => true, requestConfig: {}, user: { id: "p1", role: "veterinarian" } };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("../../lib/nativeShell", () => ({ isNativeShell: () => false, STORE_BILLING_UNAVAILABLE_NOTE: "" }));

const ROUTE = "/service-provider/directory/listing";
const NOT_ON_PLAN = "A directory listing is for providers on the Provider plan, the trial included. You can save a draft now "
  + "and send it for review once you're on the plan.";
const HIDDEN = "Hidden from search while you're not on the Provider plan. It shows again as published once you're back on the plan.";
const draft = { id: "plv_1", number: 1, status: "draft", fields: { display_name: { value: "Avery Equine Vet", public: true } },
  updated_at: "2026-12-01T10:00:00+00:00" };
const published = { ...draft, id: "plv_0", number: 1, status: "published", decision: { decision: "publish", reason: "Fine", at: "2026-11-30" } };
const listing = (over = {}) => ({ id: "pls_1", category: "vet", state: "unlisted", published_version_id: null, public_fields: null,
  withdrawn: false, restrictions: [], ...over });
const answer = (body) => (url) => {
  if (url === ROUTE) return Promise.resolve({ data: body });
  if (url === "/subscriptions/me") return Promise.resolve({ data: { checkout_open: true } });
  return Promise.reject(new Error(`unexpected ${url}`));
};
const show = () => render(
  <MemoryRouter><ProviderCheckoutScope><ProviderDirectoryListingCard /></ProviderCheckoutScope></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); });

test("R001 off the plan: the card says a listing needs the Provider plan, links to it, and Send for review waits", async () => {
  api.get.mockImplementation(answer({ listing: listing(), versions: [draft], on_provider_plan: false, plan_words: NOT_ON_PLAN }));
  show();
  expect(await screen.findByTestId("provider-directory-plan")).toHaveTextContent(NOT_ON_PLAN);
  expect(await screen.findByTestId("provider-directory-plan-link")).toHaveAttribute("href", "/billing/subscription");
  expect(screen.getByTestId("provider-directory-submit")).toBeDisabled();
  expect(screen.getByTestId("provider-directory-plan-send")).toHaveTextContent("once you're on the Provider plan");
  expect(screen.getByTestId("provider-directory-save")).toBeEnabled();     // a draft can still be saved
});

test("R001 a published listing hidden by a lapsed plan reads Not in search, never In search", async () => {
  api.get.mockImplementation(answer({
    listing: listing({ state: "listed", published_version_id: "plv_0", public_fields: { display_name: "Avery Equine Vet" } }),
    versions: [published], on_provider_plan: false, plan_words: HIDDEN }));
  show();
  expect(await screen.findByTestId("provider-directory-state-words")).toHaveTextContent(HIDDEN);
  expect(screen.getByTestId("provider-directory-listing-state")).toHaveTextContent("Not in search");
  const section = screen.getByTestId("provider-directory-published");
  expect(within(section).getByText("Not shown in search while you're not on the Provider plan.")).toBeInTheDocument();
  expect(screen.queryByText(/What search shows/)).toBeNull();
  expect(screen.queryByText("In search")).toBeNull();
  expect(screen.queryByTestId("provider-directory-plan")).toBeNull();     // said once, in the state line
});

test("R001 on the plan, or from a server that doesn't say, the card is as before", async () => {
  for (const extra of [{ on_provider_plan: true, plan_words: null }, {}]) {
    api.get.mockImplementation(answer({
      listing: listing({ state: "listed", published_version_id: "plv_0", public_fields: { display_name: "Avery Equine Vet" } }),
      versions: [published], ...extra }));
    const { unmount } = show();
    await waitFor(() => expect(screen.getByTestId("provider-directory-listing-state")).toHaveTextContent("In search"));
    expect(screen.getByText("What search shows: the fields you marked public, and nothing else.")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-directory-plan")).toBeNull();
    expect(screen.queryByTestId("provider-directory-plan-link")).toBeNull();
    unmount();
  }
});
