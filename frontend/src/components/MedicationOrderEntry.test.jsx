import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import MedicationOrderEntry, { ORDER_ENTRY } from "./MedicationOrderEntry";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

// The server's rule as GET /care/order-entry returns it (core/medication_orders.quick_entry).
const PATTERN = "^\\s*\\d+(?:\\.\\d+)?\\s*(?:mg|g|mcg|ml|cc|l|tablet|tablets|tab|tabs|capsule|capsules|cap|caps|scoop|scoops|drop|drops|unit|units|oz)\\s*$";
const ON = { can_order: true, required: ["name", "dosage", "frequency"], dosage_pattern: PATTERN };
const CONFIG = { headers: { "X-Barn-Id": "barn-a" } };

const answer = (value) => api.get.mockImplementation((url) => (url === ORDER_ENTRY
  ? (value instanceof Error ? Promise.reject(value) : Promise.resolve({ data: value }))
  : Promise.reject(new Error(`unexpected ${url}`))));
const notFound = Object.assign(new Error("404"), { response: { status: 404 } });

const mount = (onCreated = jest.fn()) => {
  render(<MedicationOrderEntry horseId="h-1" requestConfig={CONFIG} onCreated={onCreated} />);
  return onCreated;
};
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const openForm = async () => fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));

test.each([["the switch is off", notFound], ["this person may not order", { can_order: false }],
  ["the server can't be asked", new Error("offline")]])("nothing is offered when %s", async (_, value) => {
  answer(value);
  mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(ORDER_ENTRY, { ...CONFIG, params: { horse_id: "h-1" } }));
  expect(screen.queryByRole("button", { name: "New medication order" })).toBeNull();
});

test("an order with only what is required sends nothing filled in for the person", async () => {
  answer(ON);
  api.post.mockResolvedValue({ data: { id: "m-9", name: "Bute" } });
  const onCreated = mount();
  await openForm();
  const save = screen.getByRole("button", { name: "Save order" });
  expect(save).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent(/^$/);   // nothing is said to be missing before the person starts
  type("Medicine", " Bute ");
  type("Dose", "a scoop");
  expect(screen.getByText(/as a number with a unit/)).toBeInTheDocument();
  type("Dose", "1 g");
  expect(save).toBeDisabled();   // how often is still missing
  type("How often", "daily");
  expect(save).toBeEnabled();
  await act(async () => { fireEvent.click(save); });
  expect(api.post).toHaveBeenCalledWith("/medications", {
    horse_id: "h-1", name: "Bute", dosage: "1 g", frequency: "daily", route: null, times: [],
  }, CONFIG);
  expect(onCreated).toHaveBeenCalledWith({ id: "m-9", name: "Bute" });
  expect(screen.getByText("Bute saved as an order.")).toBeInTheDocument();
});

test("a route and times are sent as typed, and a blank time must be entered or removed", async () => {
  answer(ON);
  api.post.mockResolvedValue({ data: { id: "m-1", name: "Bute" } });
  mount();
  await openForm();
  type("Medicine", "Bute"); type("Dose", "2 tabs"); type("How often", "twice daily"); type("Route (optional)", " IV ");
  fireEvent.click(screen.getByRole("button", { name: "Add a time" }));
  fireEvent.click(screen.getByRole("button", { name: "Add a time" }));
  expect(screen.getByText("Enter each time, or remove it.")).toBeInTheDocument();
  type("Time 1", "08:00");
  fireEvent.click(screen.getAllByRole("button", { name: "Remove" })[1]);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
  expect(api.post.mock.calls[0][1]).toEqual(expect.objectContaining({ route: "IV", times: ["08:00"] }));
});

test("the server's refusal is shown in its own words and nothing is reported saved", async () => {
  answer(ON);
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: "Facility unavailable" } } });
  const onCreated = mount();
  await openForm();
  type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save order" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Facility unavailable");
  expect(onCreated).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Save order" })).toBeEnabled();   // the person can try again
  type("How often", "twice daily");
  expect(screen.queryByRole("alert")).toBeNull();   // an old refusal doesn't stand beside what is typed next
});

test("a second press while saving makes no second order", async () => {
  answer(ON);
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  mount();
  await openForm();
  type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily");
  const save = screen.getByRole("button", { name: "Save order" });
  fireEvent.click(save);
  fireEvent.click(save);
  await act(async () => { finish({ data: { id: "m-2", name: "Bute" } }); });
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("adding a time before typing anything still says what is missing", async () => {
  answer(ON);
  mount();
  await openForm();
  fireEvent.click(screen.getByRole("button", { name: "Add a time" }));
  expect(screen.getByRole("status")).toHaveTextContent("Enter the medicine.");
});
