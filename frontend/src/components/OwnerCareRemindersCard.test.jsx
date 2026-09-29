// FD-2026-09-28-38 item 4: the owner sees providers' care schedules and can mute one.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import OwnerCareRemindersCard from "./OwnerCareRemindersCard";

test("lists the schedule and mutes it", async () => {
  api.get.mockResolvedValue({ data: { schedules: [{ id: "pcs_1", horse_name: "Bella", label: "farrier visit", provider_name: "Fay Farrier", next_due_date: "2026-10-13", muted_by_owner: false }] } });
  api.post.mockResolvedValue({ data: { ok: true } });
  render(<OwnerCareRemindersCard />);
  const row = await screen.findByTestId("owner-care-reminder-pcs_1");
  expect(row).toHaveTextContent("Bella · farrier visit");
  expect(row).toHaveTextContent("Fay Farrier · due 2026-10-13");
  await userEvent.click(screen.getByTestId("owner-care-reminder-toggle-pcs_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/me/care-reminders/pcs_1/mute"));
});

test("renders nothing with no schedules", async () => {
  api.get.mockResolvedValue({ data: { schedules: [] } });
  const { container } = render(<OwnerCareRemindersCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector("[data-testid=owner-care-reminders-card]")).toBeNull();
});
