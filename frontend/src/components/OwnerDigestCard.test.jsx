import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import OwnerDigestCard from "./OwnerDigestCard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), message: jest.fn() } }));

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

test("a sent one still says so", async () => {
  await press({ sent: true });
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
});
