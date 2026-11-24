// FF-06-R008-A: the owner reads a corrected entry with its label and history, and an entry recorded on the wrong
// horse as removed, with none of its content.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { OwnerCareSection } from "./OwnerCareDetails";

jest.mock("../lib/api", () => ({ fmtDate: (s) => s }));

const sections = { health: { vet_records_recent: [
  { id: "v1", horse_id: "h1", title: "Lameness re-check", date: "2026-11-03", correction_state: "corrected",
    corrections: [{ kind: "corrected", at: "2026-11-03", before: { title: "Lameness exam" }, after: { title: "Lameness re-check" }, reason: "Typed the wrong visit", by_name: "Mia", by_role: "barn_manager" }] },
  { id: "w1", horse_id: "h1", correction_state: "wrong_horse" },
] } };

test("a corrected entry shows its label and history, and a wrong-horse one only that an entry was removed", () => {
  render(<OwnerCareSection name="health" sections={sections} />);
  expect(screen.getByText("Lameness re-check")).toBeInTheDocument();
  expect(screen.getByTestId("correction-label-v1")).toHaveTextContent("Corrected");
  fireEvent.click(screen.getByTestId("correction-history-toggle-v1"));
  expect(screen.getByTestId("correction-entry-v1-0")).toHaveTextContent("Reason: Typed the wrong visit");
  expect(screen.getByTestId("owner-care-removed")).toHaveTextContent("An entry was removed: recorded on the wrong horse.");
  expect(screen.queryByTestId("correction-label-w1")).toBeNull();
});
