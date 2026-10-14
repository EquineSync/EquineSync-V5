import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import Support from "./Support";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockUser = { id: "author", barn_id: "barn", email: "author@example.invalid" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
const mockPreserve = jest.fn(async () => true);
const mockComplete = jest.fn(async () => true);
let mockOptions;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  mockOptions = options;
  return { status: "ready", ready: true, preserve: mockPreserve, complete: mockComplete };
} }));
const saved = { form: { subject: "Unfinished request", message: "Private unfinished report detail.", category: "access", severity: "high", preferred_contact: "app" } };
beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "author", barn_id: "barn", email: "author@example.invalid" }; mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); });
const restore = (value = saved) => act(() => mockOptions.onRestore(value));

test("restores private fields without sending, clears plaintext on lock, and does not save URL or user agent", async () => {
  render(<Support />); restore();
  expect(screen.getByTestId("support-subject")).toHaveValue(saved.form.subject);
  expect(api.post).not.toHaveBeenCalled();
  expect(mockOptions.value).toEqual({ form: saved.form, pendingCreate: null });
  act(() => mockOptions.onLock());
  expect(screen.getByTestId("support-subject")).toHaveValue("");
  expect(screen.getByTestId("support-message")).toHaveValue("");
});

test("private preservation failure stops submission without losing input", async () => {
  mockPreserve.mockRejectedValue(new Error("Private storage unavailable"));
  render(<Support />); restore();
  fireEvent.submit(screen.getByTestId("support-form"));
  await screen.findByText("Private storage unavailable");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("support-message")).toHaveValue(saved.form.message);
});

test("lost reply checks a scoped receipt and never sends a second ticket", async () => {
  api.post.mockRejectedValue(new Error("Lost reply"));
  render(<Support />); restore();
  fireEvent.submit(screen.getByTestId("support-form"));
  await screen.findByText(/outcome is unknown/);
  const command = api.post.mock.calls[0][1];
  expect(mockPreserve).toHaveBeenCalledWith({ form: saved.form, pendingCreate: { state: "unknown", request_id: command.request_id } });
  expect(screen.getByTestId("support-subject")).toBeDisabled();
  api.get.mockResolvedValue({ data: { ticket: { id: "ticket-1", admin_ref: "st_abc", status: "new" } } });
  fireEvent.submit(screen.getByTestId("support-form"));
  await screen.findByTestId("support-confirmation");
  expect(api.get).toHaveBeenCalledWith(`/support/tickets/create-receipts/${command.request_id}`);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(mockComplete).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("support-message")).toHaveValue("");
});

test("restored pending request remains held on missing receipt without automatic sends", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  render(<Support />); restore({ ...saved, pendingCreate: { state: "unknown", request_id: "pending-ticket-1" } });
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.submit(screen.getByTestId("support-form"));
  await screen.findByText(/original request may still arrive/);
  expect(screen.getByTestId("support-message")).toHaveValue(saved.form.message);
  expect(screen.getByTestId("support-subject")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("known validation denial retains editable input for correction", async () => {
  api.post.mockRejectedValue({ response: { status: 422, data: { detail: "Please correct this request" } } });
  render(<Support />); restore();
  fireEvent.submit(screen.getByTestId("support-form"));
  await screen.findByText("Please correct this request");
  await waitFor(() => expect(screen.getByTestId("support-subject")).toBeEnabled());
  expect(screen.getByTestId("support-message")).toHaveValue(saved.form.message);
  expect(mockComplete).not.toHaveBeenCalled();
});

test.each(["lock", "account", "barn"])("a deferred submission after %s change cannot display a receipt or complete the new journal", async (kind) => {
  let resolve;
  api.post.mockReturnValue(new Promise((done) => { resolve = done; }));
  const view = render(<Support />); restore();
  fireEvent.submit(screen.getByTestId("support-form"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  if (kind === "lock") act(() => mockOptions.onLock());
  else { mockUser = { ...mockUser, ...(kind === "account" ? { id: "next-author" } : { barn_id: "next-barn" }) }; view.rerender(<Support />); }
  await act(async () => { resolve({ data: { ticket: { id: "old-ticket", admin_ref: "st_old", status: "new" } } }); });
  expect(screen.queryByTestId("support-confirmation")).not.toBeInTheDocument();
  expect(screen.getByTestId("support-message")).toHaveValue("");
  expect(mockComplete).not.toHaveBeenCalled();
});

test("a deferred receipt after lock does not resurrect the old ticket", async () => {
  let resolve;
  api.get.mockReturnValue(new Promise((done) => { resolve = done; }));
  render(<Support />); restore({ ...saved, pendingCreate: { request_id: "old-request", state: "unknown" } });
  fireEvent.submit(screen.getByTestId("support-form"));
  act(() => mockOptions.onLock());
  await act(async () => { resolve({ data: { ticket: { id: "old-ticket", admin_ref: "st_old", status: "new" } } }); });
  expect(screen.queryByTestId("support-confirmation")).not.toBeInTheDocument();
  expect(mockComplete).not.toHaveBeenCalled();
});
