// G1 A11: the card asks once, calls logout-all, then signs this device out.
// FF-39-R009: it lists the signed-in devices, reports one lost after a plain warning, and says of each lost device
// whether it has confirmed clearing what the app kept on it.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({
  api: { post: jest.fn(), get: jest.fn() },
  tokens: { getRefresh: () => "refresh-here" },
  fmtDateTime: (value) => `[${value}]`,
}));
jest.mock("../lib/deviceClear", () => ({ tokenHint: jest.fn(), askForCodeAtNextSignIn: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { askForCodeAtNextSignIn, tokenHint } from "../lib/deviceClear";
import { useAuth } from "../context/AuthContext";
import { toast } from "sonner";
import SessionsCard from "./SessionsCard";

const DEVICES = [
  { id: "s-here", label: "Chrome on Mac", active_at: "2026-12-24T04:00:00Z", hint: "aaaa" },
  { id: "s-phone", label: "Safari on iPhone", active_at: "2026-12-23T18:00:00Z", hint: "bbbb" },
  { id: "s-tablet", label: "Safari on iPad", active_at: "2026-12-20T09:00:00Z", hint: "cccc", signed_in: false },
];
const listing = (clearing = []) => api.get.mockResolvedValue({ data: { devices: DEVICES, clearing } });

beforeEach(() => {
  tokenHint.mockResolvedValue("aaaa0123456789");
  listing();
});

test("confirms, calls logout-all, then logs this device out", async () => {
  const logout = jest.fn().mockResolvedValue(undefined);
  useAuth.mockReturnValue({ logout });
  api.post.mockResolvedValue({ data: { ok: true } });
  render(<SessionsCard />);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("sessions-sign-out-everywhere"));
  fireEvent.click(screen.getByTestId("sessions-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/logout-all"));
  await waitFor(() => expect(logout).toHaveBeenCalled());
});

test("cancel backs out without a request", () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  render(<SessionsCard />);
  fireEvent.click(screen.getByTestId("sessions-sign-out-everywhere"));
  fireEvent.click(screen.getByTestId("sessions-cancel"));
  expect(screen.getByTestId("sessions-sign-out-everywhere")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("each signed-in device is listed, this one marked, and only the others can be reported lost", async () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  render(<SessionsCard />);
  const here = await screen.findByTestId("sessions-device-s-here");
  expect(here).toHaveTextContent("Chrome on Mac (this device)");
  expect(here).toHaveTextContent("Active [2026-12-24T04:00:00Z]");
  expect(screen.queryByTestId("sessions-lost-s-here")).not.toBeInTheDocument();
  expect(screen.getByTestId("sessions-device-s-phone")).toHaveTextContent("Safari on iPhone");
  expect(screen.getByTestId("sessions-lost-s-phone")).toHaveTextContent("Report Lost");
});

test("Report Lost warns first, then reports with this device's token and signs this device out", async () => {
  const logout = jest.fn().mockResolvedValue(undefined);
  useAuth.mockReturnValue({ logout });
  api.post.mockResolvedValue({ data: { ok: true, clearing: { id: "c1", label: "Safari on iPhone", state: "pending" } } });
  render(<SessionsCard />);
  fireEvent.click(await screen.findByTestId("sessions-lost-s-phone"));
  const warning = screen.getByTestId("sessions-lost-warning");
  expect(warning).toHaveTextContent("You are signed out on every device, this one included");
  expect(warning).toHaveTextContent("Anything on it still waiting to send is lost.");
  expect(warning).toHaveTextContent("Until then, a copy may remain on it.");
  expect(warning).not.toHaveTextContent(/erase/i);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("sessions-lost-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/devices/s-phone/lost", { refresh_token: "refresh-here" }));
  await waitFor(() => expect(logout).toHaveBeenCalled());
  expect(toast.success).toHaveBeenCalledWith("Signed out on every device. Safari on iPhone is asked to clear when it next connects; until then, a copy may remain on it.");
});

test("cancelling the warning reports nothing", async () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  render(<SessionsCard />);
  fireEvent.click(await screen.findByTestId("sessions-lost-s-phone"));
  fireEvent.click(screen.getByTestId("sessions-lost-cancel"));
  expect(screen.queryByTestId("sessions-lost-warning")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused report keeps the person signed in and says why", async () => {
  const logout = jest.fn();
  useAuth.mockReturnValue({ logout });
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: "That device isn't on your list any more." } } });
  render(<SessionsCard />);
  fireEvent.click(await screen.findByTestId("sessions-lost-s-phone"));
  fireEvent.click(screen.getByTestId("sessions-lost-confirm"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("That device isn't on your list any more."));
  expect(logout).not.toHaveBeenCalled();
  // The list is read again, so it shows the devices as they are now.
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByTestId("sessions-lost-warning")).not.toBeInTheDocument();
});

