// FF-03-R008: every second-factor action needs a connection. While the browser reports none, each is turned off and
// the card says why; a press that left with no connection says it wasn't sent (so no code was spent).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import MfaCard from "./MfaCard";

let onLine = true;
beforeAll(() => { Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => onLine }); });
beforeEach(() => { onLine = true; jest.clearAllMocks(); });
const goOffline = () => { onLine = false; act(() => { window.dispatchEvent(new Event("offline")); }); };
const goOnline = () => { onLine = true; act(() => { window.dispatchEvent(new Event("online")); }); };
const note = () => screen.queryByTestId("mfa-online-required");

test("turning on is turned off with the reason while offline, and back on when the connection returns", async () => {
  api.get.mockResolvedValue({ data: { enabled: false, recovery_codes_left: 0 } });
  render(<MfaCard />);
  expect(await screen.findByTestId("mfa-enrol")).toBeEnabled();
  expect(note()).not.toBeInTheDocument();
  goOffline();
  expect(screen.getByTestId("mfa-enrol")).toBeDisabled();
  expect(note()).toHaveTextContent("Online required");
  expect(note()).toHaveTextContent("This needs a connection. It is turned off until you are connected.");
  goOnline();
  expect(screen.getByTestId("mfa-enrol")).toBeEnabled();
  expect(note()).not.toBeInTheDocument();
});

test("replacing and turning off are turned off while offline, and so is the confirm", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 8 } });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-disable"));
  fireEvent.change(screen.getByTestId("mfa-disable-code"), { target: { value: "123456" } });
  expect(screen.getByTestId("mfa-disable-confirm")).toBeEnabled();
  goOffline();
  expect(screen.getByTestId("mfa-disable-confirm")).toBeDisabled();
  expect(note()).toBeInTheDocument();
  fireEvent.click(screen.getByText("Keep It On"));
  expect(screen.getByTestId("mfa-replace")).toBeDisabled();
  expect(screen.getByTestId("mfa-disable")).toBeDisabled();
});

test("a code that left with no connection says it wasn't sent", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 8 } });
  api.post.mockRejectedValue({ config: { _leftOffline: true } });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-disable"));
  fireEvent.change(screen.getByTestId("mfa-disable-code"), { target: { value: "aaaa-bbbb-cccc" } });
  fireEvent.click(screen.getByTestId("mfa-disable-confirm"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "This needs a connection, so it was not sent. Press it again once you are connected."));
});

test("a code whose answer was lost online keeps the warning that a recovery code may have been used", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 8 } });
  api.post.mockRejectedValue({ config: { _leftOffline: false } });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-disable"));
  fireEvent.change(screen.getByTestId("mfa-disable-code"), { target: { value: "aaaa-bbbb-cccc" } });
  fireEvent.click(screen.getByTestId("mfa-disable-confirm"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/may already have been used/)));
});
