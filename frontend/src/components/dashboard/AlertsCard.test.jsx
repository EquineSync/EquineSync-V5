// Zero counts are not warnings: a warning row's icon is clay only while its
// count is above 0, and the neutral inkMuted tone otherwise.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AlertsCard from "./AlertsCard";

const mount = (summary) =>
  render(<MemoryRouter><AlertsCard summary={summary} /></MemoryRouter>);
const iconClass = (id) => screen.getByTestId(`${id}-icon`).getAttribute("class");

const ROWS = ["alert-meds", "alert-stall-rest", "alert-incidents"];

test("every warning icon is neutral when all its counts are 0", () => {
  mount({ meds_due: 0, meds_missed: 0, stall_rest: 0, open_incidents: 0 });
  for (const id of ROWS) {
    expect(iconClass(id)).toContain("text-equine-inkMuted");
    expect(iconClass(id)).not.toContain("text-equine-clay");
  }
});

test("a missing summary reads as 0 and stays neutral", () => {
  mount(undefined);
  for (const id of ROWS) expect(iconClass(id)).toContain("text-equine-inkMuted");
});

test("each warning icon turns clay when its own count is above 0", () => {
  mount({ meds_due: 3, meds_missed: 0, stall_rest: 1, open_incidents: 2 });
  for (const id of ROWS) {
    expect(iconClass(id)).toContain("text-equine-clay");
    expect(iconClass(id)).not.toContain("text-equine-inkMuted");
  }
});

test("rows are independent: only the row with a count turns clay", () => {
  mount({ meds_due: 0, meds_missed: 0, stall_rest: 0, open_incidents: 4 });
  expect(iconClass("alert-incidents")).toContain("text-equine-clay");
  expect(iconClass("alert-meds")).toContain("text-equine-inkMuted");
  expect(iconClass("alert-stall-rest")).toContain("text-equine-inkMuted");
});

test("missed doses alone keep the medications icon clay", () => {
  mount({ meds_due: 0, meds_missed: 2, stall_rest: 0, open_incidents: 0 });
  expect(iconClass("alert-meds")).toContain("text-equine-clay");
});

// Sage and lavender are under the 3:1 an icon needs on the soft tile, so these two rows use ink.
test("the accent rows use a tone that can be read", () => {
  mount({ pending_service_requests: 0 });
  expect(iconClass("alert-owner-approvals")).toContain("text-equine-ink");
});

// FF-01-R003 (R003-3), the lead (23 Nov 2026, 06:40Z), SQ4: "drop the two fixed sentences. Where a source exists, show
// the read fact with its as-of; where none does, nothing." /dashboard/summary has no source for either.
test("the stall-rest and incident rows say only what was read, never a fixed sentence", () => {
  mount({ meds_due: 1, meds_missed: 0, stall_rest: 2, open_incidents: 3 });
  expect(screen.queryByText(/Cold therapy and hand-walking schedules active/)).toBeNull();
  expect(screen.queryByText(/Owner notifications pending sign-off/)).toBeNull();
  expect(screen.getByTestId("alert-stall-rest")).toHaveTextContent(/^2 horses on stall rest$/);
  expect(screen.getByTestId("alert-incidents")).toHaveTextContent(/^3 open incidents$/);
});
