import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
