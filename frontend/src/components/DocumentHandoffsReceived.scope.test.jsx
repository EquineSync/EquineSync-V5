// FF-26-R006, the recipient's card and whose read it is. The card takes its scope from its own
// useOperationalContext call (the real hook here, not a stand-in), so wherever a page mounts it, the list read and a
// document opened from it name the signed-in person and the active barn. lib/api would otherwise stamp whoever is
// signed in when the request leaves, so a read begun for one person could be answered for another.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import DocumentHandoffsReceived from "./DocumentHandoffsReceived";
import { api } from "../lib/api";
import { openProtectedFile } from "../lib/openProtectedFile";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "b1" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner", barn_id: "b0" } }) }));   // the home barn; b1 is the active one
jest.mock("../lib/openProtectedFile", () => ({ openProtectedFile: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const SCOPE = { _expectedUser: "o1", _expectedBarn: "b1" };
const HANDOFF = {
  id: "pdh1", horse_id: "h1", horse_name: "Comet", provider_user_id: "p1", provider_name: "Dr Vale",
  purpose: "care_instructions", purpose_note: "Box rest for a week", created_at: "2026-12-08T10:00:00+00:00",
  documents: [{ id: "d1", kind: "vet_report", title: "Lameness work-up", filename: "workup.pdf", mime_type: "application/pdf", byte_size: 1200,
    uploaded_at: "2026-12-08T09:30:00+00:00" }],
};

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockResolvedValue({ data: { items: [HANDOFF] } });
  openProtectedFile.mockResolvedValue(undefined);
});

test("the list read names the signed-in person and the active barn", async () => {
  render(<DocumentHandoffsReceived horseId="h1" />);
  await screen.findByTestId("document-handoffs-received-pdh1");
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith("/me/document-handoffs", SCOPE);
});

test("a document opened from the card is read under the same scope", async () => {
  render(<DocumentHandoffsReceived horseId="h1" />);
  fireEvent.click(await screen.findByTestId("document-handoffs-received-open-pdh1-d1"));
  await waitFor(() => expect(openProtectedFile).toHaveBeenCalledTimes(1));
  const [path, filename, options] = openProtectedFile.mock.calls[0];
  expect(path).toBe("/me/document-handoffs/pdh1/documents/d1/download");
  expect(filename).toBe("workup.pdf");
  expect(options.requestConfig).toEqual(SCOPE);
});
