// Account deletion: a health record correction whose asker deleted their account keeps what they asked for and loses
// their name and reason (backend/core/clinical_correction_requests.py forget_person).
import React from "react";
import { render, screen } from "@testing-library/react";
import { api } from "../lib/api";
import { RowCorrectionRequests, StaffCorrectionRequestsProvider } from "./ClinicalCorrectionRequests";
import { VET_FIELDS } from "./ClinicalCorrection";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn(), sha256Hex: jest.fn() }));

// What the staff list can hold (clinical_correction_requests.for_staff): requests still waiting, and ones nobody here
// can review. A waiting one is withdrawn by the deletion and leaves the list, so only the second can lose its asker.
const asked = (over) => ({ id: "ccr_1", horse_id: "h1", collection: "vet_records", record_id: "v1", attachments: [], created_at: "2026-11-01T10:00:00+00:00",
  requested_by_name: "Owner O", requested_as: "owner", changed_since: false, record_version: 0, kind: "typed_wrong", status: "pending",
  words: "Waiting for the barn", reason: "The date is off", changes: { title: "Spring exam" }, can_decide: true, ...over });

test("the staff screen says the reason was removed on one nobody here can review, and shows another owner's as it was", async () => {
  api.get.mockImplementation((url) => (url === "/clinical-correction-requests"
    ? Promise.resolve({ data: { requests: [asked(), asked({ id: "ccr_2", kind: "finding", status: "unresolved", changes: {}, can_decide: false,
      words: "The vet who wrote this isn't on EquineSync", requested_by_name: "Deleted User", reason: null })] } })
    : Promise.reject({ response: { status: 404 } })));
  render(<StaffCorrectionRequestsProvider>
    <RowCorrectionRequests row={{ id: "v1", horse_id: "h1", title: "Exam", can_correct: true }} kind="vet_records" fields={VET_FIELDS} replacements={[]} onSaved={jest.fn()} />
  </StaffCorrectionRequestsProvider>);
  const cleared = await screen.findByTestId("correction-request-ccr_2"), kept = screen.getByTestId("correction-request-ccr_1");
  expect(cleared).toHaveTextContent("Correction asked by Deleted User (owner)");
  expect(cleared).toHaveTextContent("The vet's finding is wrong");
  expect(cleared).toHaveTextContent("Their reason was removed when their account was deleted.");
  expect(cleared).not.toHaveTextContent("Their reason:");
  expect(kept).toHaveTextContent("Correction asked by Owner O (owner)");
  expect(kept).toHaveTextContent("Their reason: The date is off");
  expect(kept).not.toHaveTextContent("was removed");
});
