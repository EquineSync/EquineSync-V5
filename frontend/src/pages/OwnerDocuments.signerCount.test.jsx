import React from "react";
import { act, render, screen } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: value => String(value || "") }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

// signed_count is set to 0 when a request is created and nothing updates it (the DocuSign webhook moves the status),
// so the page must not turn it into a signer count: a completed agreement read "Signers: 0 of 1 complete".
const doc = (id, status, extra = {}) => ({ id, kind: "document_request", display_name: `Agreement ${id}`,
  document_type: "boarding_facility_services_agreement", status, required_signer_count: 2, signed_count: 0, ...extra });

test("no signer count on any agreement, completed or not; the status still shows", async () => {
  api.get.mockResolvedValue({ data: { documents: [doc("done", "completed"), doc("open", "sent")], live_signing_enabled: false } });
  await act(async () => { render(<OwnerDocuments />); });
  expect(screen.getByTestId("owner-document-card-done")).toHaveTextContent("completed");
  expect(screen.queryByText("Signers")).toBeNull();
  expect(screen.queryByText(/of 2 complete/)).toBeNull();
});
