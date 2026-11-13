import React from "react";
import { act, render, screen } from "@testing-library/react";
import { inviteLimitWords, localTime, sendAgainNote, useRecheckAt, waitSeconds } from "./sendAgainAfter";

// A fixed "now", passed in: these never read the real clock.
const now = new Date(2026, 10, 13, 9, 0, 0);
const words = "You've sent 50 invitation emails in the last 24 hours. You can send more later.";
const refused = (detail, headers = {}, status = 429) => ({ response: { status, data: { detail }, headers } });

test("the wait comes from Retry-After, else from the body", () => {
  expect(waitSeconds(refused({ message: words, retry_after_seconds: 60 }, { "retry-after": "120" }))).toBe(120);
  expect(waitSeconds(refused({ message: words, retry_after_seconds: 60 }))).toBe(60);
  expect(waitSeconds(refused({ message: words }))).toBeNull();
});

test("a refused invitation mail names the time sending can start again, in the person's own zone", () => {
  const out = inviteLimitWords(refused({ code: "invitation_mail_limit", message: words }, { "retry-after": "5400" }), now);
  expect(out).toBe(`You've sent 50 invitation emails in the last 24 hours. You can send more after ${localTime(new Date(2026, 10, 13, 10, 30), now)}.`);
  expect(out).not.toMatch(/later\.$/);
});

test("a wait into tomorrow names the day too", () => {
  const out = inviteLimitWords(refused({ message: words, retry_after_seconds: 20 * 3600 }), now);
  expect(out).toContain(new Date(2026, 10, 14).toLocaleDateString([], { weekday: "short" }));
});

test("without a wait the server's words stand; anything else is not ours to word", () => {
  expect(inviteLimitWords(refused({ message: words }), now)).toBe(words);
  expect(inviteLimitWords(refused({ message: "Too many requests." }, { "retry-after": "5" }), now)).toBeNull();
  expect(inviteLimitWords(refused({ message: words }, {}, 409), now)).toBeNull();
  expect(inviteLimitWords(new Error("offline"), now)).toBeNull();
});

test("a row's note shows only while its time is still ahead", () => {
  expect(sendAgainNote(null, now)).toBeNull();
  expect(sendAgainNote("not a time", now)).toBeNull();
  expect(sendAgainNote(new Date(2026, 10, 13, 8, 0).toISOString(), now)).toBeNull();
  expect(sendAgainNote(new Date(2026, 10, 13, 11, 15).toISOString(), now))
    .toBe(`You can send again after ${localTime(new Date(2026, 10, 13, 11, 15), now)}.`);
});

function Row({ at }) {
  useRecheckAt([at]);
  return <span data-testid="note">{sendAgainNote(at) || "can send"}</span>;
}

test("a held row opens on its own when its time comes, with no reload", () => {
  jest.useFakeTimers();
  try {
    jest.setSystemTime(new Date(2026, 10, 13, 9, 0, 0));
    render(<Row at={new Date(2026, 10, 13, 9, 30, 0).toISOString()} />);
    expect(screen.getByTestId("note")).toHaveTextContent(/^You can send again after/);
    act(() => { jest.advanceTimersByTime(29 * 60 * 1000); });
    expect(screen.getByTestId("note")).toHaveTextContent(/^You can send again after/);
    act(() => { jest.advanceTimersByTime(60 * 1000 + 250); });
    expect(screen.getByTestId("note")).toHaveTextContent("can send");
  } finally {
    jest.useRealTimers();
  }
});
