// Phone notifications PR 1 (COMMS_FEATURES=phone_notifications): the reader's own choice of what reaches their phone.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import PhoneNotificationsCard from "./PhoneNotificationsCard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), put: jest.fn() } }));

const ROUTE = "/notifications/phone";
const REFUSAL = "Safety, welfare and emergency notices always reach your phone.";
const view = (over = {}) => ({
  same_day: { missed_medication: true, facility_closure: true, visit_moved_later: true, ...over },
  safety: ["incident_escalated", "missed_care", "urgent_help", "urgent_instruction_change", "utility_failure"],
});
const err = (status, detail) => Object.assign(new Error("x"), { response: status ? { status, data: { detail } } : undefined });

beforeEach(() => {
  api.get.mockReset();
  api.put.mockReset();
});

const show = async () => {
  let rendered;
  await act(async () => { rendered = render(<PhoneNotificationsCard />); });
  return rendered;
};

test("a 404 (the switch is off) or an answer that isn't the phone choice shows nothing; the choice shows the card", async () => {
  api.get.mockRejectedValueOnce(err(404)).mockResolvedValueOnce({ data: {} }).mockResolvedValueOnce({ data: view() });
  const off = await show();
  expect(api.get).toHaveBeenCalledWith(ROUTE);
  expect(off.container).toBeEmptyDOMElement();
  off.unmount();
  const odd = await show();
  expect(odd.container).toBeEmptyDOMElement();
  odd.unmount();
  await show();
  expect(screen.queryByTestId("phone-notifications-card")).not.toBeNull();
});

// The lead's review at ea998c12 (fix 1): with the switch off, a failed read must not put an alert on everyone's Settings
// page, so any failed read hides the card, exactly as a 404 does. A failed save still says so.
test.each([
  ["a 500", () => err(500)],
  ["a 503", () => err(503)],
  ["a timeout", () => Object.assign(new Error("timeout of 30000ms exceeded"), { code: "ECONNABORTED" })],
  ["no connection", () => err()],
])("a read that fails with %s shows nothing, with no alert", async (_label, failure) => {
  api.get.mockRejectedValue(failure());
  const { container } = await show();
  expect(container).toBeEmptyDOMElement();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/could not be loaded/)).toBeNull();
});

test("the titles are in Title Case; sentences and the On, Off and Always on labels are not", async () => {
  api.get.mockResolvedValue({ data: view({ facility_closure: false }) });
  await show();
  expect(screen.queryByRole("heading", { name: "Phone Notifications" })).not.toBeNull();
  expect(screen.queryByRole("heading", { name: "Safety, Welfare and Emergency" })).not.toBeNull();
  expect(screen.queryByRole("heading", { name: "Same-Day Changes" })).not.toBeNull();
  expect(screen.getAllByText("Always on").length).toBe(5);
  expect(screen.getAllByText("On").length).toBe(2);
  expect(screen.getAllByText("Off").length).toBe(1);
});

test("each safety event reads Always on in words, with no control", async () => {
  api.get.mockResolvedValue({ data: view() });
  await show();
  const safety = screen.getByTestId("phone-safety-list");
  const rows = within(safety).getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual([
    "An incident is escalatedAlways on",
    "Care is missedAlways on",
    "Someone asks for help urgentlyAlways on",
    "Care instructions change urgentlyAlways on",
    "A utility fails, such as water, power, fire, a gate or fencingAlways on",
  ]);
  expect(within(safety).queryByRole("switch")).toBeNull();
  expect(within(safety).queryByRole("checkbox")).toBeNull();
  expect(within(safety).queryByRole("button")).toBeNull();
});

test("each same-day change has its own switch, labelled and saying On or Off in words", async () => {
  api.get.mockResolvedValue({ data: view({ facility_closure: false }) });
  await show();
  const switches = screen.getAllByRole("switch");
  expect(switches.map((s) => s.getAttribute("aria-label"))).toEqual([
    "Missed medication", "A location closed or quarantined", "A visit moved later today",
  ]);
  expect(switches.map((s) => s.getAttribute("aria-checked"))).toEqual(["true", "false", "true"]);
  expect(screen.getByTestId("phone-same-day-missed_medication")).toHaveTextContent("Missed medicationOn");
  expect(screen.getByTestId("phone-same-day-facility_closure")).toHaveTextContent("A location closed or quarantinedOff");
  expect(screen.getByTestId("phone-same-day-visit_moved_later")).toHaveTextContent("A visit moved later todayOn");
  expect(document.body).not.toHaveTextContent(/late vet/i);
});

test("a switch sends only its own change, and shows what the server kept", async () => {
  api.get.mockResolvedValue({ data: view() });
  api.put.mockResolvedValue({ data: view({ visit_moved_later: false }) });
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("switch", { name: "A visit moved later today" })); });
  expect(api.put).toHaveBeenCalledTimes(1);
  expect(api.put).toHaveBeenCalledWith(ROUTE, { same_day: { visit_moved_later: false } });
  expect(screen.getByRole("switch", { name: "A visit moved later today" })).toHaveAttribute("aria-checked", "false");
  expect(screen.getByTestId("phone-same-day-visit_moved_later")).toHaveTextContent("Off");
  api.put.mockResolvedValue({ data: view() });
  await act(async () => { fireEvent.click(screen.getByRole("switch", { name: "A visit moved later today" })); });
  expect(api.put).toHaveBeenLastCalledWith(ROUTE, { same_day: { visit_moved_later: true } });
  expect(screen.getByRole("switch", { name: "A visit moved later today" })).toHaveAttribute("aria-checked", "true");
});

test("a refused save shows the server's sentence and keeps the switch where it was", async () => {
  api.get.mockResolvedValue({ data: view() });
  api.put.mockRejectedValue(err(400, REFUSAL));
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("switch", { name: "Missed medication" })); });
  expect(screen.getByRole("alert")).toHaveTextContent(REFUSAL);
  expect(screen.getByRole("switch", { name: "Missed medication" })).toHaveAttribute("aria-checked", "true");
});

test("a save that fails without a sentence says it was not saved", async () => {
  api.get.mockResolvedValue({ data: view() });
  api.put.mockRejectedValue(err());
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("switch", { name: "Missed medication" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Your choice was not saved. Try again.");
});

test("the card says a push is a short message only, and never uses the low-contrast text colours", async () => {
  api.get.mockResolvedValue({ data: view() });
  const { container } = await show();
  const card = screen.getByTestId("phone-notifications-card");
  expect(card).toHaveTextContent("Phone Notifications");
  expect(card).toHaveTextContent("Your phone shows only a short message, never what happened or who it is about.");
  expect(container.innerHTML).not.toMatch(/text-equine-platinum|inkSoft/);
});
