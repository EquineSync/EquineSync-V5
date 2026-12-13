// FF-46-R002: the provider's service menu when two reads of it answer out of order. "Try again" reads the menu
// whenever it is pressed, and every write reads the menu itself once it is saved, so a Try again read can still be out
// when a write's own read answers. Only the latest read's answer or failure is used.
// Shapes as the server returns them: GET /service-provider/service-menu and POST .../retire
// (core.provider_service_menu._view); a server failure as the app's server sends it (500, a plain-text body).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import ProviderServiceMenuCard from "./ProviderServiceMenuCard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, activeBarn: { get: () => null }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
const mockCapture = () => () => true;   // stable across renders, as the real hook's is
jest.mock("../../hooks/useOperationalRecovery", () => ({
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }),
}));

const ROUTE = "/service-provider/service-menu";
const service = (over = {}) => ({
  id: "psv_1", provider_user_id: "p1", seller_kind: "provider", seller_id: "p1", name: "Routine trim",
  description: "Trim and balance, all four feet.", location_type: "barn_visit", price_type: "fixed", price_cents: 8500,
  agreement_link: null, active: true, terms_version: 1, revision: 1, created_at: "2026-12-01T10:00:00+00:00",
  updated_at: "2026-12-01T10:00:00+00:00", terms: "Cancel 24 hours ahead.", ...over,
});
const RETIRED = { active: false, revision: 2 };   // retire_service changes these two of the fields a menu row shows
const FIRST = service();
const SECOND = service({ id: "psv_2", name: "Corrective shoeing", price_type: "quote", price_cents: null });
const menu = (...items) => ({ data: { items, location_types: ["barn_visit", "clinic", "mobile"], price_types: ["fixed", "estimate", "quote"] } });
const serverFailed = () => Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: "Internal Server Error" } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const menuReads = () => api.get.mock.calls.filter(([url]) => url === ROUTE).length;
const retire = async (id) => {
  fireEvent.click(await screen.findByTestId(`provider-service-retire-${id}`));
  fireEvent.click(screen.getByTestId(`provider-service-retire-yes-${id}`));
};

beforeEach(() => { jest.clearAllMocks(); });

// Two services are on the menu. The provider retires the second; that is saved, but the menu read after it fails, so
// the card keeps the last menu and offers Try again. Try again is pressed and its read is still out when the provider
// retires the first service, which is saved and reads the menu itself. Returns how to answer the Try again read.
const tryAgainStillOut = async () => {
  let answer;
  const early = new Promise((resolve, reject) => { answer = { with: resolve, failing: reject }; });
  api.get.mockResolvedValueOnce(menu(FIRST, SECOND))                                  // the card's first read
    .mockRejectedValueOnce(serverFailed())                                            // the read after the second is retired
    .mockReturnValueOnce(early)                                                       // Try again: served now, answered last
    .mockResolvedValueOnce(menu({ ...FIRST, ...RETIRED }, { ...SECOND, ...RETIRED }));   // the read after the first is retired
  api.post.mockResolvedValueOnce({ data: { ...SECOND, ...RETIRED } }).mockResolvedValueOnce({ data: { ...FIRST, ...RETIRED } });
  render(<ProviderServiceMenuCard />);
  await retire("psv_2");
  const failed = await screen.findByTestId("provider-service-menu-failed");
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(menuReads()).toBe(3));
  await retire("psv_1");
  await waitFor(() => expect(screen.getByTestId("provider-service-psv_1")).toHaveTextContent("Retired"));
  expect(screen.queryByTestId("provider-service-menu-failed")).not.toBeInTheDocument();
  expect(menuReads()).toBe(4);
  return answer;
};

test("Try again's read, answered after a write's own menu read, does not put a retired service back on the menu", async () => {
  const answer = await tryAgainStillOut();
  // It was served before the first service was retired, so it still has it on the menu.
  await act(async () => { answer.with(menu(FIRST, { ...SECOND, ...RETIRED })); await settle(); });
  expect(screen.getByTestId("provider-service-psv_1")).toHaveTextContent("Retired");
  expect(screen.getByTestId("provider-service-psv_1")).not.toHaveTextContent("On your menu");
  expect(screen.queryByTestId("provider-service-retire-psv_1")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("Try again's read, failing after a write's own menu read, does not mark the fresh menu as not loaded", async () => {
  const answer = await tryAgainStillOut();
  await act(async () => { answer.failing(serverFailed()); await settle(); });
  expect(screen.queryByTestId("provider-service-menu-failed")).not.toBeInTheDocument();
  expect(screen.getByTestId("provider-service-psv_1")).toHaveTextContent("Retired");
});
