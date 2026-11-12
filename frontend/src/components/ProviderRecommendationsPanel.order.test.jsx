// Providers Phase 4c: barn management adds an accepted medication recommendation to the barn's medication list,
// against what the real routes return (pages/__fixtures__/provider_recommendation_routes.json, kept true by
// backend/tests/test_provider_recommendations_screen_contract.py).
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import ProviderRecommendationsPanel, { CHANGED } from "./ProviderRecommendationsPanel";
import routes from "../pages/__fixtures__/provider_recommendation_routes.json";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {} };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
const med = (list) => list.items.find((row) => row.kind === "medication");
const show = (body, side = "management") => {
  api.get.mockResolvedValue({ data: body });
  return render(<ProviderRecommendationsPanel horseId="pvs-h1" side={side} />);
};

beforeEach(() => { jest.clearAllMocks(); });

test("management is offered the order once both sides accept, with an optional route where the provider gave none", async () => {
  const item = med(routes.management_can_order);
  expect(item.can_order).toBe(true);
  show(routes.management_can_order);
  const offer = await screen.findByTestId(`recommendation-order-${item.id}`);
  expect(offer).toHaveTextContent("Route (optional)");
  expect(offer).toHaveTextContent("The provider didn't name one.");
  expect(screen.getByTestId(`recommendation-route-${item.id}`)).toHaveValue("");   // never filled in for them (C54)
  expect(screen.getByTestId(`recommendation-order-yes-${item.id}`)).toHaveTextContent("Add to the medication list");
});

test("nothing is offered before both sides accept (the server decides who may: can_order)", async () => {
  show(routes.management_after);
  const item = med(routes.management_after);
  await screen.findByTestId(`recommendation-${item.id}`);
  expect(screen.queryByTestId(`recommendation-order-${item.id}`)).toBeNull();
});

test("adding it sends the route the manager typed and tells both panels", async () => {
  const item = med(routes.management_can_order);
  api.post.mockResolvedValue({ data: routes.ordered });
  const changed = jest.fn();
  window.addEventListener(CHANGED, changed);
  show(routes.management_can_order);
  fireEvent.change(await screen.findByTestId(`recommendation-route-${item.id}`), { target: { value: "  oral " } });
  fireEvent.click(screen.getByTestId(`recommendation-order-yes-${item.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Added to the barn's medication list. The provider is told."));
  expect(api.post).toHaveBeenCalledWith(`/provider-recommendations/${item.id}/order`, { route: "oral" }, {});
  expect(changed).toHaveBeenCalled();
  window.removeEventListener(CHANGED, changed);
});

test("a blank route sends no route", async () => {
  const item = med(routes.management_can_order);
  api.post.mockResolvedValue({ data: routes.ordered });
  show(routes.management_can_order);
  fireEvent.click(await screen.findByTestId(`recommendation-order-yes-${item.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`/provider-recommendations/${item.id}/order`, {}, {}));
});

test("when the medication list can't take it, it says to try again", async () => {
  const item = med(routes.management_can_order);
  api.post.mockRejectedValue(refused(503, "Medication orders from a recommendation are unavailable right now"));
  show(routes.management_can_order);
  fireEvent.click(await screen.findByTestId(`recommendation-order-yes-${item.id}`));
  expect(await screen.findByTestId("recommendation-panel-notice")).toHaveTextContent("The medication list can't take it right now. Try again in a minute.");
  expect(toast.success).not.toHaveBeenCalled();
});

test("a refusal reads in the server's words and reloads the page's panels", async () => {
  const item = med(routes.management_can_order);
  const words = "The horse's owners have changed since it was accepted, so it can't become an order. The provider can recommend it again for the owners to decide.";
  api.post.mockRejectedValue(refused(409, words));
  const changed = jest.fn();
  window.addEventListener(CHANGED, changed);
  show(routes.management_can_order);
  fireEvent.click(await screen.findByTestId(`recommendation-order-yes-${item.id}`));
  expect(await screen.findByTestId("recommendation-panel-notice")).toHaveTextContent(words);
  expect(changed).toHaveBeenCalled();
  window.removeEventListener(CHANGED, changed);
});

test("once added, it says so and offers nothing more", async () => {
  const item = med(routes.management_ordered);
  expect(item.order.id).toBeTruthy();
  show(routes.management_ordered);
  expect(await screen.findByTestId(`recommendation-ordered-${item.id}`)).toHaveTextContent("On the barn's medication list since");
  expect(screen.getByTestId(`recommendation-ordered-${item.id}`)).toHaveTextContent("No dose is recorded until someone gives one.");
  expect(screen.queryByTestId(`recommendation-order-${item.id}`)).toBeNull();
});
