import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import ConnectionBanner from "./ConnectionBanner";
import { subscribe } from "../lib/writeQueue";
import { isNativeShell } from "../lib/nativeShell";
import { SAVE_OUTCOME_EVENT } from "../lib/saveOutcome";
jest.mock("../lib/writeQueue", () => ({ subscribe: jest.fn() }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: jest.fn(() => false) }));

const setOnline = (value) => Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => value });
afterEach(() => setOnline(true));

test("nothing shows while the browser reports a connection", () => {
  subscribe.mockImplementation((fn) => { fn([]); return () => {}; });
  render(<ConnectionBanner />);
  expect(screen.queryByTestId("connection-banner")).not.toBeInTheDocument();
});

test("offline, it says what works and counts the work waiting on this device", () => {
  subscribe.mockImplementation((fn) => { fn([{ state: "queued" }, { state: "syncing" }, { state: "failed" }, { state: "synced" }]); return () => {}; });
  render(<ConnectionBanner />);
  act(() => { setOnline(false); window.dispatchEvent(new Event("offline")); });
  const banner = screen.getByTestId("connection-banner");
  expect(screen.getByRole("status")).toContainElement(banner);
  expect(banner).toHaveTextContent("You are offline");
  expect(banner).toHaveTextContent("(2 waiting to sync)");
  expect(banner).toHaveTextContent("reloading or opening another page needs a connection");
  // Colour rule: warning text is clay. On the amber/10 tint over the AppShell's bg-equine-black (#F7F5FA)
  // clay reads 4.52:1 and amber 2.66:1 (measured 9 Nov). The margin is thin: recheck before raising the tint.
  expect(banner).toHaveClass("text-equine-clay");
  expect(banner).not.toHaveClass("text-equine-amber");
  act(() => { setOnline(true); window.dispatchEvent(new Event("online")); });
  expect(screen.queryByTestId("connection-banner")).not.toBeInTheDocument();
});

test("the native shell is not told that reloading needs a connection", () => {
  isNativeShell.mockReturnValue(true);
  subscribe.mockImplementation((fn) => { fn([]); return () => {}; });
  render(<ConnectionBanner />);
  act(() => { setOnline(false); window.dispatchEvent(new Event("offline")); });
  expect(screen.getByTestId("connection-banner")).toHaveTextContent("You are offline");
  expect(screen.getByTestId("connection-banner")).not.toHaveTextContent("reloading");
});

// FF-39-R004: what waits and what doesn't, and what became of a press made without a connection.
const offline = () => act(() => { setOnline(false); window.dispatchEvent(new Event("offline")); });
const reconnect = () => act(() => { setOnline(true); window.dispatchEvent(new Event("online")); });
const outcome = (detail) => act(() => { window.dispatchEvent(new CustomEvent(SAVE_OUTCOME_EVENT, { detail })); });

test("offline, it names the work that waits and says anything else needs a connection", () => {
  subscribe.mockImplementation((fn) => { fn([]); return () => {}; });
  render(<ConnectionBanner />);
  offline();
  const banner = screen.getByTestId("connection-banner");
  expect(banner).toHaveTextContent(/task completions and skips/i);
  expect(banner).toHaveTextContent("daily checks and incident reports you save here wait on this device");
  expect(banner).toHaveTextContent("Anything else needs a connection.");
  expect(banner).not.toHaveTextContent("Field work");
  expect(screen.queryByTestId("connection-last-press")).not.toBeInTheDocument();
});

test("a press made offline is said to be not sent, and once connected again to need pressing again until dismissed", () => {
  subscribe.mockImplementation((fn) => { fn([]); return () => {}; });
  render(<ConnectionBanner />);
  offline(); outcome("unsent");
  expect(screen.getByTestId("connection-last-press")).toHaveTextContent("needs a connection, so it was not sent");
  expect(screen.queryByTestId("connection-last-press-dismiss")).not.toBeInTheDocument();
  reconnect();
  expect(screen.getByTestId("connection-banner")).not.toHaveTextContent("You are offline");
  expect(screen.getByTestId("connection-last-press")).toHaveTextContent("You are connected again. The last thing you pressed while offline was not sent");
  expect(screen.getByTestId("connection-banner")).toHaveClass("text-equine-clay");
  fireEvent.click(screen.getByTestId("connection-last-press-dismiss"));
  expect(screen.queryByTestId("connection-banner")).not.toBeInTheDocument();
});

test("a press whose answer was lost when the connection dropped is never said to be not sent", () => {
  subscribe.mockImplementation((fn) => { fn([]); return () => {}; });
  render(<ConnectionBanner />);
  offline(); outcome("unconfirmed");
  const notice = screen.getByTestId("connection-last-press");
  expect(notice).toHaveTextContent("It may have been saved: check before you press it again.");
  expect(notice).not.toHaveTextContent("not sent");
  reconnect();
  expect(screen.getByTestId("connection-last-press")).toHaveTextContent("was not confirmed before the connection dropped");
});

test("a later press the server answers takes the notice away", () => {
  subscribe.mockImplementation((fn) => { fn([]); return () => {}; });
  render(<ConnectionBanner />);
  offline(); outcome("unsent"); reconnect();
  expect(screen.getByTestId("connection-last-press")).toBeInTheDocument();
  outcome("answered");
  expect(screen.queryByTestId("connection-banner")).not.toBeInTheDocument();
});