test("a device signed out with the others is shown so, and can still be reported lost", async () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  render(<SessionsCard />);
  const tablet = await screen.findByTestId("sessions-device-s-tablet");
  expect(tablet).toHaveTextContent("Signed out. Last active [2026-12-20T09:00:00Z]");
  expect(screen.getByTestId("sessions-lost-s-tablet")).toHaveTextContent("Report Lost");
});

test("a lost device reads waiting until it confirms clearing, and cleared once it has", async () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  listing([
    { id: "c1", label: "Safari on iPhone", state: "pending", requested_at: "r1", cleared_at: null },
    { id: "c2", label: "Firefox on Linux", state: "cleared", requested_at: "r2", cleared_at: "d2" },
  ]);
  render(<SessionsCard />);
  const waiting = await screen.findByTestId("sessions-clearing-c1");
  expect(waiting).toHaveAttribute("data-state", "pending");
  expect(waiting).toHaveTextContent("Safari on iPhone");
  expect(waiting).toHaveTextContent("Reported lost [r1]. Not cleared yet: until it next connects, a copy of what EquineSync kept on it may remain.");
  const cleared = screen.getByTestId("sessions-clearing-c2");
  expect(cleared).toHaveAttribute("data-state", "cleared");
  expect(cleared).toHaveTextContent("Cleared [d2]: the device confirmed it.");
  expect(screen.getByTestId("sessions-clearing")).not.toHaveTextContent(/erase/i);
});

test("a device list that couldn't be read says so, and sign out everywhere still works", async () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  api.get.mockRejectedValue(new Error("Network Error"));
  render(<SessionsCard />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Your devices couldn't be listed. Reload the page to try again.");
  expect(screen.getByTestId("sessions-sign-out-everywhere")).toBeInTheDocument();
});

test("without a way to tell which row is this device, none is marked and the server refuses this one", async () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  tokenHint.mockResolvedValue(null);
  render(<SessionsCard />);
  expect(await screen.findByTestId("sessions-lost-s-here")).toBeInTheDocument();
  expect(screen.getByTestId("sessions-device-s-here")).not.toHaveTextContent("this device");
});

const notRecent = () => api.post.mockRejectedValue({ response: {
  status: 403, data: { detail: "Sign in again to report a device lost." },
  headers: { "x-refusal-code": "recent_sign_in_required" } } });

test("a report refused for an older sign-in asks the person to sign in again, and reports nothing", async () => {
  const logout = jest.fn();
  useAuth.mockReturnValue({ logout });
  notRecent();
  render(<SessionsCard />);
  fireEvent.click(await screen.findByTestId("sessions-lost-s-phone"));
  fireEvent.click(screen.getByTestId("sessions-lost-confirm"));
  const again = await screen.findByTestId("sessions-lost-sign-in-again");
  expect(again).toHaveTextContent("Sign in again to report a device lost.");
  expect(screen.getByRole("button", { name: "Sign In Again" })).toBeEnabled();
  // The refusal is said where the person pressed, not in a toast, and nobody is signed out.
  expect(toast.error).not.toHaveBeenCalled();
  expect(logout).not.toHaveBeenCalled();
  expect(screen.queryByTestId("sessions-lost-confirm")).not.toBeInTheDocument();
});

test("Sign In Again asks for the second factor at the next sign-in, then signs this device out", async () => {
  const logout = jest.fn().mockResolvedValue(undefined);
  useAuth.mockReturnValue({ logout });
  notRecent();
  render(<SessionsCard />);
  fireEvent.click(await screen.findByTestId("sessions-lost-s-phone"));
  fireEvent.click(screen.getByTestId("sessions-lost-confirm"));
  fireEvent.click(await screen.findByRole("button", { name: "Sign In Again" }));
  await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  expect(askForCodeAtNextSignIn).toHaveBeenCalledTimes(1);
  expect(askForCodeAtNextSignIn.mock.invocationCallOrder[0]).toBeLessThan(logout.mock.invocationCallOrder[0]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("cancelling after the sign-in request closes it, and a new report starts with the warning", async () => {
  useAuth.mockReturnValue({ logout: jest.fn() });
  notRecent();
  render(<SessionsCard />);
  fireEvent.click(await screen.findByTestId("sessions-lost-s-phone"));
  fireEvent.click(screen.getByTestId("sessions-lost-confirm"));
  await screen.findByTestId("sessions-lost-sign-in-again");
  fireEvent.click(screen.getByTestId("sessions-lost-cancel"));
  expect(screen.queryByTestId("sessions-lost-warning")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("sessions-lost-s-phone"));
  expect(screen.getByTestId("sessions-lost-confirm")).toBeInTheDocument();
  expect(screen.queryByTestId("sessions-lost-sign-in-again")).not.toBeInTheDocument();
});
