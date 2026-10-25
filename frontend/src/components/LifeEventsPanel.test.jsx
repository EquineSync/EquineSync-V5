import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import LifeEventsPanel from "./LifeEventsPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => String(v) }));

const fact = (extra = {}) => ({
  id: "hlf_1", event: "retirement", source: "reported", asserted_date: "2024", source_detail: "Owner",
  note: null, recorded_by_name: "Olive", recorded_at: "2026-10-25", supersedes: null, superseded_by: null,
  correction_reason: null, ...extra,
});
const state = (extra = {}) => ({
  horse_id: "h-1", facts: [], can_record: true, events: ["birth", "retirement", "death"],
  effective: { life_status: "unknown", basis_fact_id: null, meaning: "No life events recorded. Nothing is assumed from age or activity." },
  ...extra,
});

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); });

test("hidden where the feature is off or the horse is not this person's", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<LifeEventsPanel horseId="h-1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses/h-1/life-facts"));
  expect(container).toBeEmptyDOMElement();
});

test("says nothing is assumed, records a fact, and retries a lost response with the same id", async () => {
  api.get.mockResolvedValue({ data: state() });
  api.post.mockRejectedValueOnce(new Error("network"))
    .mockResolvedValueOnce({ data: state({ facts: [fact()], effective: { life_status: "retired", basis_fact_id: "hlf_1", meaning: null } }) });
  render(<LifeEventsPanel horseId="h-1" />);
  expect(await screen.findByTestId("life-status")).toHaveTextContent("Nothing is assumed from age or activity");
  fireEvent.change(screen.getByTestId("life-event-date"), { target: { value: "2024" } });
  fireEvent.change(screen.getByTestId("life-event-source"), { target: { value: "Owner" } });
  fireEvent.click(screen.getByTestId("life-event-save"));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByTestId("life-event-save"));
  await screen.findByTestId("life-fact-hlf_1");
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(second.request_id).toBe(first.request_id);
  expect(first).toEqual(expect.objectContaining({ event: "retirement", source: "reported", asserted_date: "2024", source_detail: "Owner" }));
  expect(screen.getByTestId("life-status")).toHaveTextContent("Retired");
});

test("a correction needs a reason and keeps the original visible", async () => {
  api.get.mockResolvedValue({ data: state({ facts: [fact()] }) });
  api.post.mockResolvedValue({ data: state({ facts: [fact({ superseded_by: "hlf_2" }),
    fact({ id: "hlf_2", asserted_date: "2023", supersedes: "hlf_1", correction_reason: "Was 2023" })] }) });
  render(<LifeEventsPanel horseId="h-1" />);
  fireEvent.click(await screen.findByTestId("life-fact-correct-hlf_1"));
  fireEvent.change(screen.getByTestId("life-event-date"), { target: { value: "2023" } });
  expect(screen.getByTestId("life-event-save")).toBeDisabled();
  fireEvent.change(screen.getByTestId("life-event-reason"), { target: { value: "Was 2023" } });
  fireEvent.click(screen.getByTestId("life-event-save"));
  await screen.findByTestId("life-fact-hlf_2");
  expect(api.post.mock.calls[0][0]).toBe("/horses/h-1/life-facts/hlf_1/correct");
  expect(screen.getByTestId("life-fact-hlf_1")).toHaveTextContent("Corrected by a later record");
  expect(screen.queryByTestId("life-fact-correct-hlf_1")).not.toBeInTheDocument();
});

test("another horse starts with a clean form and validation messages are readable", async () => {
  api.get.mockResolvedValue({ data: state() });
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: [{ msg: "Value error, too long" }] } } });
  const { rerender } = render(<LifeEventsPanel horseId="h-1" />);
  fireEvent.change(await screen.findByTestId("life-event-date"), { target: { value: "2024" } });
  fireEvent.change(screen.getByTestId("life-event-source"), { target: { value: "Owner" } });
  fireEvent.click(screen.getByTestId("life-event-save"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Value error, too long");
  rerender(<LifeEventsPanel horseId="h-2" />);
  await waitFor(() => expect(api.get).toHaveBeenLastCalledWith("/horses/h-2/life-facts"));
  expect(await screen.findByTestId("life-event-date")).toHaveValue("");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
