// Providers Phase 4b: the Recommendations from providers panel, against what the real routes return
// (pages/__fixtures__/provider_recommendation_routes.json, kept true by
// backend/tests/test_provider_recommendations_screen_contract.py).
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import ProviderRecommendationsPanel from "./ProviderRecommendationsPanel";
import routes from "../pages/__fixtures__/provider_recommendation_routes.json";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {} };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const HORSE = "pvs-h1";
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
const serve = (body) => api.get.mockResolvedValue({ data: body });
const show = (side) => render(<ProviderRecommendationsPanel horseId={HORSE} side={side} />);
const owner = routes.owner_after.items;
const byKind = (items, kind) => items.find((row) => row.kind === kind);

beforeEach(() => { jest.clearAllMocks(); });

test.each([403, 404])("renders nothing when the route answers %s (off, or not for this reader)", async (status) => {
  api.get.mockRejectedValue(refused(status, "Not found"));
  const { container } = show("owner");
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("renders nothing when there is nothing to decide or read", async () => {
  serve({ items: [], side: "owner" });
  const { container } = show("owner");
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("asks the route for this side's list", async () => {
  serve(routes.owner_open);
  show("management");
  await screen.findByTestId("provider-recommendations-management");
  expect(api.get).toHaveBeenCalledWith(`/horses/${HORSE}/provider-recommendations`, expect.objectContaining({ params: { side: "management" } }));
});

test("shows each one with who made it, what it says and both sides' decisions in words", async () => {
  serve(routes.owner_after);
  show("owner");
  const med = byKind(owner, "medication");
  const row = await screen.findByTestId(`recommendation-${med.id}`);
  expect(row).toHaveTextContent("Medication");
  expect(row).toHaveTextContent("From Pvs-Vet, Cedar Equine Vets");
  expect(screen.getByTestId(`recommendation-medication-${med.id}`)).toHaveTextContent("Bute · 1 g · twice daily");   // only what the provider gave: Care defaults the route on an order (4c)
  expect(screen.getByTestId(`recommendation-decisions-${med.id}`)).toHaveTextContent("Owner side: accepted");
  expect(screen.getByTestId(`recommendation-decisions-${med.id}`)).toHaveTextContent("Barn management: not decided yet");
  expect(row).toHaveTextContent("Nothing changes until both sides accept.");
  expect(screen.queryByTestId(`recommendation-accept-${med.id}`)).toBeNull();   // the owner side has decided
  const feed = byKind(owner, "feed");
  expect(screen.getByTestId(`recommendation-${feed.id}`)).toHaveTextContent("Declined");
  expect(screen.getByTestId(`recommendation-decisions-${feed.id}`)).toHaveTextContent("Their reason: Ask us first; she's on the hay plan.");
  expect(screen.getByTestId(`recommendation-decisions-${feed.id}`)).toHaveTextContent("Barn management: declined");
  // decided: nothing reads as still waiting
  expect(screen.getByTestId(`recommendation-decisions-${feed.id}`)).not.toHaveTextContent("not decided yet");
  const exercise = byKind(owner, "exercise");
  expect(screen.getByTestId(`recommendation-decisions-${exercise.id}`)).not.toHaveTextContent("Barn management");   // owner side's alone
});

test("accepting sends this side's decision and reloads", async () => {
  serve(routes.owner_after);
  api.post.mockResolvedValue({ data: routes.decided_by_owner });
  show("owner");
  const turnout = byKind(owner, "turnout");
  fireEvent.click(await screen.findByTestId(`recommendation-accept-${turnout.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`/provider-recommendations/${turnout.id}/decide`,
    { side: "owner", decision: "accept" }, expect.anything()));
  expect(toast.success).toHaveBeenCalledWith("Accepted for your side. It still needs the other side.");   // the fixture row is still open
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("declining says plainly that the provider reads the reason, and sends it", async () => {
  serve(routes.management_after);
  api.post.mockResolvedValue({ data: routes.decided_by_owner });
  show("management");
  const turnout = byKind(routes.management_after.items, "turnout");
  fireEvent.click(await screen.findByTestId(`recommendation-decline-${turnout.id}`));
  expect(screen.getByTestId(`recommendation-why-hint-${turnout.id}`)).toHaveTextContent(
    "The provider will read exactly what you write here. It won't show who declined, so leave out your name");
  const box = screen.getByLabelText("Why are you declining? (optional)");
  expect(box).toHaveAccessibleDescription(expect.stringContaining("The provider will read exactly what you write here."));
  fireEvent.change(box, { target: { value: "  Not in winter.  " } });
  fireEvent.click(screen.getByTestId(`recommendation-decline-yes-${turnout.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`/provider-recommendations/${turnout.id}/decide`,
    { side: "management", decision: "decline", explanation: "Not in winter." }, expect.anything()));
  expect(toast.success).toHaveBeenCalledWith("Declined. The provider is told.");
});

test("a decline with no reason sends none", async () => {
  serve(routes.owner_after);
  api.post.mockResolvedValue({ data: routes.decided_by_owner });
  show("owner");
  const turnout = byKind(owner, "turnout");
  fireEvent.click(await screen.findByTestId(`recommendation-decline-${turnout.id}`));
  fireEvent.click(screen.getByTestId(`recommendation-decline-yes-${turnout.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`/provider-recommendations/${turnout.id}/decide`,
    { side: "owner", decision: "decline" }, expect.anything()));
});

test("one person deciding the second side is told it is a separate decision, and each reads with its role", async () => {
  const med = byKind(routes.management_after.items, "medication");
  const both = { ...med, also_decided_other_side: true };
  serve({ items: [both], side: "management" });
  show("management");
  expect(await screen.findByTestId(`recommendation-also-${med.id}`)).toHaveTextContent("You're also deciding as barn management. This is a separate decision");
  expect(screen.getByTestId(`recommendation-decisions-${med.id}`)).toHaveTextContent("Owner side: accepted by Pvs-Owner as owner");
  expect(screen.getByTestId(`recommendation-accept-${med.id}`)).toBeInTheDocument();   // still its own click
});

test("a decision in one panel reloads every panel on the page (both sides on the staff horse page)", async () => {
  const med = byKind(routes.management_after.items, "medication");
  api.get.mockImplementation((url, config) => Promise.resolve({ data: config?.params?.side === "management"
    ? routes.management_after : routes.owner_after }));
  api.post.mockResolvedValue({ data: routes.decided_by_owner });
  render(<><ProviderRecommendationsPanel horseId={HORSE} side="management" /><ProviderRecommendationsPanel horseId={HORSE} side="owner" /></>);
  await screen.findByTestId("provider-recommendations-owner");
  const reads = (side) => api.get.mock.calls.filter(([, config]) => config?.params?.side === side).length;
  expect([reads("management"), reads("owner")]).toEqual([1, 1]);
  fireEvent.click(await screen.findByTestId(`recommendation-accept-${med.id}`));
  await waitFor(() => expect([reads("management"), reads("owner")]).toEqual([2, 2]));
  expect(document.querySelectorAll("#provider-recommendations-owner, #provider-recommendations-management")).toHaveLength(2);
});

test("each button says which recommendation it decides", async () => {
  serve(routes.owner_after);
  show("owner");
  const turnout = byKind(owner, "turnout");
  expect(await screen.findByRole("button", { name: "Accept the Turnout recommendation from Pvs-Vet, Cedar Equine Vets" })).toBe(
    screen.getByTestId(`recommendation-accept-${turnout.id}`));
});

test("a refusal says why in the server's words and reloads what is out of date", async () => {
  serve(routes.owner_after);
  api.post.mockRejectedValue(refused(409, "This recommendation has already been decided, withdrawn or combined with another."));
  show("owner");
  const turnout = byKind(owner, "turnout");
  fireEvent.click(await screen.findByTestId(`recommendation-accept-${turnout.id}`));
  expect(await screen.findByTestId("recommendation-panel-notice")).toHaveTextContent("already been decided");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});
