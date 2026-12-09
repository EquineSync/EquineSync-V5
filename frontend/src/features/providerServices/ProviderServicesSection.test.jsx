// FF-46-R002: the provider's services section on the Service Provider Center. With service_menu off every route is
// 404 and the section shows nothing at all; each card gates on its own read.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import ProviderServicesSection from "./ProviderServicesSection";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, activeBarn: { get: () => null }, fmtDate: (d) => `date:${d}` }));
const mockCapture = () => () => true;
const mockConfig = {};
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }) }));

const MENU = "/service-provider/service-menu";
const REQUESTS = "/service-provider/service-requests";
const off = Object.assign(new Error("Request failed with status code 404"), { response: { status: 404, data: { detail: "Not found" } } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => jest.clearAllMocks());

test("with service_menu off the section is empty: no heading, link, button or empty state", async () => {
  api.get.mockRejectedValue(off);
  const { container } = render(<ProviderServicesSection />);
  await waitFor(() => expect(api.get.mock.calls.map(([url]) => url).sort()).toEqual([MENU, REQUESTS]));
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("each card shows on its own read's answer", async () => {
  api.get.mockImplementation((url) => (url === MENU
    ? Promise.resolve({ data: { items: [], location_types: ["barn_visit", "clinic", "mobile"], price_types: ["fixed", "estimate", "quote"] } })
    : Promise.reject(off)));
  render(<ProviderServicesSection />);
  expect(await screen.findByTestId("provider-service-menu")).toBeInTheDocument();
  await settle();
  expect(screen.queryByTestId("provider-service-requests")).toBeNull();
});
