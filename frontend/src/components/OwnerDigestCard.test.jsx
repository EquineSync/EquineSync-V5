import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import OwnerDigestCard from "./OwnerDigestCard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), message: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
let mockUser = { id: "u", role: "horse_owner", minor_status: "adult" };

const press = async (answer) => {
  api.post.mockImplementation((url) => Promise.resolve({ data: url.endsWith("send-me") ? answer : { empty: false, payload: { sections: [], weeks: [] } } }));
  render(<OwnerDigestCard />);
  const button = await screen.findByTestId("digest-send-me-btn");
  await waitFor(() => expect(button).not.toBeDisabled());   // off while the previews load
  fireEvent.click(button);
};

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockResolvedValue({ data: { digest_enabled: true } });
});

test("a held send doesn't say it's queued: nothing is on its way", async () => {
  await press({ sent: false, reason: "held_guardian_undeliverable" });
  await waitFor(() => expect(toast.message).toHaveBeenCalledWith("This can't be sent right now."));
  expect(toast.message).not.toHaveBeenCalledWith("Queued.");
});

test.each([["minor_13_to_17", "Paused on this account. This doesn't change what a guardian receives."], ["adult", "Digest & recap paused."]])(
  "pausing as a %s account says what it did", async (minor_status, words) => {
    mockUser = { id: "u", role: "horse_owner", minor_status };
    api.post.mockResolvedValue({ data: { empty: false, payload: { sections: [] } } });
    api.put.mockResolvedValue({ data: {} });
    render(<OwnerDigestCard />);
    const toggle = await screen.findByTestId("digest-enabled-toggle");
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    fireEvent.click(toggle);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(words));
  });

test("a sent one still says so", async () => {
  await press({ sent: true });
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
});

// G-179: the count counts the owner updates, so the card lists them, in the email's words (_owner_update_line).
const preview = (payload) => {
  api.post.mockImplementation((url) => Promise.resolve({ data: url.endsWith("send-me") ? {} : { empty: false, payload } }));
  render(<OwnerDigestCard />);
  return screen.findByTestId("digest-owner-updates");
};

test("an owner update is listed under Owner Updates in the email's words, and the count matches what's listed", async () => {
  const list = await preview({
    sections: [{ horse_id: "h1", horse_name: "Bella", lines: ["Turned out this morning."] }],
    owner_updates: [
      { owner_update_id: "u1", horse_name: "Bella", published_at: "2026-12-27T09:00:00+00:00", corrected: false },
      { owner_update_id: "u2", horse_name: "Comet", published_at: "2026-12-26T14:00:00Z", corrected: true },
    ],
    updates_count: 3,
  });
  expect(within(list).getByText("Owner Updates")).toBeInTheDocument();
  expect(within(list).getByText("New update about Bella · Dec 27")).toBeInTheDocument();
  expect(within(list).getByText("Updated: Comet · Dec 26")).toBeInTheDocument();
  const body = screen.getByTestId("digest-preview-body");
  expect(body).toHaveTextContent("Preview · 3 updates");
  expect(body.querySelectorAll("p")).toHaveLength(3);   // one care line and two owner updates: what the count counts
});

test("an updates-only digest (no care lines) lists its update instead of a count with nothing under it", async () => {
  const list = await preview({ sections: [], owner_updates: [{ owner_update_id: "u1", horse_name: "Bella" }], updates_count: 1 });
  expect(screen.getByTestId("digest-preview-body")).toHaveTextContent("Preview · 1 update");
  expect(list.querySelectorAll("p")).toHaveLength(1);
});

test("with no name it says your horse, and with no publish time it has no date part", async () => {
  const list = await preview({ sections: [], owner_updates: [
    { owner_update_id: "u1", horse_name: null, corrected: false },
    { owner_update_id: "u2", corrected: true, published_at: "" },
  ], updates_count: 2 });
  expect(within(list).getByText("New update about your horse")).toBeInTheDocument();
  expect(within(list).getByText("Updated: your horse")).toBeInTheDocument();
  expect(list).not.toHaveTextContent("·");
});

test("the date is the UTC day, as the email prints it, for a reader in a zone ahead of UTC", async () => {
  // Jest can't change TZ per file, so the device's local day is moved 13 hours ahead (as in Auckland in summer).
  const ahead = (name) => function local() { return new Date(this.getTime() + 13 * 3600 * 1000)[name](); };
  const realLocale = Date.prototype.toLocaleDateString;
  const spies = [
    jest.spyOn(Date.prototype, "getDate").mockImplementation(ahead("getUTCDate")),
    jest.spyOn(Date.prototype, "getMonth").mockImplementation(ahead("getUTCMonth")),
    jest.spyOn(Date.prototype, "toLocaleDateString").mockImplementation(function local(locale, options) {
      return realLocale.call(this, locale, { timeZone: "Pacific/Auckland", ...options });
    }),
  ];
  try {
    const list = await preview({ sections: [], owner_updates: [
      { owner_update_id: "u1", horse_name: "Bella", published_at: "2026-12-27T23:30:00+00:00" },
      { owner_update_id: "u2", horse_name: "Comet", published_at: "2026-12-31T23:59:00" },   // no zone: UTC, as the server reads it
    ], updates_count: 2 });
    expect(within(list).getByText("New update about Bella · Dec 27")).toBeInTheDocument();
    expect(within(list).getByText("New update about Comet · Dec 31")).toBeInTheDocument();
  } finally {
    spies.forEach((spy) => spy.mockRestore());
  }
});

test("a digest with no owner updates draws no Owner Updates list", async () => {
  api.post.mockResolvedValue({ data: { empty: false, payload: { sections: [{ horse_id: "h1", horse_name: "Bella", lines: ["Fed."] }], updates_count: 1 } } });
  render(<OwnerDigestCard />);
  expect(await screen.findByText("Fed.")).toBeInTheDocument();
  expect(screen.queryByTestId("digest-owner-updates")).toBeNull();
});
