// FF-27-R004: the probe-gated way in to /directory (GET /directory/providers?limit=1, core/provider_directory.py search()).
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import FindProviderLink from "./FindProviderLink";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() } }));
const mockConfig = { _expectedUser: "u1" };
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
// The hook keeps the callback it is given, so a test can seal the link as a person, barn or role change does.
let mockOnLock = null;
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: (onLock) => { mockOnLock = onLock; return mockContext; } }));

const show = () => render(<MemoryRouter><FindProviderLink /></MemoryRouter>);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const ORDERING = { basis: "display name (case-folded, character-code order), then listing id", explanation: "x", paid_placement: false };

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; mockOnLock = null; });

test("stays away while the switch is off, on a refusal, a blip or a foreign answer", async () => {
  for (const answer of [
    () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } }),
    () => Promise.reject({ response: { status: 403, data: { detail: "Facility unavailable" } } }),
    () => Promise.reject({ response: { status: 402, data: { detail: { code: "payment_required", message: "Add a payment method to start using EquineSync." } } } }),
    () => Promise.reject({ response: { status: 502, data: {} } }),
    () => Promise.reject(new Error("Network Error")),
    () => Promise.resolve({ data: "<!doctype html>" }),
    () => Promise.resolve({ data: { items: null } }),
  ]) {
    api.get.mockImplementationOnce(answer);
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("asks for one listing and links to the directory once the route answers, even with none listed", async () => {
  api.get.mockResolvedValue({ data: { items: [], ordering: ORDERING, filters: { category: null, state: null }, next: null } });
  show();
  expect(await screen.findByTestId("find-provider-link")).toHaveAttribute("href", "/directory");
  expect(api.get).toHaveBeenCalledWith("/directory/providers", { ...mockConfig, params: { limit: 1 } });
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("find-provider")).not.toHaveTextContent(/rank|rating|review|best|top/i);
});

test("an answer for someone who has since changed is dropped", async () => {
  let finish;
  api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  const { container } = show();
  mockCurrent = false;
  finish({ data: { items: [] } });
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("when the screen is sealed by a person, barn or role change, the link goes", async () => {
  api.get.mockResolvedValue({ data: { items: [], ordering: ORDERING, filters: { category: null, state: null }, next: null } });
  show();
  await screen.findByTestId("find-provider-link");
  act(() => mockOnLock());
  expect(screen.queryByTestId("find-provider")).toBeNull();
});
