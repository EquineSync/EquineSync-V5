// G1 WS-E: the barn clock card reads and writes the barn settings.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
import { api } from "../lib/api";
import QuietHoursCard from "./QuietHoursCard";

test("enables quiet hours and saves the barn's time zone and window", async () => {
  api.get.mockResolvedValue({ data: { id: "b1", name: "Barn", timezone: "America/Chicago", quiet_hours_enabled: false, quiet_hours_start: "21:00", quiet_hours_end: "06:30" } });
  api.put.mockResolvedValue({ data: { id: "b1", timezone: "America/Denver", quiet_hours_enabled: true, quiet_hours_start: "21:00", quiet_hours_end: "06:30" } });
  render(<QuietHoursCard />);
  expect(await screen.findByTestId("barn-timezone")).toHaveValue("America/Chicago");
  expect(screen.queryByTestId("quiet-hours-start")).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("barn-timezone"), { target: { value: "America/Denver" } });
  fireEvent.click(screen.getByTestId("quiet-hours-enabled"));
  fireEvent.change(await screen.findByTestId("quiet-hours-end"), { target: { value: "07:00" } });
  fireEvent.click(screen.getByTestId("quiet-hours-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/barn", expect.objectContaining({ name: "Barn", timezone: "America/Denver", quiet_hours_enabled: true, quiet_hours_start: "21:00", quiet_hours_end: "07:00" })));
  expect(api.put.mock.calls[0][1]).not.toHaveProperty("id");
});
