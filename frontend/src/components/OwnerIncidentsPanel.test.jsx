// Owner notices PR 1 (FF-41-R003, #1700 7904421907 and 8019504214): the horse's incidents on the owner's page, as the
// server sends them through their allowed fields.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "owner", role: "horse_owner", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() },
  activeBarn: { get: () => "barn" } }));
import { api } from "../lib/api";
import OwnerIncidentsPanel from "./OwnerIncidentsPanel";

const med = { id: "inc_med", horse_id: "h1", horse_name: "Comet", type: "medication_error", severity: "severe",
  title: "Wrong dose", description: "Gave the evening dose at noon", occurred_at: "2026-12-20T09:00:00Z",
  status: "resolved", follow_up: "Vet called", resolution: "Vet checked, no harm", resolved_at: "2026-12-21T10:00:00Z",
  loose_horse: null,
  medication_error: { medication_name: "Bute", dose_given: "2 g", dose_expected: "1 g", route: "oral" } };
const loose = { id: "inc_loose", horse_id: "h1", horse_name: "Comet", type: "loose_horse", severity: "moderate",
  title: "Out on the lane", description: "Through the gate", occurred_at: "2026-12-22T09:00:00Z", status: "escalated",
  follow_up: null, resolution: null, resolved_at: null, medication_error: null,
  loose_horse: { last_seen_location: "Back lane", containment: "contained" } };
const err = (status) => Object.assign(new Error("x"), { response: { status } });
beforeEach(() => jest.clearAllMocks());

test("each incident says what kind, how serious, when, where, what happened, what was done, whether resolved",
  async () => {
  api.get.mockResolvedValue({ data: [loose, med] });
  render(<OwnerIncidentsPanel horseId="h1" />);
  await waitFor(() => expect(screen.queryByTestId("owner-incident-inc_med")).toBeInTheDocument());
  const done = screen.getByTestId("owner-incident-inc_med");
  expect(done).toHaveTextContent("Wrong dose");
  expect(done).toHaveTextContent("Medication error");
  expect(done).toHaveTextContent("Severe");
  expect(done).toHaveTextContent("Dec 20");
  expect(done).toHaveTextContent("Gave the evening dose at noon");
  expect(done).toHaveTextContent("Medication: Bute · given 2 g · expected 1 g · oral");
  expect(done).toHaveTextContent("Follow-up: Vet called");
  expect(done).toHaveTextContent("Status: Resolved");
  expect(done).toHaveTextContent(/Resolved Dec 21.*: Vet checked, no harm/);
  const out = screen.getByTestId("owner-incident-inc_loose");
  expect(out).toHaveTextContent("Loose horse");
  expect(out).toHaveTextContent("Moderate");
  expect(out).toHaveTextContent("Last seen: Back lane · Contained");
  expect(out).toHaveTextContent("Status: Escalated");
  expect(out).not.toHaveTextContent("Follow-up");
  expect(out).not.toHaveTextContent(/Resolved/);
  expect(screen.getAllByTestId(/^owner-incident-inc_/).map((el) => el.dataset.testid)).toEqual(
    ["owner-incident-inc_loose", "owner-incident-inc_med"]);   // the server's order: newest first
  expect(api.get).toHaveBeenCalledWith("/incidents", expect.objectContaining({ params: { horse_id: "h1" } }));
  });

test("only what the server sends is shown", async () => {
  api.get.mockResolvedValue({ data: [{ id: "inc_x", horse_id: "h1", type: "kick", severity: "mild", title: "Kicked",
    description: "In the field", occurred_at: "not a time", status: "open", reported_by: "PRIVATE name",
    escalations: [{ note: "PRIVATE note" }] }, { id: "inc_y", horse_id: "h1", type: "fall", severity: "mild",
    title: "Slipped",
    description: "In the aisle", occurred_at: "colic 12", status: "open" }] });
  const { container } = render(<OwnerIncidentsPanel horseId="h1" />);
  await waitFor(() => expect(screen.queryByTestId("owner-incident-inc_x")).toBeInTheDocument());
  const row = screen.getByTestId("owner-incident-inc_x");
  expect(row).toHaveTextContent("Kick");
  expect(row).toHaveTextContent("Mild");
  expect(row).toHaveTextContent("Status: Open");
  expect(row).toHaveTextContent("Time not recorded");
  // Date.parse alone reads "colic 12" as a date in 2001, so only an ISO time is shown as a time.
  expect(screen.getByTestId("owner-incident-inc_y")).toHaveTextContent("Time not recorded");
  expect(container.innerHTML).not.toMatch(/PRIVATE|Follow-up|Medication:|Last seen|2001/);
});

test("none recorded says so", async () => {
  api.get.mockResolvedValue({ data: [] });
  render(<OwnerIncidentsPanel horseId="h1" />);
  await waitFor(() => expect(screen.queryByText("No incidents are recorded for this horse.")).toBeInTheDocument());
});

test("the section is on the page while it reads, so a notice's link has somewhere to land", async () => {
  let answer;
  api.get.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  const { container } = render(<OwnerIncidentsPanel horseId="h1" />);
  expect(container.querySelector("section#incidents")).not.toBeNull();
  expect(container.querySelector("section#incidents")).toHaveTextContent("Loading incidents");
  answer({ data: [med] });
  await waitFor(() => expect(screen.queryByTestId("owner-incident-inc_med")).toBeInTheDocument());
  expect(container.querySelector("section#incidents")).not.toHaveTextContent("Loading incidents");
});

test("a failed read says so and can be tried again", async () => {
  api.get.mockRejectedValueOnce(err(500)).mockResolvedValueOnce({ data: [med] });
  render(<OwnerIncidentsPanel horseId="h1" />);
  await waitFor(() => expect(screen.queryByText("Incidents could not be loaded. They are not shown, not missing."))
    .toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Try loading incidents again" }));
  await waitFor(() => expect(screen.queryByTestId("owner-incident-inc_med")).toBeInTheDocument());
  expect(api.get).toHaveBeenCalledTimes(2);
});

test.each([403, 404])("a list the server does not offer (%s) is left out", async (status) => {
  api.get.mockRejectedValue(err(status));
  const { container } = render(<OwnerIncidentsPanel horseId="h1" />);
  await waitFor(() => expect(container.querySelector("section#incidents")).toBeNull());
});

// #1700 8031586656: an older server ignores ?horse_id=, so the page keeps only this horse's rows itself.
test("a list an older server sends for every horse shows only this horse's incidents", async () => {
  const other = { ...med, id: "inc_other", horse_id: "h2", horse_name: "Pip", title: "Other horse's kick" };
  api.get.mockResolvedValue({ data: [loose, other, med] });
  render(<OwnerIncidentsPanel horseId="h1" />);
  await waitFor(() => expect(screen.queryByTestId("owner-incident-inc_med")).toBeInTheDocument());
  expect(screen.getAllByTestId(/^owner-incident-inc_/).map((el) => el.dataset.testid)).toEqual(
    ["owner-incident-inc_loose", "owner-incident-inc_med"]);
  expect(screen.queryByText("Other horse's kick")).not.toBeInTheDocument();
});

test("an older server's list with only other horses' incidents says none are recorded", async () => {
  api.get.mockResolvedValue({ data: [{ ...med, id: "inc_other", horse_id: "h2" }] });
  render(<OwnerIncidentsPanel horseId="h1" />);
  await waitFor(() => expect(screen.queryByText("No incidents are recorded for this horse.")).toBeInTheDocument());
});
