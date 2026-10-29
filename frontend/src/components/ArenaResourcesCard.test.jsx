// FF-19-R002: each arena's mode and limit, the zone, and arenas with no record.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
import { api } from "../lib/api";
import ArenaResourcesCard from "./ArenaResourcesCard";

const board = {
  resources: [{ name: "Indoor", booking_mode: "shared_arena", capacity_limit: 4 }, { name: "Jump", booking_mode: "exclusive", capacity_limit: null }],
  unconfigured_arenas: ["Round pen"], timezone: "America/New_York", timezone_configured: false,
};

test("renders nothing without the arena_resources payload", () => {
  const { container } = render(<ArenaResourcesCard board={{ blocks: [] }} canManage />);
  expect(container).toBeEmptyDOMElement();
});

test("shows each arena's mode and limit, the zone, and the unconfigured arenas", () => {
  render(<ArenaResourcesCard board={board} canManage={false} />);
  expect(screen.getByTestId("arena-resource-Indoor")).toHaveTextContent("Shared");
  expect(screen.getByTestId("arena-resource-Indoor")).toHaveTextContent("Up to 4 at once");
  expect(screen.getByTestId("arena-resource-Jump")).toHaveTextContent("No limit set");
  expect(screen.getByTestId("arena-timezone")).toHaveTextContent("America/New_York (barn timezone not set");
  expect(screen.getByTestId("arena-unconfigured")).toHaveTextContent("Round pen");
  expect(screen.queryByTestId("arena-resource-form")).toBeNull();
});

test("a retried save reuses its request id and a refusal is shown", async () => {
  const onSaved = jest.fn();
  api.post.mockRejectedValueOnce({}).mockRejectedValueOnce({ response: { status: 409, data: { detail: { message: "An arena with that name already exists." } } } });
  render(<ArenaResourcesCard board={board} canManage onSaved={onSaved} />);
  fireEvent.change(screen.getByLabelText("Arena"), { target: { value: "Indoor" } });
  fireEvent.click(screen.getByText("Save arena"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByText("Save arena"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
  expect(await screen.findByRole("alert")).toHaveTextContent("already exists");
  expect(onSaved).not.toHaveBeenCalled();
});
