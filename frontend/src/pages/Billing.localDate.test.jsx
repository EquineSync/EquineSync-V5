import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } };
});
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), update: jest.fn().mockResolvedValue(true),
  complete: jest.fn().mockResolvedValue(true), guardLeave: action => action(),
}) }));
import { api } from "../lib/api";
import Billing from "./Billing";
beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"] });
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/invoices/payers" ?
    [{ id: "owner-1", full_name: "Synthetic Owner", role: "horse_owner" }] : [] }));
  api.post.mockReset();
});
afterEach(() => jest.useRealTimers());
test("new invoice uses the local creation day when Chicago is still on the previous UTC date", async () => {
  // Under America/Chicago this is 2026-10-17T01:00Z, but the day is still 16.
  // Construct locally so the mounted UI case is portable in ordinary CI.
  jest.setSystemTime(new Date(2026, 9, 16, 20, 0, 0));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await waitFor(() => expect(screen.getByTestId("new-invoice-issue")).toHaveValue("2026-10-16"));
  expect(screen.getByTestId("new-invoice-due")).toHaveValue("");
  expect(api.post).not.toHaveBeenCalled();
});
