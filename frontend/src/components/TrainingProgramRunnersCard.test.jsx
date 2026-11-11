// Founder C47: barn management records who runs a training program (who may message a rider under 18).
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import TrainingProgramRunnersCard from "./TrainingProgramRunnersCard";

const people = [
  { user_id: "owner", name: "Olive Owner", role: "barn_owner", on: false, version: 0, has_active_program: false, can_change: true },
  { user_id: "mgr", name: "Max Manager", role: "barn_manager", on: true, version: 2, has_active_program: true, can_change: false },
];
beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue({ data: { people } }); api.put.mockResolvedValue({ data: { on: true } }); });

test("lists owners and managers and turns the setting on with the version seen", async () => {
  render(<TrainingProgramRunnersCard />);
  const toggle = await screen.findByTestId("training-program-runner-toggle-owner");
  expect(screen.getByTestId("training-program-runner-mgr")).toHaveTextContent("Max Manager · Barn manager · has an active training program");
  fireEvent.click(toggle);
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/staff/training-program-runners/owner", { on: true, version: 0 }));
  expect(toast.success).toHaveBeenCalledWith("Olive Owner can now message riders under 18.");
});

test("a setting this viewer may not change is shown but disabled", async () => {
  render(<TrainingProgramRunnersCard />);
  expect(await screen.findByTestId("training-program-runner-toggle-mgr")).toBeDisabled();
});

test("a refused change says why", async () => {
  api.put.mockRejectedValue({ response: { data: { detail: "This changed since you looked. Refresh and try again." } } });
  render(<TrainingProgramRunnersCard />);
  fireEvent.click(await screen.findByTestId("training-program-runner-toggle-owner"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This changed since you looked. Refresh and try again."));
});

test("nothing renders when the list is not available", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const { container } = render(<TrainingProgramRunnersCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});
