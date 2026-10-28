import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
import { api } from "../lib/api";
import MyQuietHoursCard from "./MyQuietHoursCard";

beforeEach(() => jest.clearAllMocks());

const preview = (extra = {}) => ({ source: "barn", enabled: false, timezone: "UTC", rule: "Times are read in your time zone.", windows: [], ...extra });

async function mount(data) {
  api.get.mockResolvedValue({ data });
  let utils;
  await act(async () => { utils = render(<MyQuietHoursCard />); });
  return utils;
}

test("renders nothing while the server does not offer recipient quiet hours", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  let container;
  await act(async () => { ({ container } = render(<MyQuietHoursCard />)); });
  expect(container).toBeEmptyDOMElement();
});

test("follows the barn by default and says when nothing is held", async () => {
  await mount({ choice: { source: "barn" }, preview: preview() });
  expect(screen.getByLabelText("Follow the barn's quiet hours")).toBeChecked();
  expect(screen.getByText(/notification emails go as they happen/)).toBeInTheDocument();
  expect(screen.getByText("Times are read in your time zone.")).toBeInTheDocument();
});

test("saving my own window sends my time zone and shows the coming windows with DST notes", async () => {
  await mount({ choice: { source: "barn" }, preview: preview() });
  fireEvent.click(screen.getByLabelText("Use my own"));
  fireEvent.change(screen.getByLabelText("My time zone"), { target: { value: "Europe/London" } });
  fireEvent.click(screen.getByLabelText("Hold notification emails during my quiet hours"));
  fireEvent.change(screen.getByLabelText("Quiet from"), { target: { value: "22:00" } });
  fireEvent.change(screen.getByLabelText("Until"), { target: { value: "06:00" } });
  api.put.mockResolvedValue({ data: { choice: { source: "own", enabled: true, start: "22:00", end: "06:00", timezone: "Europe/London" },
    preview: preview({ source: "own", enabled: true, timezone: "Europe/London", windows: [
      { starts_at: "a", ends_at: "b", starts_local: "Sat 27 Mar 22:00", ends_local: "Sun 28 Mar 06:00", adjusted: [] },
      { starts_at: "c", ends_at: "d", starts_local: "Sun 28 Mar 22:00", ends_local: "Mon 29 Mar 06:00", adjusted: ["moved_forward_spring"] }] }) } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save my quiet hours" })); });
  expect(api.put).toHaveBeenCalledWith("/notifications/quiet-hours", { source: "own", enabled: true, timezone: "Europe/London", start: "22:00", end: "06:00" });
  const list = screen.getByTestId("my-quiet-hours-preview");
  expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  expect(list).toHaveTextContent("Sun 28 Mar 22:00 to Mon 29 Mar 06:00 (moved forward: clocks spring forward that night)");
  expect(screen.getByText(/Coming quiet hours \(yours, Europe\/London\)/)).toBeInTheDocument();
  expect(screen.queryByTestId("my-quiet-hours-skipped")).not.toBeInTheDocument();
});

test("a refused choice keeps the form and shows the server's reason", async () => {
  await mount({ choice: { source: "own", enabled: true, start: "22:00", end: "06:00", timezone: "UTC" }, preview: preview({ source: "own" }) });
  api.put.mockRejectedValue({ response: { status: 422, data: { detail: "Quiet hours need a start and an end that differ." } } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save my quiet hours" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Quiet hours need a start and an end that differ.");
  expect(screen.getByLabelText("Use my own")).toBeChecked();
});

test("switching back to the barn sends only the source", async () => {
  await mount({ choice: { source: "own", enabled: true, start: "22:00", end: "06:00", timezone: "UTC" }, preview: preview({ source: "own" }) });
  fireEvent.click(screen.getByLabelText("Follow the barn's quiet hours"));
  api.put.mockResolvedValue({ data: { choice: { source: "barn" }, preview: preview() } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save my quiet hours" })); });
  expect(api.put).toHaveBeenCalledWith("/notifications/quiet-hours", { source: "barn" });
});

test("a failure other than not-offered says so instead of hiding", async () => {
  api.get.mockRejectedValue({ response: { status: 500 } });
  await act(async () => { render(<MyQuietHoursCard />); });
  expect(screen.getByRole("alert")).toHaveTextContent("Your quiet hours could not be loaded.");
});

test("a night the spring-forward skip swallows is named", async () => {
  await mount({ choice: { source: "own", enabled: true, start: "02:30", end: "03:15", timezone: "America/New_York" },
    preview: preview({ source: "own", enabled: true, timezone: "America/New_York", skipped_nights: ["Sun 14 Mar"] }) });
  expect(screen.getByTestId("my-quiet-hours-skipped")).toHaveTextContent("No quiet hours on Sun 14 Mar");
});
