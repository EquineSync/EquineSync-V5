// FF-03-R008: the words for an action that needs a connection, and which failed press they replace the page's own for.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { NOT_SENT_OFFLINE, ONLINE_REQUIRED, ONLINE_REQUIRED_LABEL, offlineAware, sentOffline, useOnline } from "./onlineRequired";

let onLine = true;
beforeAll(() => { Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => onLine }); });
afterEach(() => { onLine = true; });

test("the words are exactly as approved", () => {
  expect(ONLINE_REQUIRED_LABEL).toBe("Online required");
  expect(ONLINE_REQUIRED).toBe("This needs a connection. It is turned off until you are connected.");
  expect(NOT_SENT_OFFLINE).toBe("This needs a connection, so it was not sent. Press it again once you are connected.");
});

test("only a press that left with no connection and got no answer was never sent", () => {
  expect(sentOffline({ config: { _leftOffline: true } })).toBe(true);
  expect(sentOffline({ config: { _leftOffline: false } })).toBe(false);          // left online: it may have arrived
  expect(sentOffline({ config: { _leftOffline: true }, response: { status: 500 } })).toBe(false);   // answered
  expect(sentOffline({ config: { _leftOffline: true }, code: "ERR_CANCELED" })).toBe(false);        // the page cancelled it
  expect(sentOffline(new Error("Network Error"))).toBe(false);
  expect(sentOffline(null)).toBe(false);
});

test("a press never sent says so, and any other failure keeps the page's words", () => {
  expect(offlineAware({ config: { _leftOffline: true } }, "Could not start")).toBe(NOT_SENT_OFFLINE);
  expect(offlineAware({ config: { _leftOffline: false } }, "Could not start")).toBe("Could not start");
});

function Probe() { return <span data-testid="probe">{useOnline() ? "online" : "offline"}</span>; }

test("the connection is read as the page opens and kept current", () => {
  onLine = false;
  render(<Probe />);
  expect(screen.getByTestId("probe")).toHaveTextContent("offline");
  onLine = true;
  act(() => { window.dispatchEvent(new Event("online")); });
  expect(screen.getByTestId("probe")).toHaveTextContent("online");
  onLine = false;
  act(() => { window.dispatchEvent(new Event("offline")); });
  expect(screen.getByTestId("probe")).toHaveTextContent("offline");
});
