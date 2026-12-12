// FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): for a message that asks, the sender sees how many of the people
// asked have acknowledged and how many are outstanding, and each person's own state, in words.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: () => "today" }));
import { api } from "../lib/api";
import MessageOutcomes from "./MessageOutcomes";
// What the real routes returned: backend/tests/test_ff28_r009_ack_required.py keeps this file true.
import routes from "../pages/__fixtures__/ack_required_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
async function open(view) {
  api.get.mockResolvedValue({ data: clone(view) });
  render(<MessageOutcomes messageId="m1" requestContext={{}} testId="out" />);
  await userEvent.click(screen.getByTestId("out-toggle"));
  return screen.findByTestId("out-counts");
}

test("partly acknowledged: the tally and each person's state", async () => {
  const counts = await open(routes.outcomes_partly);
  expect(counts).toHaveTextContent("1 of 2 asked has acknowledged · 1 outstanding");
  expect(screen.getByTestId("out-row-0")).toHaveTextContent("Acknowledged today");
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("Acknowledgment outstanding");
});

test("nobody yet: every person asked is outstanding", async () => {
  const counts = await open(routes.outcomes_outstanding);
  expect(counts).toHaveTextContent("0 of 2 asked have acknowledged · 2 outstanding");
  expect(screen.getAllByText(/Acknowledgment outstanding/)).toHaveLength(2);
});

test("someone who may not be able to read it here is not counted as asked, and it says so", async () => {
  const view = clone(routes.outcomes_outstanding);
  view.recipients[1] = { ...view.recipients[1], in_app: "not_available", acknowledgment: "not_counted" };
  view.acknowledgment = { requested: 1, acknowledged: 0, outstanding: 1 };
  await open(view);
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("May not be able to read it here");
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("Not counted among those asked");
  expect(screen.getByTestId("out-row-1")).not.toHaveTextContent("outstanding");
});

test("a minor whose guardian receives it reads as theirs, not as a reading failure", async () => {
  const view = clone(routes.outcomes_outstanding);
  view.recipients[1] = { ...view.recipients[1], in_app: "guardian_instead", acknowledgment: "not_counted" };
  await open(view);
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("Guardian receives it instead");
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("Not counted among those asked");
  expect(screen.getByTestId("out-row-1")).not.toHaveTextContent("can't read");
});

test("someone outside the count who acknowledges anyway reads as both", async () => {
  const view = clone(routes.outcomes_partly);
  view.recipients[1] = { ...view.recipients[1], in_app: "not_available", acknowledgment: "not_counted",
    acknowledged_at: view.recipients[0].acknowledged_at };
  view.acknowledgment = { requested: 1, acknowledged: 1, outstanding: 0 };
  await open(view);
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("Acknowledged today");
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("Not counted among those asked");
});

test("when nobody it names is counted, it says so rather than 0 of 0", async () => {
  const view = clone(routes.outcomes_outstanding);
  view.recipients = view.recipients.map(row => ({ ...row, acknowledgment: "not_counted" }));
  view.acknowledgment = { requested: 0, acknowledged: 0, outstanding: 0 };
  const counts = await open(view);
  expect(counts).toHaveTextContent("No one it names is counted as asked");
  expect(counts).not.toHaveTextContent("0 of 0");
});

test("a message that doesn't ask reads as before", async () => {
  const view = clone(routes.outcomes_partly);
  delete view.acknowledgment;
  view.recipients.forEach(row => { delete row.acknowledgment; });
  const counts = await open(view);
  expect(counts).toHaveTextContent("· 1 acknowledged");
  expect(counts).not.toHaveTextContent("asked");
  expect(screen.queryByText(/outstanding/)).toBeNull();
  expect(screen.getByTestId("out-row-1")).toHaveTextContent("Not yet acknowledged");
});
