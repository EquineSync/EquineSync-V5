// FF-06-R008-B: two things the mutant run at 93e43780 found no test for, kept in a file of their own so
// ClinicalCorrectionRequests.test.jsx, which catches the other mutants, is unchanged.
// - The staff screens with the switch off: the read itself is a 404 here. (The older test set its 404 after the read
//   had already succeeded, so it never reached the rule.)
// - An open ask form after the owner's health list reorders: where it sits, and what was typed in it. (The older test
//   read the form's id, which it keeps from the entry it was opened on, wherever it is drawn.)
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { api } from "../lib/api";
import {
  ClinicalAskProvider, RowCorrectionRequests, StaffCorrectionRequestsProvider,
} from "./ClinicalCorrectionRequests";
import { INJURY_FIELDS } from "./ClinicalCorrection";
import { OwnerCareSection } from "./OwnerCareDetails";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn(), sha256Hex: jest.fn() }));

const injury = { id: "i1", horse_id: "h1", title: "Heel cut", description: "Small cut", status: "active", severity: "mild" };
const staffScreen = () => render(<StaffCorrectionRequestsProvider>
  <RowCorrectionRequests row={{ ...injury, can_correct: true }} kind="injuries" fields={INJURY_FIELDS} replacements={[]} onSaved={jest.fn()} />
</StaffCorrectionRequestsProvider>);

beforeEach(() => { jest.clearAllMocks(); });

test("with the switch off the staff screens' own read is a 404 and they say nothing; any other failure says so", async () => {
  api.get.mockImplementation(() => Promise.reject({ response: { status: 404 } }));
  const { unmount } = staffScreen();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/clinical-correction-requests"));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("correction-requests-failed")).toBeNull();
  unmount();
  api.get.mockImplementation(() => Promise.reject({ response: { status: 503 } }));
  staffScreen();
  expect(await screen.findByTestId("correction-requests-failed")).toBeInTheDocument();   // the same read, failing otherwise
});

test("an open ask form stays in the row of the entry it was opened on, with what was typed, when the list reorders", async () => {
  const health = (rows) => <OwnerCareSection name="health" sections={{ health: { injuries_active: rows } }} />;
  const first = { id: "i1", title: "Heel cut", status: "active" };
  const second = { id: "i2", title: "Hock scrape", status: "active" };
  api.get.mockImplementation((url) => (url === "/horses/h1/clinical-correction-requests"
    ? Promise.resolve({ data: { can_ask: true, requests: [] } }) : Promise.reject({ response: { status: 404 } })));
  const { rerender } = render(<ClinicalAskProvider horseId="h1">{health([first, second])}</ClinicalAskProvider>);
  fireEvent.click(await screen.findByTestId("correction-ask-i2"));
  fireEvent.change(screen.getByTestId("correction-ask-reason"), { target: { value: "It was a graze" } });
  rerender(<ClinicalAskProvider horseId="h1">{health([{ id: "i0", title: "Splint", status: "active" }, first, second])}</ClinicalAskProvider>);
  const form = screen.getByTestId("correction-ask-form-i2");
  const row = form.closest("li");
  expect(row).toHaveTextContent("Hock scrape");        // drawn with the entry it asks about
  expect(row).not.toHaveTextContent("Heel cut");
  expect(within(form).getByTestId("correction-ask-reason")).toHaveValue("It was a graze");
  expect(screen.getAllByTestId(/^correction-ask-form-/)).toHaveLength(1);
});
