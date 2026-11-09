import React from "react";
import { render, screen } from "@testing-library/react";
import { OwnerCareSection } from "./OwnerCareDetails";

// Founder 14d: the owner sees who recorded a clinical entry, with their role and organisation then.
const health = (rows) => ({ health: { medications: [], vet_records_recent: rows, injuries_active: [], allergies_legacy: [] } });

test("a row with attribution says who recorded it, their role, the barn and the date", () => {
  render(<OwnerCareSection name="health" sections={health([{ id: "v1", title: "Lameness exam", date: "2026-10-01",
    attribution: { name: "Mia Manager", role: "barn_manager", org: "Willow Barn", recorded_at: "2026-10-01" } }])} />);
  expect(screen.getByTestId("owner-care-recorded-by")).toHaveTextContent("Recorded by: Mia Manager · Barn manager · Willow Barn · Oct 1, 2026");
});

test("a role the screen doesn't know is left out, never shown as a raw key", () => {
  render(<OwnerCareSection name="health" sections={health([{ id: "v1", title: "Exam",
    attribution: { name: "Sam", role: "some_internal_key", org: null, recorded_at: null } }])} />);
  expect(screen.getByTestId("owner-care-recorded-by")).toHaveTextContent(/^Recorded by: Sam$/);
});

test("no attribution, or the switch off, draws no line", () => {
  render(<OwnerCareSection name="health" sections={health([{ id: "v1", title: "Exam", attribution: null }, { id: "v2", title: "Other" }])} />);
  expect(screen.queryByTestId("owner-care-recorded-by")).toBeNull();
  expect(screen.getByText("Exam")).toBeInTheDocument();
});
