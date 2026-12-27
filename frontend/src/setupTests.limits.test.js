// The limits every screen test shares, set once in setupTests.js. A busy CI runner can take longer than
// Testing Library's default 1 s to draw a screen that is right, so a wait (waitFor, findBy) gives up only after
// 5 s. Jest's own limit for a test sits above that, at 15 s, so a wait that does fail still says what it couldn't
// find instead of "Exceeded timeout".
import { getConfig, waitFor } from "@testing-library/react";

test("a screen wait gives up after 5 s, and a test after 15 s", () => {
  expect(getConfig().asyncUtilTimeout).toBe(5000);
  // Where jest.setTimeout keeps the limit; Jest reads it when this file's tests start.
  expect(globalThis[Symbol.for("TEST_TIMEOUT_SYMBOL")]).toBe(15000);
});

test("a wait uses that limit: it outlasts 4 s and gives up by 6 s", async () => {
  jest.useFakeTimers();   // the waits count fake time, so this test takes no real time
  try {
    let shown = false;
    setTimeout(() => { shown = true; }, 4000);
    await waitFor(() => expect(shown).toBe(true));
    let late = false;
    setTimeout(() => { late = true; }, 6000);
    await expect(waitFor(() => expect(late).toBe(true))).rejects.toThrow();
  } finally {
    jest.useRealTimers();
  }
});
