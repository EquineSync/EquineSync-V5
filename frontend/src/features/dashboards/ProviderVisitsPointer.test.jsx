import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderVisitsPointer from "./ProviderVisitsPointer";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() } }));
const mockConfig = {};
const mockCapture = () => () => true;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const show = () => render(<MemoryRouter><ProviderVisitsPointer /></MemoryRouter>);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => { jest.clearAllMocks(); });

test("counts the requests that need an answer and links to the page", async () => {
  api.get.mockResolvedValue({ data: routes.requests });
  show();
  expect(await screen.findByTestId("provider-visits-pointer-count")).toHaveTextContent("2 requests need your answer.");
  expect(screen.getByTestId("provider-visits-pointer-link")).toHaveAttribute("href", "/service-provider/visits");
});

test("one request reads as one", async () => {
  api.get.mockResolvedValue({ data: { items: routes.requests.items.filter((row) => row.status === "open").slice(0, 1) } });
  show();
  expect(await screen.findByTestId("provider-visits-pointer-count")).toHaveTextContent("1 request needs your answer.");
});

test("reads the request list alone, so a free-plan dashboard writes no denied audit row", async () => {
  api.get.mockResolvedValue({ data: { items: [] } });
  show();
  expect(await screen.findByTestId("provider-visits-pointer-count")).toHaveTextContent("Answer requests from your clients");
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/service-provider/visit-requests"]);
});

test("stays away while the switch is off, on a refusal, or on a blip", async () => {
  for (const failure of [{ response: { status: 404 } }, { response: { status: 403 } }, new Error("Network Error")]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});
