// The Messages views the menu remembers (lib/messageViews) are cleared whenever refreshMe replaces the signed-in
// account, so a change to the account (a payment, an adult date of birth) reaches the menu without a reload (the lead,
// #1990 comment 7695930712). A re-read that replaces nothing clears nothing.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { AuthProvider, useAuth } from "./AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";
import { resetMessageViews } from "../lib/messageViews";

jest.mock("../lib/messageViews", () => ({ resetMessageViews: jest.fn() }));
jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));

const rider = { id: "r", full_name: "Robin", role: "rider", barn_id: "barn-a", payment_required: true };
let auth;
function Proof() {
  auth = useAuth();
  return auth.user ? <p>{auth.user.full_name} signed in</p> : <p>Signed out</p>;
}
beforeEach(() => {
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "access-r", refresh_token: "refresh-r" });
  jest.spyOn(api, "get").mockResolvedValue({ data: rider });
  resetMessageViews.mockClear();
});
afterEach(() => { jest.restoreAllMocks(); });

test("a re-read that replaces the account clears what the menu remembered", async () => {
  render(<AuthProvider><Proof /></AuthProvider>);
  await screen.findByText("Robin signed in");
  resetMessageViews.mockClear();
  api.get.mockResolvedValueOnce({ data: { ...rider, payment_required: false } });
  let result;
  await act(async () => { result = await auth.refreshMe(); });
  expect(result).toMatchObject({ id: "r", payment_required: false });
  expect(resetMessageViews).toHaveBeenCalledTimes(1);
});

test("a re-read that fails, or answers for someone else, clears nothing", async () => {
  render(<AuthProvider><Proof /></AuthProvider>);
  await screen.findByText("Robin signed in");
  resetMessageViews.mockClear();
  api.get.mockRejectedValueOnce(Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" }));
  await act(async () => { expect(await auth.refreshMe()).toBeNull(); });
  api.get.mockResolvedValueOnce({ data: { ...rider, id: "someone-else" } });
  await act(async () => { expect(await auth.refreshMe()).toBeNull(); });
  expect(resetMessageViews).not.toHaveBeenCalled();
});
