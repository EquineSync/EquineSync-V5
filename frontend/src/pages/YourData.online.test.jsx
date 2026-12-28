// FF-03-R008: deleting the account needs a connection. While the browser reports none, Delete My Account is turned
// off and says why; a press that left with no connection says it wasn't sent.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import YourData from "./YourData";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, tokens: { clear: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: jest.fn(() => false) }));
jest.mock("../components/SessionsCard", () => () => <div data-testid="sessions-card" />);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const ALLOW = { decision: "allow", reason_code: "ok", message: null, plans_to_cancel: [], store_subscriptions: [] };
const PREVIEW = [{ kind: "removed", title: "Removed when you delete", items: ["Your name and email address."] }];
let onLine = true;
beforeAll(() => { Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => onLine }); });
beforeEach(() => { onLine = true; jest.clearAllMocks(); });
const goOffline = () => { onLine = false; act(() => { window.dispatchEvent(new Event("offline")); }); };
const goOnline = () => { onLine = true; act(() => { window.dispatchEvent(new Event("online")); }); };

const show = async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/account/deletion-check" ? ALLOW
    : url === "/account/deletion-preview" ? { sections: PREVIEW } : url === "/my-practice-photo-consents" ? [] : {} }));
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", barn_id: "barn-a" }, logout: jest.fn() });
  render(
    <MemoryRouter initialEntries={["/settings/your-data"]}>
      <Routes><Route path="/settings/your-data" element={<YourData />} /></Routes>
    </MemoryRouter>,
  );
  fireEvent.change(await screen.findByLabelText("Type DELETE to confirm"), { target: { value: "DELETE" } });
};
const deleteButton = () => screen.getByTestId("your-data-delete");
const note = () => screen.queryByTestId("your-data-delete-online-required");

test("Delete My Account is turned off with the reason while offline, and back on when the connection returns", async () => {
  await show();
  expect(deleteButton()).toBeEnabled();
  expect(note()).not.toBeInTheDocument();
  goOffline();
  expect(deleteButton()).toBeDisabled();
  expect(note()).toHaveTextContent("Online required");
  expect(note()).toHaveTextContent("This needs a connection. It is turned off until you are connected.");
  fireEvent.submit(deleteButton().closest("form"));
  expect(api.post).not.toHaveBeenCalled();
  goOnline();
  expect(deleteButton()).toBeEnabled();
  expect(note()).not.toBeInTheDocument();
});

test("a deletion that left with no connection says it wasn't sent", async () => {
  await show();
  api.post.mockRejectedValue({ config: { _leftOffline: true } });
  fireEvent.click(deleteButton());
  expect(await screen.findByTestId("your-data-delete-error")).toHaveTextContent(
    "This needs a connection, so it was not sent. Press it again once you are connected.");
});

test("a deletion whose answer was lost online keeps the page's own words", async () => {
  await show();
  api.post.mockRejectedValue({ config: { _leftOffline: false } });
  fireEvent.click(deleteButton());
  expect(await screen.findByTestId("your-data-delete-error")).toHaveTextContent(
    "Your account could not be deleted. Please try again or contact support.");
});
