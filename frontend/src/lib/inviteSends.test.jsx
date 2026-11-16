import React, { useEffect } from "react";
import { render, act } from "@testing-library/react";
import { lastSendStatus, sendFailed, useReloadAfterSend, SETTLE_MS, LATE_MS } from "./inviteSends";

test("the last send's status, and only a real failure counts as failed", () => {
  expect(lastSendStatus({ sends: [{ status: "error" }, { status: "saved" }] })).toBe("saved");
  expect(lastSendStatus({})).toBe(null);
  expect(sendFailed({ sends: [{ status: "saved" }, { status: "failed" }] })).toBe(true);
  expect(sendFailed({ sends: [{ status: "saved" }] })).toBe(false);
});

test("the list is read again at SETTLE_MS and at LATE_MS after the last send, and never after the page is left", () => {
  jest.useFakeTimers();
  const load = jest.fn();
  let trigger;
  function Probe() { const reload = useReloadAfterSend(load); useEffect(() => { trigger = reload; }); return null; }
  const { unmount } = render(<Probe />);
  act(() => { trigger(); trigger(); });
  act(() => { jest.advanceTimersByTime(SETTLE_MS - 1); });
  expect(load).not.toHaveBeenCalled();
  act(() => { jest.advanceTimersByTime(1); });
  expect(load).toHaveBeenCalledTimes(1);
  act(() => { jest.advanceTimersByTime(LATE_MS - SETTLE_MS - 1); });
  expect(load).toHaveBeenCalledTimes(1);
  act(() => { jest.advanceTimersByTime(1); });
  expect(load).toHaveBeenCalledTimes(2);            // a send still queued at the first read settles by the second
  act(() => { trigger(); });
  unmount();
  act(() => { jest.advanceTimersByTime(LATE_MS); });
  expect(load).toHaveBeenCalledTimes(2);
  jest.useRealTimers();
});
