import React from "react";
import { render, screen } from "@testing-library/react";
// FF-10-R007: while a horse is on stall rest, the panel says a logged step never lifts the order or certifies fitness.
let mockData;
const mockRead = () => Promise.resolve({ data: mockData });   // stable, so the panel loads once
jest.mock("../hooks/useCareEditor", () => () => ({
  read: mockRead, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
}));
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("./OwnerReadsHint", () => () => null);
import StallRestPanel from "./StallRestPanel";

test("the order says logging a step does not end stall rest or certify fitness", async () => {
  mockData = { current: { reason: "Tendon strain", started_at: "2026-11-03T08:00:00Z", started_by_name: "Ada",
    restrictions: { turnout: "hand_walk", hand_walk_minutes: 10, notes: "" } }, history: [] };
  render(<StallRestPanel horseId="h1" />);
  expect(await screen.findByTestId("stall-rest-not-cleared")).toHaveTextContent("does not end stall rest or certify fitness");
});

test("with no order in place the note is not shown", async () => {
  mockData = { current: null, history: [] };
  render(<StallRestPanel horseId="h1" />);
  await screen.findByTestId("stall-rest-panel");
  expect(screen.queryByTestId("stall-rest-not-cleared")).not.toBeInTheDocument();
});
