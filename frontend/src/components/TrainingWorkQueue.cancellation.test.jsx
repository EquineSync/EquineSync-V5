import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import TrainingWorkQueue from "./TrainingWorkQueue";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

test("a 401 from a closed queue cannot replace the reopened queue's confirmed empty day", async () => {
  const day = "2030-01-09";
  let rejectOldRead;
  const queue = jest.fn()
    .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectOldRead = reject; }))
    .mockResolvedValueOnce({ data: { date: day, open: [], outside_enrollment: [], settled_for_this_day: [], truncated: false } });
  api.get.mockImplementation((url, config) => {
    if (url === "/training-programs") return Promise.resolve({ data: { items: [] } });
    if (url === "/training/loggable-horses") return Promise.resolve({ data: { date: day } });
    if (url === "/training-work/queue") return queue(config.params.date);
    throw new Error("Unexpected route");
  });
  // In a router: beside Training work the queue links to Training Programs (FF-13-R001).
  render(<MemoryRouter><TrainingWorkQueue user={{ id: "trainer", role: "trainer", barn_id: "barn" }}
    requestConfig={{ _expectedUser: "trainer", _expectedBarn: "barn" }} horses={[]} /></MemoryRouter>);

  fireEvent.click(await screen.findByRole("button", { name: "Training work" }));
  await waitFor(() => expect(queue).toHaveBeenCalledWith(day));
  fireEvent.click(screen.getByRole("button", { name: "Close training work" }));
  fireEvent.click(screen.getByRole("button", { name: "Training work" }));
  expect(await screen.findByText("No open work for this day.")).toBeVisible();
  expect(queue).toHaveBeenCalledTimes(2);

  await act(async () => { rejectOldRead({ response: { status: 401 } }); });
  expect(screen.queryByText("No open work for this day.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Close training work" })).toHaveAttribute("aria-expanded", "true");
  expect(screen.queryByRole("link", { name: "Sign in again" })).toBeNull();
});
