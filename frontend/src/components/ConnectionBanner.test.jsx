import React from "react";
import { act, render, screen } from "@testing-library/react";
import ConnectionBanner from "./ConnectionBanner";
import { subscribe } from "../lib/writeQueue";
jest.mock("../lib/writeQueue", () => ({ subscribe: jest.fn() }));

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
  const banner = screen.getByRole("status");
  expect(banner).toHaveTextContent("You are offline");
  expect(banner).toHaveTextContent("(2 waiting to sync)");
  expect(banner).toHaveTextContent("Reloading or opening another page needs a connection");
  act(() => { setOnline(true); window.dispatchEvent(new Event("online")); });
  expect(screen.queryByTestId("connection-banner")).not.toBeInTheDocument();
});
